import { countLabel } from '../../utils/wording.ts';
import * as api from '../../api/client';
import type { StoreGet, StoreSet, StoreState } from '../../store/types';
import { projectRequestScope } from '../project/requestScope';
import { normalizeFlowPayload, serializeFlowPayload, withDiscoveredDatasetDefault } from './normalization';

export const selectFlow = (state: StoreState) => state.flow;
export const selectValidation = (state: StoreState) => state.validation;
export const selectCompileResult = (state: StoreState) => state.compileResult;

const CHECKS_DEBOUNCE_MS = 350;

export function hasValidationIssues(result: api.ValidationResult | null): boolean {
  return Boolean(result && (!result.is_valid || result.errors.length || result.warnings.length || result.risks.length));
}

export function createFlowActions(set: StoreSet, get: StoreGet) {
  const scope = projectRequestScope(get);
  let saveSequence = 0;
  let latestSavedSequence = 0;
  let checksTimer: ReturnType<typeof setTimeout> | undefined;
  let checksRequest: AbortController | undefined;
  const stopChecksRefresh = () => {
    clearTimeout(checksTimer);
    checksRequest?.abort();
  };
  const scheduleChecksRefresh = (delay = CHECKS_DEBOUNCE_MS) => {
    const { project, flow } = get();
    if (!project) return;
    stopChecksRefresh();
    const request = scope.begin('checks-refresh');
    const controller = new AbortController();
    checksRequest = controller;
    const isCurrent = () => request.isCurrent() && !controller.signal.aborted;
    set({ validationRefresh: { status: 'pending' } });
    checksTimer = setTimeout(async () => {
      if (!isCurrent()) return;
      try {
        const validation = await api.previewFlowValidation(project.id, serializeFlowPayload(flow), controller.signal);
        if (isCurrent()) set({ validation, validationRefresh: { status: 'preview' } });
      } catch (error: unknown) {
        if (isCurrent()) set({ validationRefresh: { status: 'failed', detail: api.formatApiError(error) } });
      }
    }, delay);
  };
  const persist = async (request: ReturnType<typeof scope.begin>, updateValidation = false) => {
    const { project, flow, flowVersion } = get();
    if (!project || !flowVersion) throw new Error('Load the saved Flow before saving your draft');
    const sequence = ++saveSequence;
    const { flow_version: version, validation } = await api.updateFlow(
      project.id, serializeFlowPayload(flow), flowVersion, updateValidation,
    );
    // Preserve the new save base if the draft was edited while saving, while
    // preventing a late acknowledgement from replacing a newer save base.
    if (request.isProjectCurrent() && sequence > latestSavedSequence) {
      latestSavedSequence = sequence;
      set({ flowVersion: version, savedFlow: flow, flowConflict: false });
    }
    if (validation && request.isCurrent()) {
      stopChecksRefresh();
      set({ validation, validationRefresh: null });
    }
  };
  const failure = (message: string, error: unknown) => ({
    error: { message, detail: api.formatApiError(error) }, loading: false,
    flowConflict: api.isFlowVersionConflict(error) || get().flowConflict,
  });
  return {
    setFlow: (flow: Record<string, unknown>, presentationOnly = false): void => {
      const { project, discoverResult, flow: previousFlow, loadingProjectHistory, validation } = get();
      const normalized = withDiscoveredDatasetDefault(normalizeFlowPayload(flow), discoverResult?.dataset_id, previousFlow);
      if (!presentationOnly && project && !normalized.flow_id && normalized.flow_atoms?.length) {
        normalized.flow_id = `flow-${project.id}`;
      }
      if (presentationOnly) {
        set({ flow: normalized });
        return;
      }
      scope.flowChanged();
      const refreshChecks = hasValidationIssues(validation);
      set({
        flow: normalized, validation: refreshChecks ? validation : null, validationRefresh: null, compileResult: null,
        exportResult: null, snapshot: null, loading: loadingProjectHistory, validating: false, dryRunResult: null,
        readiness: get().readiness ? {
          ...get().readiness!, validated: false, compiled: false, executed: false,
          flow_revision: 0, compiled_revision: 0, last_attempt_id: '', last_execution_status: '',
        } : null,
      });
      if (refreshChecks) scheduleChecksRefresh();
      else stopChecksRefresh();
    },

    retryValidationRefresh: () => {
      if (get().validationRefresh?.status === 'failed') scheduleChecksRefresh(0);
    },

    reloadFlow: async (): Promise<void> => {
      const { project } = get();
      if (!project) return;
      const request = scope.begin('flow');
      set({ loading: true, error: null });
      try {
        const { flow, version } = await api.getFlowState(project.id);
        if (!request.isCurrent()) return;
        set({ validation: null, validationRefresh: null });
        get().setFlow(flow);
        set({ flowVersion: version, savedFlow: get().flow, flowConflict: false });
        const reportRequest = scope.begin('checks-refresh');
        try {
          const saved = await api.getSavedFlowValidation(project.id);
          if (reportRequest.isCurrent() && saved.flow_version === version && get().flowVersion === version) {
            set({ validation: saved.result });
          }
        } catch { /* Older servers may not expose saved validation. */ }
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
        await persist(request, Boolean(get().validation));
        if (!request.isCurrent()) return;
        const readiness = await api.getProjectStatus(project.id);
        if (request.isCurrent()) set({ readiness, loading: false, error: { kind: 'success', message: 'Flow saved' } });
      } catch (error: unknown) {
        if (request.isCurrent()) set(failure('Flow could not be saved; your draft is preserved', error));
      }
    },

    validate: async (): Promise<void> => {
      const { project, flow, savedFlow, loading } = get();
      if (!project || loading) return;
      stopChecksRefresh();
      scope.begin('checks-refresh');
      const request = scope.begin('flow');
      set({ loading: true, validating: true, error: null });
      try {
        if (flow !== savedFlow && !get().importStatus?.read_only) {
          await persist(request);
          if (!request.isCurrent()) return;
        }
        const result = await api.validateFlow(project.id);
        if (!request.isCurrent()) return;
        const risks = result.risks ?? [];
        const valid = result.is_valid && !result.errors.length && !risks.some(risk => risk.severity === 'fatal');
        const validation = valid === result.is_valid && result.risks ? result : { ...result, risks, is_valid: valid };
        set({ validation, validationRefresh: null, loading: false, validating: false });
        void get().refreshStatus();
      } catch (error: unknown) {
        if (request.isCurrent()) set({
          ...failure('Validation failed', error), validating: false,
          validationRefresh: get().validationRefresh?.status === 'pending'
            ? { status: 'failed', detail: api.formatApiError(error) }
            : get().validationRefresh,
        });
      }
    },

    compile: async (): Promise<void> => {
      const { project } = get();
      if (!project) return;
      const request = scope.begin('flow');
      set({ loading: true, error: null });
      try {
        await persist(request, Boolean(get().validation));
        if (!request.isCurrent()) return;
        const result = await api.compileFlow(project.id);
        if (!request.isCurrent()) return;
        const readiness = await api.getProjectStatus(project.id);
        if (request.isCurrent()) set({ compileResult: result, readiness, loading: false,
          error: { kind: 'success', message: 'Compile complete', detail: `${countLabel(result.steps, 'step')}, ${countLabel(result.layers, 'DAG layer')}.` } });
      } catch (error: unknown) {
        if (request.isCurrent()) set(failure('Compilation failed', error));
      }
    },
  };
}
