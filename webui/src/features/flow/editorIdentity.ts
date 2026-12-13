import { normalizeFlowPayload } from './normalization.ts';

export function parameterFields(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

export function parameterValue(value: unknown): string | undefined {
  return JSON.stringify(value, (_, item: unknown) =>
    item && typeof item === 'object' && !Array.isArray(item)
      ? Object.fromEntries(Object.keys(item).sort().map((key) => [key, (item as Record<string, unknown>)[key]]))
      : item,
  );
}

export function editorIdentity(flow: Record<string, unknown>): string | undefined {
  const normalized = normalizeFlowPayload(flow);
  const metadata = { ...parameterFields(normalized.metadata) };
  const checklist = { ...parameterFields(metadata.checklist) };
  if (checklist.recommendation_source === 'flow_atoms') {
    delete checklist.scenario_id;
    delete checklist.updated_at;
    delete checklist.recommendation_source;
  }
  if (Object.keys(checklist).length) metadata.checklist = checklist;
  else delete metadata.checklist;
  if (Object.keys(metadata).length) normalized.metadata = metadata;
  else delete normalized.metadata;
  return parameterValue(normalized);
}


// Identity ignores auto-derived checklist labels. Flow objects are updated immutably.
const identities = new WeakMap<object, string | undefined>();

function identity(flow: Record<string, unknown>) {
  if (!identities.has(flow)) identities.set(flow, editorIdentity(flow));
  return identities.get(flow);
}

export function hasDraftChanges(flow: Record<string, unknown>, savedFlow: Record<string, unknown> | null) {
  if (flow === savedFlow) return false;
  if (!savedFlow) return Object.keys(flow).length > 0;
  return identity(flow) !== identity(savedFlow);
}

const analysisIdentities = new WeakMap<object, string | undefined>();

function analysisIdentity(flow: Record<string, unknown>) {
  if (!analysisIdentities.has(flow)) {
    const normalized = normalizeFlowPayload(flow);
    normalized.flow_atoms = normalized.flow_atoms?.map(item => {
      if (!item || typeof item !== 'object') return item;
      const { position: _position, ...atom } = item as Record<string, unknown>;
      return atom;
    });
    analysisIdentities.set(flow, editorIdentity(normalized));
  }
  return analysisIdentities.get(flow);
}

export function hasAnalysisChanges(flow: Record<string, unknown>, saved: Record<string, unknown> | null) {
  return !saved || analysisIdentity(flow) !== analysisIdentity(saved);
}
