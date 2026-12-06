import { useEffect } from 'react';
import { useStore } from '../../store';
import { selectProject } from '../project/store';

export function useExecutionProgress() {
  const project = useStore(selectProject);
  const subscribe = useStore((state) => state.subscribeExecutionProgress);
  useEffect(() => {
    if (project) return subscribe(project.id);
  }, [project, subscribe]);
}
