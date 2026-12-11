import * as api from '../../api/client';
import type { StoreGet, StoreSet, StoreState } from '../../store/types';
import { projectRequestScope } from '../project/requestScope';
import { normalizeFlowPayload, serializeFlowPayload } from './normalization';

export const selectFlow = (state: StoreState) => state.flow;
export const selectValidation = (state: StoreState) => state.validation;
export const selectCompileResult = (state: StoreState) => state.compileResult;

export function createFlowActions(set: StoreSet, get: StoreGet) {
  const scope = projectRequestScope(get);
  let saveSequence = 0;
  let latestSavedSequence = 0;
  const persist = async (request: ReturnType<typeof scope.begin>) => {
    const { project, flow, flowVersion } = get();
    if (!project || !flowVersion) throw new Error('Load the saved Flow before saving your draft');
    const sequence = ++saveSequence;
    const version = await api.updateFlow(project.id, serializeFlowPayload(flow), flowVersion);
    // Preserve the new save base if the draft was edited while saving, while
    // preventing a late acknowledgement from replacing a newer save base.
    if (request.isProjectCurrent() && sequence > latestSavedSequence) {
      latestSavedSequence = sequence;
      set({ flowVersion: version, flowConflict: false });
    }
  };
  const failure = (message: string, error: unknown) => ({
    error: { message, detail: api.formatApiError(error) }, loading: false,
    flowConflict: api.isFlowVersionConflict(error) || get().flowConflict,
  });
  return {
    setFlow: (flow: Record<string, unknown>, presentationOnly = false): void => {
      const normalized = normalizeFlowPayload(flow);
      if (presentationOnly) {
        set({ flow: normalized });
        return;
      }
      scope.flowChanged();
      // Draft checks expire, while execution evidence stays available for this project.
      set({
        flow: normalized, validation: null, compileResult: null,
        exportResult: null, snapshot: null, loading: false, dryRunResult: null,
        readiness: get().readiness ? {
          ...get().readiness!, validated: false, compiled: false, executed: false,
          flow_revision: 0, compiled_revision: 0, last_attempt_id: '', last_execution_status: '',
        } : null,
      });
    },

    reloadFlow: async (): Promise<void> => {
      const { project } = get();
      if (!project) return;
      const request = scope.begin('flow');
      set({ loading: true, error: null });
      try {
        const { flow, version } = await api.getFlowState(project.id);
        if (!request.isCurrent()) return;
        get().setFlow(flow);
        set({ flowVersion: version, flowConflict: false });
      } catch (error: unknown) {
        if (request.isCurrent()) set(failure('Could not reload Flow', error));
      }
    },

    saveFlow: async (): Promise<void> => {
      const { project } = get();
      if (!project) return;
      const request = scope.begin('flow');
      set({ loading: true, error: null });
      try {
        await persist(request);
        if (!request.isCurrent()) return;
        const readiness = await api.getProjectStatus(project.id);
        if (request.isCurrent()) set({ readiness, loading: false, error: { message: 'Flow saved' } });
      } catch (error: unknown) {
        if (request.isCurrent()) set(failure('Flow could not be saved; your draft is preserved', error));
      }
    },

    validate: async (): Promise<void> => {
      const { project } = get();
      if (!project) return;
      const request = scope.begin('flow');
      set({ loading: true, error: null });
      try {
        if (!get().importStatus?.read_only) {
          await persist(request);
          if (!request.isCurrent()) return;
        }
        const result = await api.validateFlow(project.id);
        if (!request.isCurrent()) return;
        const readiness = await api.getProjectStatus(project.id);
        if (request.isCurrent()) set({
          validation: result, readiness, loading: false,
          error: { message: result.is_valid ? 'Validation passed' : 'Validation completed',
            detail: result.is_valid ? 'Flow is ready to compile.' : `${result.errors.length} error(s), ${result.warnings.length} warning(s).` },
        });
      } catch (error: unknown) {
        if (request.isCurrent()) set(failure('Validation failed', error));
      }
    },

    compile: async (): Promise<void> => {
      const { project } = get();
      if (!project) return;
      const request = scope.begin('flow');
      set({ loading: true, error: null });
      try {
        await persist(request);
        if (!request.isCurrent()) return;
        const result = await api.compileFlow(project.id);
        if (!request.isCurrent()) return;
        const readiness = await api.getProjectStatus(project.id);
        if (request.isCurrent()) set({ compileResult: result, readiness, loading: false,
          error: { message: 'Compile complete', detail: `${result.steps} step(s), ${result.layers} DAG layer(s).` } });
      } catch (error: unknown) {
        if (request.isCurrent()) set(failure('Compilation failed', error));
      }
    },
  };
}
