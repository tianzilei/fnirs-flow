import { useEffect, useState } from 'react';
import { formatApiError } from '../api/client';

type Loader<T> = (signal: AbortSignal) => Promise<T>;

export function useAsyncResource<T>(load: Loader<T> | null) {
  const [settled, setSettled] = useState<{
    load: Loader<T>;
    data: T | null;
    error: string;
  } | null>(null);

  useEffect(() => {
    setSettled(null);
    if (!load) return;
    const controller = new AbortController();
    load(controller.signal).then((data) => {
      if (!controller.signal.aborted) setSettled({ load, data, error: '' });
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setSettled({ load, data: null, error: formatApiError(error) });
    });
    return () => controller.abort();
  }, [load]);

  const current = settled?.load === load ? settled : null;
  return { data: current?.data ?? null, error: current?.error ?? '', loading: load !== null && current === null };
}
