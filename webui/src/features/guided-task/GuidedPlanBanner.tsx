import { useMemo } from 'react';
import { useAsyncResource } from '../../utils/useAsyncResource';
import { excludedConditions, readSavedGuidedPlan } from './plan';

interface GuidedPlanBannerProps {
  projectId: string;
  flowVersion: string | null;
  compiledRevision: number | undefined;
}

export function GuidedPlanBanner({ projectId, flowVersion, compiledRevision }: GuidedPlanBannerProps) {
  const load = useMemo(() => {
    if (!flowVersion) return null;
    return (signal: AbortSignal) => readSavedGuidedPlan(projectId, signal);
  }, [projectId, flowVersion, compiledRevision]);
  const { data } = useAsyncResource(load);
  if (!data) return null;

  const { plan, confirmation } = data;
  const excluded = excludedConditions(plan);
  return (
    <section className="guided-flow-plan guided-plan-details" aria-label="Saved guided task plan">
      <strong>{confirmation ? 'Confirmed guided analysis plan' : 'Prepared guided analysis plan'}</strong>
      <dl>
        <div>
          <dt>Short-channel regression</dt>
          <dd>{plan.short_channel === 'apply' ? 'Apply' : 'Omit'} · threshold {plan.short_distance_mm} mm
            {plan.omission_reason && <> · {plan.omission_reason}</>}
          </dd>
        </div>
        <div><dt>Excluded event conditions</dt><dd>{excluded.length ? excluded.join(', ') : 'None'}</dd></div>
      </dl>
      <details>
        <summary>Effective parameters for the saved plan</summary>
        <pre>{JSON.stringify({ conditions: plan.conditions, contrasts: plan.contrasts, parameters: plan.effective_parameters }, null, 2)}</pre>
      </details>
    </section>
  );
}
