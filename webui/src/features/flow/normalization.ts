import type { ValidationResult } from '../../api/generated';

// The wire schema permits omitted lists. A malformed response must never
// turn a failed or incomplete check into a successful validation.
export function normalizeValidation(result: ValidationResult): Required<ValidationResult> {
  const { is_valid, errors = [], warnings = [], risks = [] } = result ?? {};
  if (typeof is_valid !== 'boolean'
    || !Array.isArray(errors) || !errors.every(item => typeof item === 'string')
    || !Array.isArray(warnings) || !warnings.every(item => typeof item === 'string')
    || !Array.isArray(risks) || !risks.every(item => item && typeof item === 'object' && !Array.isArray(item))) {
    return {
      is_valid: false, errors: ['Incomplete validation response. Run validation again.'], warnings: [], risks: [],
    };
  }
  return {
    is_valid: is_valid && !errors.length && !risks.some(risk => risk.severity === 'fatal'),
    errors, warnings, risks,
  };
}

export type FlowPayload = Record<string, unknown> & {
  schema_version?: string;
  flow_atoms?: unknown[];
  nodes?: unknown[];
};

export function normalizeFlowPayload(payload: FlowPayload): FlowPayload {
  const source = Array.isArray(payload.flow_atoms)
    ? payload.flow_atoms
    : Array.isArray(payload.nodes)
      ? payload.nodes
      : [];
  const flow_atoms = source.map((value) => {
    if (!value || typeof value !== 'object') return value;
    const atom = { ...(value as Record<string, unknown>) };
    if (!atom.atom_type && atom.type) atom.atom_type = atom.type;
    delete atom.type;
    return atom;
  });
  const normalized = { ...payload, schema_version: payload.schema_version ?? '0.4.0', flow_atoms };
  delete normalized.nodes;
  return normalized;
}

export function withDiscoveredDatasetDefault(
  flow: FlowPayload, datasetId?: string, previousFlow?: FlowPayload,
): FlowPayload {
  if (!datasetId || !flow.flow_atoms?.length) return flow;
  // Discovery binds the project data separately. Auto-filling a reviewed
  // Flow would change the parameter digest approved by the reviewer.
  const metadata = flow.metadata as { ai_generation?: { confirmed_flow_sha256?: string } } | undefined;
  if (metadata?.ai_generation?.confirmed_flow_sha256) return flow;
  const existing = new Set(previousFlow?.flow_id === flow.flow_id
    ? previousFlow?.flow_atoms?.map((value) => (value as Record<string, unknown> | null)?.id)
    : []);
  let changed = false;
  const flow_atoms = flow.flow_atoms.map((value) => {
    const atom = value as Record<string, unknown> | null;
    if (!atom || (atom.operation || atom.template_id || atom.atom_type) !== 'dataset_discovery'
      || existing.has(atom.id)) return value;
    const config = atom.config as Record<string, unknown> | undefined;
    if (typeof config?.dataset_id === 'string' && config.dataset_id.trim()) return value;
    const parameterId = (atom.parameters as Record<string, unknown> | undefined)?.dataset_id;
    changed = true;
    return {
      ...atom,
      config: { ...config, dataset_id: typeof parameterId === 'string' && parameterId.trim() ? parameterId : datasetId },
      readiness_status: atom.readiness_status === 'not_configured' ? 'configured' : atom.readiness_status,
    };
  });
  return changed ? { ...flow, flow_atoms } : flow;
}

export function serializeFlowPayload(payload: FlowPayload, schemaVersion = '0.4.0'): FlowPayload {
  const canonical = normalizeFlowPayload(payload);
  if (schemaVersion === '0.1.0') {
    const nodes = (canonical.flow_atoms ?? []).map((value) => {
      if (!value || typeof value !== 'object') return value;
      const atom = { ...(value as Record<string, unknown>) };
      atom.type = atom.atom_type;
      return atom;
    });
    const legacy = { ...canonical, schema_version: schemaVersion, nodes };
    delete legacy.flow_atoms;
    return legacy;
  }
  return { ...canonical, schema_version: schemaVersion };
}
