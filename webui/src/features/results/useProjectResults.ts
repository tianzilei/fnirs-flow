import { useMemo } from 'react';
import { getProjectResults, type ProjectResults } from '../../api/client';
import { useAsyncResource } from '../../utils/useAsyncResource';

export function useProjectResults(
  projectId: string | undefined, kind: ProjectResults['kind'] | null, refresh?: unknown, runId?: string,
) {
  const load = useMemo(() => {
    if (!projectId || !kind) return null;
    return (signal: AbortSignal) => getProjectResults(projectId, kind, signal, runId);
  }, [projectId, kind, refresh, runId]);
  return useAsyncResource(load);
}

export function resultRows<T>(results: ProjectResults | null, ...fileNames: string[]): T[] {
  return (results?.files ?? [])
    .filter((file) => fileNames.some((name) => file.path.endsWith(name)))
    .flatMap((file) => Array.isArray(file.data) ? file.data as T[] : []);
}
