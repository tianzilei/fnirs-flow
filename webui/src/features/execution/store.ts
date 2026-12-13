import type { StoreGet, StoreSet, StoreState } from '../../store/types';
import * as api from '../../api/client';
import { projectRequestScope } from '../project/requestScope';


export const selectRuns = (state: StoreState) => state.runs;
export const selectExecuteInfo = (state: StoreState) => state.executeInfo;
export const selectCurrentAttempt = (state: StoreState) => state.currentAttempt;
export const selectProgressEvents = (state: StoreState) => state.progressEvents;

export function isSuccessfulRun(attempt: api.ExecutionJob | null | undefined): boolean {
  const result = attempt?.result;
  return attempt?.status === 'completed' && Boolean(result && result.total_runs > 0
    && result.successful === result.total_runs && !result.failed && !result.failure_ids?.length);
}

export function hasSavedResults(attempt: api.ExecutionJob | null | undefined): boolean {
  if (!attempt || !attempt.result || attempt.result.attempt_id !== attempt.attempt_id) return false;
  if (attempt.submission_scope || attempt.confirmation_id) {
    return Boolean(attempt.submission_scope?.startsWith('formal:')) && isSuccessfulRun(attempt);
  }
  return ['completed', 'partial'].includes(attempt.status) && attempt.result.successful > 0;
}

export function runResultsPath(projectId: string, attemptId: string): string {
  return `/projects/${projectId}/results?run_id=${encodeURIComponent(attemptId)}`;
}

export function hasScopedOutputs(attempt: api.ExecutionJob): boolean {
  const prefix = `project://outputs/attempts/${attempt.attempt_id}/results/`;
  return Boolean(attempt.result?.run_archive_sha256) || Boolean(attempt.result?.runs.some(
    (run) => run.artifacts?.some((artifact) => (artifact.uri || artifact.path)?.startsWith(prefix)),
  ));
}

export function executionAttemptState(attempt: api.ExecutionJob, history: api.ExecutionJob[] = []) {
  const result = attempt.result;
  return {
    currentAttempt: attempt,
    executionHistory: [attempt, ...history.filter((item) => item.attempt_id !== attempt.attempt_id)],
    dryRunResult: null,
    runs: result?.runs ?? [],
    executeInfo: result ? {
      attempt_id: result.attempt_id,
      successful: result.successful,
      failed: result.failed,
      failure_ids: result.failure_ids,
    } : null,
  };
}

const ACTIVE_ATTEMPT_KEY = 'fnirs-flow:active-attempt';

export function rememberActiveAttempt(projectId: string, attemptId: string): void {
  if (typeof localStorage === 'undefined') return;
  localStorage.setItem(ACTIVE_ATTEMPT_KEY, JSON.stringify({ projectId, attemptId }));
}

export function recallActiveAttempt(): { projectId: string; attemptId: string } | null {
  if (typeof localStorage === 'undefined') return null;
  const value = localStorage.getItem(ACTIVE_ATTEMPT_KEY);
  if (!value) return null;
  try {
    const parsed = JSON.parse(value) as { projectId?: unknown; attemptId?: unknown };
    if (typeof parsed.projectId !== 'string' || typeof parsed.attemptId !== 'string') return null;
    return { projectId: parsed.projectId, attemptId: parsed.attemptId };
  } catch {
    return null;
  }
}

export function clearActiveAttempt(): void {
  if (typeof localStorage === 'undefined') return;
  localStorage.removeItem(ACTIVE_ATTEMPT_KEY);
}

export function subscribeExecutionProgress(projectId: string, set: StoreSet, isCurrent = () => true): () => void {
  let subscribed = true;
  const lastSequence = new Map<string, number>();
  const unsubscribe = api.subscribeProgress(projectId, (event) => {
    if (!subscribed || !isCurrent()) return;
    // On reconnect the server replays its buffer, with sequence numbers per attempt.
    if (typeof event.attempt_id === 'string' && typeof event.sequence === 'number') {
      if ((lastSequence.get(event.attempt_id) ?? -1) >= event.sequence) return;
      lastSequence.set(event.attempt_id, event.sequence);
    }
    set((state) => ({
      progressEvents: [...state.progressEvents.slice(-50), event],
    }));
  });
  return () => {
    subscribed = false;
    unsubscribe();
  };
}

