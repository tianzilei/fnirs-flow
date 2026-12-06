import { useMemo, useState } from 'react';
import { formatApiError, listDatasets, listProjectDataFolders } from '../../api/client';
import { useStore } from '../../store';
import type { ParticipantRoleMapInput } from '../../store/types';
import { useAsyncResource } from '../../utils/useAsyncResource';
import { selectDiscover, selectImportParticipantTable } from './store';

const PROJECT_LOCAL_DATASET = {
  id: 'project-local-data',
  name: 'Project Local Folder',
  description: 'Use the local data folder configured on this project',
};

const DEFAULT_DATASETS = [
  { id: 'mne-fnirs-motor', name: 'MNE fNIRS Motor Task', description: 'Finger tapping experiment' },
];

export function useDatasetCatalog(dataRoot: string) {
  const catalog = useAsyncResource(listDatasets);
  const datasets = useMemo(() => {
    const entries = catalog.data?.map((entry) => ({
      id: entry.dataset_id,
      name: entry.name,
      description: entry.description || entry.url || entry.name,
    }));
    if (dataRoot) return [PROJECT_LOCAL_DATASET, ...(entries ?? DEFAULT_DATASETS)];
    return entries?.length ? entries : DEFAULT_DATASETS;
  }, [catalog.data, dataRoot]);
  return { datasets, loading: catalog.loading, error: catalog.error };
}

export function useProjectFolders(projectId: string | undefined, dataRoot: string, parent: string, open: boolean) {
  const load = useMemo(() => {
    if (!projectId || !dataRoot || !open) return null;
    return (signal: AbortSignal) => listProjectDataFolders(projectId, parent, signal);
  }, [projectId, dataRoot, parent, open]);
  return useAsyncResource(load);
}

function normalizeRelativePathInput(value: string): string | null {
  const raw = value.trim();
  if (!raw) return '';
  if (/^(?:[A-Za-z]:[\\/]|\/|\\\\|~|[a-z][a-z0-9+.-]*:\/\/)/i.test(raw)) return null;
  const normalized = raw.replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
  const parts = normalized.split('/');
  if (parts.some((part) => !part || part === '.' || part === '..' || part.includes(':'))) return null;
  return parts.join('/');
}

export function useDataCommands(dataRoot: string) {
  const discover = useStore(selectDiscover);
  const importParticipantTable = useStore(selectImportParticipantTable);
  const [loading, setLoading] = useState(false);
  const [metadataLoading, setMetadataLoading] = useState(false);
  const [error, setError] = useState('');

  const discoverDataset = async (dataset: string, path: string) => {
    if (!dataset) return;
    if (dataset === PROJECT_LOCAL_DATASET.id && !dataRoot) {
      setError('Configure the project data folder before discovering project-local data.');
      return;
    }
    const cleanPath = normalizeRelativePathInput(path);
    if (cleanPath === null) {
      setError('Dataset folder must be a relative path inside the project data folder.');
      return;
    }
    setLoading(true);
    setError('');
    try {
      await discover(dataset, cleanPath || undefined);
    } catch (failure) {
      setError(formatApiError(failure));
    } finally {
      setLoading(false);
    }
  };

  const importParticipants = async (
    path: string, idColumn: string, includeColumn: string, roles: ParticipantRoleMapInput,
  ) => {
    if (!path.trim()) return;
    const cleanPath = normalizeRelativePathInput(path);
    if (cleanPath === null) {
      setError('Table path must be relative to the project data folder.');
      return;
    }
    setMetadataLoading(true);
    setError('');
    try {
      await importParticipantTable(cleanPath, idColumn, includeColumn, roles);
    } catch (failure) {
      setError(formatApiError(failure));
    } finally {
      setMetadataLoading(false);
    }
  };

  return { discoverDataset, importParticipants, loading, metadataLoading, error };
}
