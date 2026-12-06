import { getGuidedConfirmation, getGuidedPlan, getGuidedTask, type TaskPlan } from '../../api/client';

export const GUIDED_REVISION_CHANGED = 'The project changed while checking its guided plan. Reload the task and review the current plan.';

export async function readGuidedPlan(projectId: string, signal: AbortSignal) {
  const receipt = await getGuidedConfirmation(projectId, signal);
  if (receipt.status === 'current' && receipt.confirmation) {
    return { revision: receipt.revision, plan: receipt.confirmation.plan, confirmation: receipt.confirmation };
  }
  const plan = await getGuidedPlan(projectId, signal);
  if (plan.revision !== receipt.revision) throw new Error(GUIDED_REVISION_CHANGED);
  return { revision: receipt.revision, plan, confirmation: null };
}

export async function readSavedGuidedPlan(projectId: string, signal: AbortSignal) {
  const task = await getGuidedTask(projectId, '', signal);
  if (!task.active || !task.selection || task.records.length === 0) return null;
  const saved = await readGuidedPlan(projectId, signal);
  if (saved.revision !== task.revision) throw new Error(GUIDED_REVISION_CHANGED);
  return saved;
}

export function excludedConditions(plan: TaskPlan): string[] {
  const policy = plan.effective_parameters.design_matrix;
  const excluded: unknown = policy && typeof policy === 'object' && 'excluded_event_conditions' in policy
    ? policy.excluded_event_conditions : null;
  const names = new Set(Array.isArray(excluded) ? excluded.filter((name) => typeof name === 'string') : []);
  for (const record of Object.values(plan.records)) {
    const conditions = record && typeof record === 'object' && 'excluded_conditions' in record
      ? record.excluded_conditions : null;
    if (conditions && typeof conditions === 'object' && !Array.isArray(conditions)) {
      for (const name of Object.keys(conditions)) names.add(name);
    }
  }
  return [...names];
}
