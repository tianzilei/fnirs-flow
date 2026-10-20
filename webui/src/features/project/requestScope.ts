import type { StoreGet } from '../../store/types';

export function createProjectRequestScope(get: StoreGet) {
  let selection = 0;
  let flow = 0;
  const requests = new Map<string, number>();
  return {
    select() {
      const generation = ++selection;
      ++flow;
      return () => generation === selection;
    },
    flowChanged() { ++flow; },
    begin(channel: string, flowSensitive = true, projectId = get().project?.id) {
      const generation = selection;
      const flowGeneration = flow;
      const request = (requests.get(channel) ?? 0) + 1;
      requests.set(channel, request);
      const isProjectCurrent = () => generation === selection && projectId === get().project?.id;
      return {
        isProjectCurrent,
        isCurrent: () => isProjectCurrent() && requests.get(channel) === request
          && (!flowSensitive || flowGeneration === flow),
      };
    },
  };
}

const scopes = new WeakMap<StoreGet, ReturnType<typeof createProjectRequestScope>>();

export function projectRequestScope(get: StoreGet) {
  let scope = scopes.get(get);
  if (!scope) {
    scope = createProjectRequestScope(get);
    scopes.set(get, scope);
  }
  return scope;
}