export async function restoreExecutionAttempt(
  projectId: string,
  set: StoreSet,
  isCurrent: () => boolean = () => true,
): Promise<void> {
  const remembered = recallActiveAttempt();
  try {
    const attempts = await api.listExecutionAttempts(projectId);
    if (!isCurrent()) return;
    const latest = attempts[0];
    set((state) => ({
      ...(latest ? executionAttemptState(latest, attempts) : {
        currentAttempt: null, runs: [], executeInfo: null, executionHistory: [],
      }),
      dryRunResult: state.dryRunResult,
      executionHistoryError: '',
    }));
    if (remembered?.projectId === projectId && (!latest || !api.isExecutionActive(latest))) clearActiveAttempt();
  } catch (error) {
    if (!isCurrent()) return;
    set({ executionHistoryError: api.formatApiError(error) });
    if (remembered?.projectId === projectId) {
      try {
        const job = await api.getExecutionAttempt(projectId, remembered.attemptId);
        if (isCurrent()) set((state) => executionAttemptState(job, state.executionHistory));
      } catch { /* Keep the history error and allow a retry. */ }
    }
  }
}

export function createExecutionActions(set: StoreSet, get: StoreGet) {
  const scope = projectRequestScope(get);
  return {
    refreshExecutionHistory: async (): Promise<void> => {
      const { project, currentAttempt, dryRunResult } = get();
      if (!project) return;
      const request = scope.begin('execution-history', false);
      await restoreExecutionAttempt(project.id, set, () => request.isCurrent()
        && get().currentAttempt === currentAttempt && get().dryRunResult === dryRunResult);
    },

    subscribeExecutionProgress: (projectId: string): (() => void) => {
      const request = scope.begin('progress', false, projectId);
      return subscribeExecutionProgress(projectId, set, request.isCurrent);
    },

    dryRun: async (): Promise<void> => {
      const { project } = get();
      if (!project) return;
      const request = scope.begin('execution');
      set({ loading: true, error: null });
      try {
        const data = await api.dryRun(project.id);
        if (request.isCurrent()) set({ dryRunResult: data, loading: false });
      } catch (error: unknown) {
        if (request.isCurrent()) set({ error: { message: 'Run plan preview failed', detail: api.formatApiError(error) }, loading: false });
      }
    },

    execute: async (): Promise<void> => {
      const { project } = get();
      if (!project) return;
      const request = scope.begin('execution');
      set({ loading: true, error: null });
      try {
        let job = await api.executeProject(project.id);
        if (!request.isCurrent()) return;
        rememberActiveAttempt(project.id, job.attempt_id);
        set(executionAttemptState(job, get().executionHistory));
        while (api.isExecutionActive(job)) {
          await new Promise((resolve) => setTimeout(resolve, 250));
          if (!request.isCurrent()) return;
          job = await api.getExecutionAttempt(project.id, job.attempt_id);
          if (!request.isCurrent()) return;
          set(executionAttemptState(job, get().executionHistory));
        }
        if (job.status === 'cancelled') {
          clearActiveAttempt();
          if (request.isCurrent()) set({ error: { kind: 'success', message: 'Execution cancelled' }, loading: false });
          return;
        }
        if (!['completed', 'partial'].includes(job.status) || !job.result) {
          throw new Error(job.error || `Execution ${job.status}`);
        }
        clearActiveAttempt();
        const readiness = await api.getProjectStatus(project.id);
        if (!request.isCurrent()) return;
        set({ readiness, loading: false });
      } catch (error: unknown) {
        if (request.isCurrent()) set({ error: { message: 'Execution failed', detail: api.formatApiError(error) }, loading: false });
      }
    },

    cancelExecution: async (): Promise<void> => {
      const { project, currentAttempt } = get();
      if (!project || !currentAttempt) return;
      const request = scope.begin('cancel', false);
      try {
        const job = await api.cancelExecutionAttempt(project.id, currentAttempt.attempt_id);
        if (!request.isCurrent() || get().currentAttempt?.attempt_id !== currentAttempt.attempt_id) return;
        if (!api.isExecutionActive(job)) clearActiveAttempt();
        set({ ...executionAttemptState(job, get().executionHistory), loading: false });
      } catch (error: unknown) {
        if (request.isCurrent()) set({ error: { message: 'Cancellation failed', detail: api.formatApiError(error) } });
      }
    },
  };
}
