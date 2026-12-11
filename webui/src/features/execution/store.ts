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

export function executionAttemptState(attempt: api.ExecutionJob) {
  const result = attempt.result;
  return {
    currentAttempt: attempt,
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
  const unsubscribe = api.subscribeProgress(projectId, (event) => {
    if (!subscribed || !isCurrent()) return;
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
  const latest = remembered?.projectId === projectId
    ? await api.getExecutionAttempt(projectId, remembered.attemptId)
    : (await api.listExecutionAttempts(projectId))[0];
  if (!latest || !isCurrent()) return;

  set(executionAttemptState(latest));
  if (isCurrent() && !api.isExecutionActive(latest)) clearActiveAttempt();
}

export function createExecutionActions(set: StoreSet, get: StoreGet) {
  const scope = projectRequestScope(get);
  return {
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
        if (request.isCurrent()) set({ runs: data.planned_runs || [], dryRunResult: data, executeInfo: null, loading: false });
      } catch (error: unknown) {
        if (request.isCurrent()) set({ error: { message: 'Dry-run failed', detail: api.formatApiError(error) }, loading: false });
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
        set(executionAttemptState(job));
        while (api.isExecutionActive(job)) {
          await new Promise((resolve) => setTimeout(resolve, 250));
          if (!request.isCurrent()) return;
          job = await api.getExecutionAttempt(project.id, job.attempt_id);
          if (!request.isCurrent()) return;
          set({ currentAttempt: job });
        }
        if (job.status === 'cancelled') {
          clearActiveAttempt();
          if (request.isCurrent()) set({ error: { message: 'Execution cancelled' }, loading: false });
          return;
        }
        if (!['completed', 'partial'].includes(job.status) || !job.result) {
          throw new Error(job.error || `Execution ${job.status}`);
        }
        clearActiveAttempt();
        const readiness = await api.getProjectStatus(project.id);
        if (!request.isCurrent()) return;
        set({
          ...executionAttemptState(job),
          readiness,
          loading: false,
        });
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
        set({ currentAttempt: job, loading: false });
      } catch (error: unknown) {
        if (request.isCurrent()) set({ error: { message: 'Cancellation failed', detail: api.formatApiError(error) } });
      }
    },
  };
}
