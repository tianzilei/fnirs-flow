import * as api from '../../api/client';
import type { Project } from '../../api/client';
import type { StoreGet, StoreSet, StoreState } from '../../store/types';
import { restoreExecutionAttempt } from '../execution/store';
import { normalizeFlowPayload } from '../flow/normalization';
import { selectProjectStatus } from './projectStatus';
import { projectRequestScope } from './requestScope';

export const selectProject = (state: StoreState) => state.project;
export const selectProjects = (state: StoreState) => state.projects;
export const selectReadiness = (state: StoreState) => state.readiness;

export function createProjectActions(set: StoreSet, get: StoreGet) {
  const scope = projectRequestScope(get);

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
      set({ loading: true, error: null });
      try {
        const project = await api.createProject(name, description, dataRoot);
        if (isCurrentSelection()) {
          set((state) => ({
            projects: [...state.projects, project], project, flow: {}, flowVersion: 'legacy', flowConflict: false,
            validation: null, compileResult: null, dryRunResult: null,
            discoverResult: null, participantTableResult: null, runs: [], executeInfo: null, currentAttempt: null,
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
      const selectionCurrent = scope.select();
      set({
        project, flow: {}, flowVersion: null, flowConflict: false, loading: true, loadingProjectHistory: true, dryRunResult: null,
        validation: null, compileResult: null, discoverResult: null, participantTableResult: null,
        runs: [], executeInfo: null, currentAttempt: null, importStatus: null, readiness: null,
        progressEvents: [], exportResult: null, snapshot: null, error: null,
      });
      const loadRequest = scope.begin('project-load', false);
      const draftRequest = scope.begin('project-flow-load');
      const isCurrentSelection = () => selectionCurrent() && loadRequest.isCurrent();
      try {
        const { flow, version } = await api.getFlowState(project.id);
        if (!isCurrentSelection()) return;
        if (draftRequest.isCurrent()) set({ flow: normalizeFlowPayload(flow), flowVersion: version });
      } catch {
        if (!isCurrentSelection()) return;
        if (draftRequest.isCurrent()) set({ flow: {} });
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
        if (readiness.data_discovered) {
          try {
            const discoverResult = await api.getDiscoverResult(project.id);
            if (!isCurrentSelection()) return;
            set({ discoverResult });
          } catch {
            if (!isCurrentSelection()) return;
            set({ discoverResult: null });
          }
        }
      } catch {
        if (!isCurrentSelection()) return;
        set({ readiness: null });
      }
      try {
        await restoreExecutionAttempt(project.id, set, isCurrentSelection);
      } catch { /* older servers may not expose attempts */ }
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
