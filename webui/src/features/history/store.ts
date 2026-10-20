import * as api from '../../api/client';
import type { StoreGet, StoreSet, StoreState } from '../../store/types';
import { projectRequestScope } from '../project/requestScope';

export const selectSnapshot = (state: StoreState) => state.snapshot;

export function createHistoryActions(set: StoreSet, get: StoreGet) {
  const scope = projectRequestScope(get);
  return {
    createSnapshot: async (): Promise<void> => {
      const { project } = get();
      if (!project) return;
      const request = scope.begin('history');
      set({ loading: true, error: null });
      try {
        const snapshot = await api.createSnapshot(project.id);
        if (request.isCurrent()) set({ snapshot, loading: false });
      }
      catch (error: unknown) {
        if (request.isCurrent()) set({ error: { message: 'Snapshot creation failed', detail: api.formatApiError(error) }, loading: false });
      }
    },
  };
}
