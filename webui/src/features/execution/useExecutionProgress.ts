import { useEffect, type SetStateAction } from 'react';
import { getExecutionAttempt, isExecutionActive, type ExecutionJob } from '../../api/client';
import { useStore } from '../../store';
import { selectProject } from '../project/store';
import { executionAttemptState } from './store';
import { useAttemptPolling } from './useAttemptPolling';

function updateLiveAttempt(update: SetStateAction<ExecutionJob | null>) {
  useStore.setState((state) => {
    const attempt = typeof update === 'function' ? update(state.currentAttempt) : update;
    if (!attempt || attempt === state.currentAttempt || attempt.project_id !== state.project?.id) return state;
    return executionAttemptState(attempt, state.executionHistory);
  });
}

function showPollingError(message: string) {
  useStore.setState({ error: { message: 'Could not update the active run', detail: message } });
}

export function useExecutionProgress(pollingElsewhere: boolean) {
  const project = useStore(selectProject);
  const live = useStore((s) => s.currentAttempt);
  const subscribe = useStore((state) => state.subscribeExecutionProgress);
  useEffect(() => {
    if (project) return subscribe(project.id);
  }, [project, subscribe]);
  // Follow a restored job across tabs, independently of the selected history entry.
  useAttemptPolling(live?.project_id ?? '', live, pollingElsewhere, getExecutionAttempt, updateLiveAttempt, showPollingError);
  return isExecutionActive(live);
}
