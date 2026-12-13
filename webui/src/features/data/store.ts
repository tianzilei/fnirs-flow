import { countLabel } from '../../utils/wording.ts';
import * as api from '../../api/client';
import type { StoreGet, StoreSet, StoreState } from '../../store/types';
import { projectRequestScope } from '../project/requestScope';
import { withDiscoveredDatasetDefault } from '../flow/normalization';

export const selectDiscoverResult = (state: StoreState) => state.discoverResult;
export const selectParticipantTableResult = (state: StoreState) => state.participantTableResult;
export const selectDiscover = (state: StoreState) => state.discover;
export const selectImportParticipantTable = (state: StoreState) => state.importParticipantTable;

export function createDataActions(set: StoreSet, get: StoreGet) {
  const scope = projectRequestScope(get);
  return {
    discover: async (datasetId: string, dataPath?: string) => {
      const { project } = get();
      if (!project) throw new Error('No project selected');
      const request = scope.begin('data', false);
      set({ error: null });
      try {
        const result = await api.discoverData(project.id, datasetId, dataPath);
        if (!request.isCurrent()) return result;
        const readiness = await api.getProjectStatus(project.id);
        if (request.isCurrent()) {
          set({ discoverResult: result, participantTableResult: null, readiness,
            error: { kind: 'success', message: 'Dataset discovered', detail: `${countLabel(result.files, 'file')}, ${countLabel(result.runs, 'run')}.` } });
          const { flow, importStatus, setFlow } = get();
          if (!importStatus?.read_only) {
            const withDefault = withDiscoveredDatasetDefault(flow, result.dataset_id);
            if (withDefault !== flow) setFlow(withDefault);
          }
        }
        return result;
      } catch (error: unknown) {
        if (request.isCurrent()) set({ error: { message: 'Data discovery failed', detail: api.formatApiError(error) } });
        throw error;
      }
    },

    importParticipantTable: async (path: string, idColumn = 'participant_id', includeColumn = '', roles = {}) => {
      const { project } = get();
      if (!project) throw new Error('No project selected');
      const request = scope.begin('data', false);
      set({ error: null });
      try {
        const result = await api.importParticipantTable(project.id, {
          path, id_column: idColumn, include_column: includeColumn, ...roles,
        });
        if (request.isCurrent()) set({ participantTableResult: result });
        return result;
      } catch (error: unknown) {
        if (request.isCurrent()) set({ error: { message: 'Participant table import failed', detail: api.formatApiError(error) } });
        throw error;
      }
    },

    relinkData: async (dataRoot: string): Promise<void> => {
      const { project } = get();
      if (!project) return;
      const request = scope.begin('data');
      set({ loading: true, error: null });
      try {
        const relinkResult = await api.relinkData(project.id, dataRoot);
        if (!request.isCurrent()) return;
        const [importStatus, readiness] = await Promise.all([
          api.getImportStatus(project.id), api.getProjectStatus(project.id),
        ]);
        if (request.isCurrent()) set({
          importStatus: { ...importStatus,
            relinked: importStatus.relinked || relinkResult.status === 'relinked',
            data_root: importStatus.data_root || String(relinkResult.data_root || '') },
          readiness, loading: false,
        });
      } catch (error: unknown) {
        if (request.isCurrent()) set({ error: { message: 'Relink failed', detail: api.formatApiError(error) }, loading: false });
        throw error;
      }
    },
  };
}
