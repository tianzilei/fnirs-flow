import * as api from '../../api/client';
import type { StoreGet, StoreSet, StoreState } from '../../store/types';
import { projectRequestScope } from '../project/requestScope';

export const selectImportStatus = (state: StoreState) => state.importStatus;
export const selectExportResult = (state: StoreState) => state.exportResult;

export function createPackageActions(set: StoreSet, get: StoreGet) {
  const scope = projectRequestScope(get);
  return {
    exportPackage: async (options: api.ExportOptions) => {
      const { project } = get();
      if (!project) throw new Error('No project selected');
      const request = scope.begin('packages');
      set({ loading: true, error: null });
      try {
        const result = await api.exportPackage(project.id, options);
        if (request.isCurrent()) set({ exportResult: result, loading: false });
        return result;
      } catch (error: unknown) {
        if (request.isCurrent()) set({ error: { message: 'Export failed', detail: api.formatApiError(error) }, loading: false });
        throw error;
      }
    },

    importPackage: async (projectId: string, packagePath: string): Promise<void> => {
      const request = scope.begin('packages', false, projectId);
      set({ loading: true, error: null });
      try {
        await api.importPackage(projectId, packagePath);
        // Import replaced the saved Flow. Drop stale editor, execution and compile state.
        const current = get();
        if (request.isCurrent() && current.project) await current.selectProject(current.project);
      } catch (error: unknown) {
        if (request.isCurrent()) set({ error: { message: 'Import failed', detail: api.formatApiError(error) }, loading: false });
        throw error;
      }
    },

    fork: async () => {
      const { project } = get();
      if (!project) return null;
      const request = scope.begin('packages');
      set({ loading: true, error: null });
      try {
        const result = await api.forkProject(project.id, `${project.name}_editable`);
        const newProject = await api.getProject(String(result.fork_project_id));
        if (request.isCurrent()) set((state) => ({ projects: [...state.projects, newProject], loading: false,
          error: { kind: 'success', message: 'Fork created', detail: `New project: ${result.fork_project_id}` } }));
        return newProject;
      } catch (error: unknown) {
        if (request.isCurrent()) set({ error: { message: 'Fork failed', detail: api.formatApiError(error) }, loading: false });
        return null;
      }
    },

    trustAtom: async (atomId: string): Promise<void> => {
      const { project } = get();
      if (!project) return;
      const request = scope.begin('packages');
      set({ loading: true, error: null });
      try {
        await api.trustAtom(project.id, atomId);
        const [importStatus, readiness] = await Promise.all([
          api.getImportStatus(project.id),
          api.getProjectStatus(project.id),
        ]);
        if (request.isCurrent()) set({ importStatus, readiness, loading: false });
      } catch (error: unknown) {
        if (request.isCurrent()) set({ error: { message: 'Trust failed', detail: api.formatApiError(error) }, loading: false });
      }
    },
  };
}
