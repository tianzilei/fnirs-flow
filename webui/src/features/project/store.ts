import * as api from '../../api/client';
import type { Project } from '../../api/client';
import type { StoreGet, StoreSet, StoreState } from '../../store/types';
import { restoreExecutionAttempt } from '../execution/store';
import { hasDraftChanges } from '../flow/editorIdentity';
import { normalizeFlowPayload, withDiscoveredDatasetDefault } from '../flow/normalization';
import { selectProjectStatus } from './projectStatus';
import { projectRequestScope } from './requestScope';

export const selectProject = (state: StoreState) => state.project;
export const selectProjects = (state: StoreState) => state.projects;
export const selectReadiness = (state: StoreState) => state.readiness;

export function createProjectActions(set: StoreSet, get: StoreGet) {
  const scope = projectRequestScope(get);
  // Keep unsaved edits in this store instance, never in local storage or another project.
  const drafts = new Map<string, Pick<StoreState, 'flow' | 'flowVersion'>>();
  const rememberDraft = () => {
    const { project, flow, savedFlow, flowVersion } = get();
    if (!project || !flowVersion || !savedFlow) return;
    if (hasDraftChanges(flow, savedFlow)) drafts.set(project.id, { flow, flowVersion });
    else drafts.delete(project.id);
  };

  return {
    projectStatus: () => selectProjectStatus(get()),

    loadProjects: async (): Promise<void> => {
      try {
        set({ projects: await api.listProjects() });
      } catch (error: unknown) {
        set({ error: { message: 'Failed to load projects', detail: api.formatApiError(error) } });
      }
    },

    createProject: async (name: string, description: string, dataRoot = ''): Promise<Project> => {
      const isCurrentSelection = scope.select();
      set({ loading: true, validating: false, error: null });
      try {
        const project = await api.createProject(name, description, dataRoot);
        if (isCurrentSelection()) {
          rememberDraft();
          set((state) => ({
            projects: [...state.projects, project], project, flow: {}, savedFlow: {},
            flowVersion: 'legacy', flowConflict: false, flowLoadError: '',
            validation: null, validationRefresh: null, compileResult: null, dryRunResult: null,
            discoverResult: null, participantTableResult: null, runs: [], executeInfo: null, currentAttempt: null,
            executionHistory: [], executionHistoryError: '',
            importStatus: null, readiness: null, progressEvents: [], exportResult: null, snapshot: null, loading: false,
            loadingProjectHistory: false,
          }));
        } else {
          set((state) => ({
            projects: state.projects.some((item) => item.id === project.id)
              ? state.projects
              : [...state.projects, project],
          }));
        }
        return project;
      } catch (error: unknown) {
        if (isCurrentSelection()) {
          set({ error: { message: 'Failed to create project', detail: api.formatApiError(error) }, loading: false });
        }
        throw error;
      }
    },

    selectProject: async (project: Project): Promise<void> => {
      rememberDraft();
      const selectionCurrent = scope.select();
      set({
        project, flow: {}, savedFlow: null, flowVersion: null, flowConflict: false, flowLoadError: '', loading: true,
        loadingProjectHistory: true, validating: false, dryRunResult: null,
        validation: null, validationRefresh: null, compileResult: null, discoverResult: null, participantTableResult: null,
        runs: [], executeInfo: null, currentAttempt: null, importStatus: null, readiness: null,
        executionHistory: [], executionHistoryError: '',
        progressEvents: [], exportResult: null, snapshot: null, error: null,
      });
      const loadRequest = scope.begin('project-load', false);
      const draftRequest = scope.begin('project-flow-load');
      const dataRequest = scope.begin('data', false);
      const isCurrentSelection = () => selectionCurrent() && loadRequest.isCurrent();
      try {
        const { flow, version } = await api.getFlowState(project.id);
        if (!isCurrentSelection()) return;
        if (draftRequest.isCurrent()) {
          const savedFlow = normalizeFlowPayload(flow);
          const draft = drafts.get(project.id);
          if (draft && hasDraftChanges(draft.flow, savedFlow)) {
            // Preserve the original ETag so a stale draft cannot overwrite a newer server revision.
            set({ ...draft, savedFlow, flowConflict: draft.flowVersion !== version });
          } else {
            drafts.delete(project.id);
            set({ flow: savedFlow, savedFlow, flowVersion: version });
          }
        }
      } catch (failure) {
        if (!isCurrentSelection()) return;
        if (draftRequest.isCurrent()) {
          const detail = api.formatApiError(failure);
          set({ flowLoadError: detail, error: { message: 'Could not load the saved Flow', detail } });
        }
      }
      if (draftRequest.isCurrent() && get().flowVersion && !selectProjectStatus(get()).dirty) {
        try {
          const savedValidation = await api.getSavedFlowValidation(project.id);
          if (draftRequest.isCurrent() && savedValidation.flow_version === get().flowVersion) {
            set({ validation: savedValidation.result });
          }
        } catch { /* Older servers may not expose saved validation. */ }
      }
      try {
        const importStatus = await api.getImportStatus(project.id);
        if (!isCurrentSelection()) return;
        set({ importStatus });
      } catch { /* optional */ }
      if (!isCurrentSelection()) return;
      try {
        const readiness = await api.getProjectStatus(project.id);
        if (!isCurrentSelection()) return;
        if (draftRequest.isCurrent()) set({ readiness });
        if (readiness.compiled && draftRequest.isCurrent()) {
          try {
            const compileResult = await api.getCompileResult(project.id);
            if (!isCurrentSelection()) return;
            if (draftRequest.isCurrent()) set({ compileResult });
          } catch {
            if (!isCurrentSelection()) return;
            if (draftRequest.isCurrent()) set({ compileResult: null });
          }
        }
      } catch {
        if (!isCurrentSelection()) return;
        set({ readiness: null });
      }
      if (dataRequest.isCurrent()) {
        try {
          const { discovery, participant_table } = await api.getDataWorkspace(project.id);
          if (dataRequest.isCurrent()) {
            set({ discoverResult: discovery ?? null, participantTableResult: participant_table ?? null });
            const { flow, importStatus, setFlow } = get();
            if (!importStatus?.read_only && get().flowVersion && !get().flowConflict) {
              const withDefault = withDiscoveredDatasetDefault(flow, discovery?.dataset_id);
              if (withDefault !== flow) setFlow(withDefault);
            }
          }
        } catch { /* Projects created on older servers may not expose the workspace. */ }
      }
      await restoreExecutionAttempt(project.id, set, isCurrentSelection);
      if (isCurrentSelection()) set({ loading: false, loadingProjectHistory: false });
    },

    refreshStatus: async (): Promise<void> => {
      const { project } = get();
      if (!project) return;
      const request = scope.begin('status');
      try {
        const readiness = await api.getProjectStatus(project.id);
        if (request.isCurrent()) set({ readiness });
      } catch {
        if (request.isCurrent()) set({ readiness: null });
      }
    },

    loadHealth: async (): Promise<void> => {
      try { set({ healthStatus: await api.getHealth() }); } catch { set({ healthStatus: null }); }
    },
  };
}
