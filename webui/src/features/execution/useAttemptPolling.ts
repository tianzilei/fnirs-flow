import { useEffect, type Dispatch, type SetStateAction } from 'react';
import { formatApiError, isExecutionActive } from '../../api/client';

export function useAttemptPolling<T extends { status: string; attempt_id: string }>(
  projectId: string, attempt: T | null, paused: boolean,
  load: (projectId: string, id: string, signal: AbortSignal) => Promise<T>,
  setAttempt: Dispatch<SetStateAction<T | null>>, setError: (error: string) => void,
) {
  useEffect(() => {
    if (!attempt || paused || !isExecutionActive(attempt)) return;
    const controller = new AbortController();
    let timer: number;
    const poll = async () => {
      try {
        const updated = await load(projectId, attempt.attempt_id, controller.signal);
        if (!controller.signal.aborted) {
          setAttempt((current) => current === attempt ? updated : current);
        }
      } catch (failure) {
        if (!controller.signal.aborted) {
          setError(formatApiError(failure));
          timer = window.setTimeout(poll, 1600);
        }
      }
    };
    timer = window.setTimeout(poll, 800);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [projectId, attempt, paused, load, setAttempt, setError]);
}
