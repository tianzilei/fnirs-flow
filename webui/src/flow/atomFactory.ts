import type { Connection, Edge } from 'reactflow';
import type { AtomTemplate, EmptyMarkerSpec, FlowChecklist, FlowChecklistStep } from '../api/client';

export const INTERNAL_CONFIG_KEYS = new Set([
  'source_kind',
  'readiness_status',
  'execution_scope',
  'source_atom_id',
  'source_study_id',
  'target_flow_slot',
  'scenario',
  'execution_readiness',
  'missing_for_execution',
  'confidence',
  'review_required',
  'verification_status',
  'method_note',
  'accuracy_caveat',
]);

export function editableConfig(config: Record<string, unknown>): Record<string, unknown> {
  return Object.fromEntries(Object.entries(config).filter(([key]) => !INTERNAL_CONFIG_KEYS.has(key)));
}

export interface AtomPortRecord {
  name: string;
  direction: 'in' | 'out';
  schema: string;
  required: boolean;
}

export interface OrderPolicy {
  allow_order_violations?: boolean;
  allow_empty_edges?: boolean;
}

export interface ChecklistChoice {
  template_id?: string;
  skipped?: boolean;
  skip_reason?: string;
  atom_id?: string;
  updated_at?: string;
}

export type ChecklistRecommendationTier = 'best' | 'recommended' | 'alternative' | 'off_path';

export interface ChecklistTemplateRecommendation {
  template_id: string;
  tier: ChecklistRecommendationTier;
}

export interface AtomInputStatus {
  name: string;
  schema: string;
  required: boolean;
  connected: boolean;
  source_atom_id?: string;
  source_handle?: string;
}

export interface ConnectSkippedInput {
  target_atom_id: string;
  target_input: string;
  schema: string;
  reason: string;
}

export interface ConnectReport {
  flow: Record<string, unknown>;
  connected_edges: Array<Record<string, unknown>>;
  skipped_inputs: ConnectSkippedInput[];
}

export interface ChecklistAddedAtom {
  slot_id: string;
  atom_id: string;
  template_id: string;
  label: string;
}

export interface ChecklistBuildPreview extends ConnectReport {
  added_atoms: ChecklistAddedAtom[];
}

export interface EmptyRiskRemovalPreview {
  flow: Record<string, unknown>;
  removed_atoms: Array<{ atom_id: string; category: string; slot_id?: string; skip_reason?: string }>;
  cleared_slots: string[];
}

export const categoryOrder: Record<string, number> = {
  data: 0,
  design: 1,
  preprocessing: 2,
  analysis: 3,
  output: 4,
  validation: 5,
  export: 6,
};

const operationAliases: Record<string, string[]> = {
  build_design_matrix: ['design_matrix'],
  optical_density_conversion: ['optical_density'],
  compute_qc: ['qc_metrics', 'signal_qc'],
  estimate_contrast: ['contrast', 'estimate_contrast'],
  filtering: ['bandpass_filter', 'filter'],
  motion_correction: ['tddr_motion_correction', 'motion_correction'],
};

const schemaAliases: Record<string, string> = {
  GLMResult: 'GLMResults',
  ContrastResult: 'ContrastResults',
};

export function schemaAccepts(source: string, target: string): boolean {
  const types = (schema: string) => schema.split('|').map((part) => part.trim()).map((part) => schemaAliases[part] ?? part);
  const accepted = new Set(types(target));
  return types(source).every((part) => accepted.has(part));
}

export function asRecords(value: unknown): Array<Record<string, unknown>> {
  return Array.isArray(value) ? (value as Array<Record<string, unknown>>) : [];
}

export function atomCollectionKey(_flow: Record<string, unknown>): 'flow_atoms' {
  return 'flow_atoms';
}

export function flowAtoms(flow: Record<string, unknown>): Array<Record<string, unknown>> {
  return asRecords(flow.flow_atoms);
}

export function getOrderPolicy(flow: Record<string, unknown>): OrderPolicy {
  const metadata = (flow.metadata as Record<string, unknown>) || {};
  return ((metadata.order_policy as OrderPolicy) || {}) as OrderPolicy;
}

export function withOrderPolicy(flow: Record<string, unknown>, patch: OrderPolicy): Record<string, unknown> {
  const metadata = (flow.metadata as Record<string, unknown>) || {};
  const previous = ((metadata.order_policy as OrderPolicy) || {}) as OrderPolicy;
  return {
    ...flow,
    metadata: {
      ...metadata,
      order_policy: {
        ...previous,
        ...patch,
      },
    },
  };
}

export function withChecklistMetadata(
  flow: Record<string, unknown>,
  scenarioId: string,
  patch: Record<string, unknown> = {}
): Record<string, unknown> {
  const metadata = (flow.metadata as Record<string, unknown>) || {};
  const previous = ((metadata.checklist as Record<string, unknown>) || {}) as Record<string, unknown>;
  return {
    ...flow,
    metadata: {
      ...metadata,
      checklist: {
        ...previous,
        scenario_id: scenarioId,
        updated_at: new Date().toISOString(),
        ...patch,
      },
    },
  };
}

export function getChecklistChoices(flow: Record<string, unknown>): Record<string, ChecklistChoice> {
  const metadata = (flow.metadata as Record<string, unknown>) || {};
  const checklist = ((metadata.checklist as Record<string, unknown>) || {}) as Record<string, unknown>;
  return ((checklist.choices as Record<string, ChecklistChoice>) || {}) as Record<string, ChecklistChoice>;
}

export function getChecklistMetadata(flow: Record<string, unknown>): Record<string, unknown> {
  const metadata = (flow.metadata as Record<string, unknown>) || {};
  return ((metadata.checklist as Record<string, unknown>) || {}) as Record<string, unknown>;
}

export function inferChecklistScenario(flow: Record<string, unknown>): string {
  const templateIds = new Set(
    flowAtoms(flow).flatMap((atom) => [
      atomTemplateId(atom),
      String(atom.operation || ''),
      String(atom.atom_type || ''),
    ])
  );
  const hasAny = (...ids: string[]) => ids.some((id) => templateIds.has(id));
  if (hasAny('ml_model', 'svm_model', 'lda_model', 'cross_validation', 'feature_extraction', 'ml_classification')) {
    return 'ml_classification';
  }
  if (hasAny('connectivity_analysis', 'plv_connectivity', 'coherence_connectivity', 'wtc_connectivity', 'resting_connectivity')) {
    return 'resting_state_connectivity';
  }
  if (hasAny('participant_table_input', 'participant_metadata_validate', 'group_design_matrix', 'linear_mixed_effects_glm', 'site_covariate_glm')) {
    return 'group_analysis';
  }
  return 'task_glm';
}

export function withChecklistChoice(
  flow: Record<string, unknown>,
  scenarioId: string,
  slotId: string,
  choice: ChecklistChoice
): Record<string, unknown> {
  const choices = getChecklistChoices(flow);
  return withChecklistMetadata(flow, scenarioId, {
    choices: {
      ...choices,
      [slotId]: {
        ...(choices[slotId] || {}),
        ...choice,
        updated_at: new Date().toISOString(),
      },
    },
  });
}

export function clearChecklistChoiceForAtom(
  flow: Record<string, unknown>,
  atom: Record<string, unknown>
): Record<string, unknown> {
  const metadata = (atom.metadata as Record<string, unknown>) || {};
  const removedAtomId = String(atom.id || '');
  const slotFromAtom = metadata.checklist_slot_id ? String(metadata.checklist_slot_id) : '';
  const checklist = getChecklistMetadata(flow);
  const choices = getChecklistChoices(flow);
  if (!checklist.scenario_id || Object.keys(choices).length === 0) return flow;

  const nextChoices = Object.fromEntries(
    Object.entries(choices).map(([slotId, choice]) => {
      const linkedToRemovedAtom = choice.atom_id === removedAtomId || slotId === slotFromAtom;
      if (!linkedToRemovedAtom) return [slotId, choice];
      const { atom_id: _atomId, skipped: _skipped, skip_reason: _skipReason, ...rest } = choice;
      return [slotId, rest];
    })
  );
  return withChecklistMetadata(flow, String(checklist.scenario_id), { choices: nextChoices });
}

export function normalizePortRecord(port: Record<string, unknown>, direction?: 'in' | 'out'): AtomPortRecord {
  return {
    name: String(port.name || (direction === 'out' ? 'output' : 'input')),
    direction: direction || (String(port.direction || 'in') === 'out' ? 'out' : 'in'),
    schema: String(port.schema || port.port_schema || port.type || 'unknown'),
    required: port.required !== false,
  };
}

export function getAtomPorts(atom: Record<string, unknown>): AtomPortRecord[] {
  const ports = asRecords(atom.ports);
  if (ports.length > 0) {
    return ports.map((port) => normalizePortRecord(port));
  }
  return [
    ...asRecords(atom.input_ports).map((port) => normalizePortRecord(port, 'in')),
    ...asRecords(atom.output_ports).map((port) => normalizePortRecord(port, 'out')),
  ];
}

export function findPort(
  atom: Record<string, unknown> | undefined,
  handle: string | null | undefined,
  direction: 'in' | 'out'
): AtomPortRecord | undefined {
  if (!atom) return undefined;
  const ports = getAtomPorts(atom).filter((port) => port.direction === direction);
  return handle ? ports.find((port) => port.name === handle) : ports.length === 1 ? ports[0] : undefined;
}

function edgeTargetHandle(edge: Record<string, unknown>): string {
  return String(edge.target_handle || edge.targetHandle || '');
}

function edgeSourceHandle(edge: Record<string, unknown>): string {
  return String(edge.source_handle || edge.sourceHandle || '');
}

function outputSchema(
  atom: Record<string, unknown>,
  port: AtomPortRecord,
  atomById: Map<string, Record<string, unknown>>,
  edges: Array<Record<string, unknown>>,
  visited = new Set<string>()
): string {
  if (port.schema !== 'same as input') return port.schema;
  const id = String(atom.id);
  if (visited.has(id)) return port.schema;
  const inputs = getAtomPorts(atom).filter((item) => item.direction === 'in');
  if (inputs.length !== 1) return port.schema;
  const incoming = edges.filter((edge) => String(edge.target) === id && edgeTargetHandle(edge) === inputs[0].name);
  if (incoming.length !== 1 || incoming[0].adapter_id ||
      (incoming[0].data as Record<string, unknown> | undefined)?.adapter_id) return port.schema;
  const source = atomById.get(String(incoming[0].source));
  const sourcePort = findPort(source, edgeSourceHandle(incoming[0]), 'out');
  if (!source || !sourcePort) return port.schema;
  visited.add(id);
  const resolved = outputSchema(source, sourcePort, atomById, edges, visited);
  return schemaAccepts(resolved, inputs[0].schema) ? resolved : port.schema;
}

export function displayedAtomPorts(flow: Record<string, unknown>, atom: Record<string, unknown>): AtomPortRecord[] {
  const ports = getAtomPorts(atom);
  if (!ports.some((port) => port.direction === 'out' && port.schema === 'same as input')) return ports;
  const atomById = new Map(flowAtoms(flow).map((item) => [String(item.id), item]));
  const edges = asRecords(flow.edges);
  return ports.map((port) => port.direction === 'out' ? { ...port, schema: outputSchema(atom, port, atomById, edges) } : port);
}

function orderAllowsConnection(source: Record<string, unknown>, target: Record<string, unknown>, policy: OrderPolicy): boolean {
  if (policy.allow_order_violations) return true;
  const contract = (atom: Record<string, unknown>, key: string) => {
    const metadata = atom.metadata as Record<string, unknown> | undefined;
    const value = (metadata?.order_contract as Record<string, unknown> | undefined)?.[key];
    return Array.isArray(value) ? value : [];
  };
  const sourceCategory = String(source.category || '');
  const targetCategory = String(target.category || '');
  const downstream = contract(source, 'allowed_downstream_categories');
  const upstream = contract(target, 'allowed_upstream_categories');
  if (downstream.length && !downstream.includes(targetCategory)) return false;
  if (upstream.length && !upstream.includes(sourceCategory)) return false;
  if (downstream.includes(targetCategory) || upstream.includes(sourceCategory)) return true;
  if (targetCategory === 'design' && sourceCategory === 'preprocessing' &&
      ['design_matrix', 'build_design_matrix'].includes(String(target.operation || target.atom_type))) return true;
  const sourceRank = categoryOrder[sourceCategory];
  const targetRank = categoryOrder[targetCategory];
  return sourceRank === undefined || targetRank === undefined || sourceRank <= targetRank;
}

export function nextEdgeId(edges: Array<{ id: string }>, source: string, target: string): string {
  const prefix = `edge-${source}-${target}-`;
  const existing = new Set(edges.map((edge) => edge.id));
  let index = edges.length + 1;
  while (existing.has(prefix + index)) index += 1;
  return prefix + index;
}

export function atomTemplateId(atom: Record<string, unknown>) {
  const metadata = (atom.metadata as Record<string, unknown>) || {};
  return String(atom.template_id || metadata.template_id || '');
}

export function atomMatchesChecklistStep(atom: Record<string, unknown>, step: FlowChecklistStep) {
  const templateId = atomTemplateId(atom);
  const atomType = String(atom.atom_type || '');
  const operation = String(atom.operation || '');
  const kind = operation || templateId || atomType;
  if (step.slot_id === 'study_design' && ['design_matrix', 'build_design_matrix'].includes(kind) &&
      getAtomPorts(atom).some((port) => port.direction === 'in' && port.schema === 'DataManifest')) return true;
  const identifiers = new Set([templateId, kind, ...(operationAliases[kind] ?? [])]);
  return [...checklistStepTemplateIds(step), ...step.recommended_atom_types].some((id) => identifiers.has(id));
}

export function checklistStepTemplateIds(step: FlowChecklistStep): string[] {
  return Array.from(new Set([
    step.default_template_id,
    ...step.recommended_template_ids,
    ...step.alternative_template_ids,
  ].filter(Boolean)));
}

export function checklistTemplateRecommendations(step: FlowChecklistStep): ChecklistTemplateRecommendation[] {
  return checklistStepTemplateIds(step).map((templateId) => {
    let tier: ChecklistRecommendationTier = 'alternative';
    if (templateId === step.default_template_id) tier = 'best';
    else if (step.recommended_template_ids.includes(templateId)) tier = 'recommended';
    return { template_id: templateId, tier };
  });
}

export function recommendationTierForTemplate(
  recommendations: ChecklistTemplateRecommendation[],
  template: Pick<AtomTemplate, 'id' | 'operation'>
): ChecklistRecommendationTier {
  return recommendations.find((item) => item.template_id === template.id || item.template_id === template.operation)?.tier || 'off_path';
}

export function recommendationReasonForTemplate(
  recommendations: ChecklistTemplateRecommendation[],
  template: Pick<AtomTemplate, 'id' | 'operation' | 'input_ports' | 'output_ports'>
): string {
  const tier = recommendationTierForTemplate(recommendations, template);
  if (tier === 'best') return 'Default for this step';
  if (tier === 'recommended') {
    const hasInputs = template.input_ports.length > 0;
    const hasOutputs = template.output_ports.length > 0;
    if (hasInputs && hasOutputs) return 'Matches this processing slot';
    if (hasInputs) return 'Consumes the expected input';
    if (hasOutputs) return 'Produces the expected output';
    return 'Recommended for this step';
  }
  if (tier === 'alternative') return 'Alternative path';
  return '';
}

export function connectSkipReasonText(reason: string): string {
  const labels: Record<string, string> = {
    already_connected: 'Already linked',
    no_upstream_atoms: 'Add an upstream atom first',
    schema_mismatch: 'Needs a matching output or adapter',
    upstream_not_allowed: 'Choose an earlier checklist atom',
    would_create_cycle: 'Would create a loop',
    order_policy_blocked: 'Blocked by order policy',
    no_schema_match: 'No compatible output found',
  };
  return labels[reason] || reason.replace(/_/g, ' ');
}

export function findChecklistStepTemplate(
  step: FlowChecklistStep,
  templates: AtomTemplate[],
  selectedId?: string
): AtomTemplate | undefined {
  return [selectedId, ...checklistStepTemplateIds(step)]
    .filter((id): id is string => Boolean(id))
    .map((id) => templates.find((item) => item.id === id || item.legacy_template_ids?.includes(id))
      ?? templates.find((item) => item.operation === id))
    .find(Boolean);
}

export function firstChecklistStepAtom(
  atoms: Array<Record<string, unknown>>,
  step: FlowChecklistStep
): Record<string, unknown> | undefined {
  return atoms.find((atom) => atomMatchesChecklistStep(atom, step));
}

export function getAtomInputStatuses(
  flow: Record<string, unknown>,
  atom: Record<string, unknown>
): AtomInputStatus[] {
  const atomById = new Map(flowAtoms(flow).map((item) => [String(item.id), item]));
  const targetId = String(atom.id);
  const edges = asRecords(flow.edges);
  const inputs = getAtomPorts(atom).filter((port) => port.direction === 'in');
  if (atomTemplateId(atom) === 'atom_first_level_glm' && inputs.length === 1
      && inputs[0].name === 'input_data' && inputs[0].schema === 'HaemoglobinData + DesignMatrix') {
    const incoming = edges.filter((edge) => String(edge.target) === targetId);
    return [['haemoglobin', 'HaemoglobinData'], ['design_matrix', 'DesignMatrix']].map(([name, schema]) => {
      const matching = incoming.filter((edge) => {
        if (edgeTargetHandle(edge) !== 'input_data' || edge.adapter_id) return false;
        const source = atomById.get(String(edge.source));
        const port = findPort(source, edgeSourceHandle(edge), 'out');
        return Boolean(source && port && outputSchema(source, port, atomById, edges) === schema);
      });
      const edge = incoming.length <= 2 && matching.length === 1 ? matching[0] : undefined;
      return { name, schema, required: true, connected: Boolean(edge),
        ...(edge && { source_atom_id: String(edge.source), source_handle: edgeSourceHandle(edge) }) };
    });
  }
  return inputs
    .map((port) => {
      const edge = edges.find(
        (candidate) => String(candidate.target) === targetId && edgeTargetHandle(candidate) === port.name
      );
      if (!edge) {
        return {
          name: port.name,
          schema: port.schema,
          required: port.required,
          connected: false,
        };
      }
      const source = atomById.get(String(edge.source));
      return {
        name: port.name,
        schema: port.schema,
        required: port.required,
        connected: true,
        source_atom_id: source ? String(source.id) : String(edge.source || ''),
        source_handle: edgeSourceHandle(edge),
      };
    });
}

export function templatePorts(template: AtomTemplate): AtomPortRecord[] {
  if (template.ports && template.ports.length > 0) {
    return template.ports.map((port) => normalizePortRecord(port as unknown as Record<string, unknown>));
  }
  return [
    ...template.input_ports.map((port) => ({ ...port, direction: 'in' as const })),
    ...template.output_ports.map((port) => ({ ...port, direction: 'out' as const })),
  ];
}

export function createFlowAtomFromTemplate(template: AtomTemplate, id: string, position: { x: number; y: number }) {
  const blueprint = { ...(template.flow_atom_blueprint || {}) };
  const ports = asRecords(blueprint.ports).length > 0
    ? asRecords(blueprint.ports).map((port) => ({ ...port, ...normalizePortRecord(port) }))
    : templatePorts(template);
  const blueprintMetadata = (blueprint.metadata as Record<string, unknown>) || {};
  return {
    ...blueprint,
    id,
    atom_type: String(blueprint.atom_type || template.atom_type),
    template_id: String(blueprint.template_id || template.id),
    category: String(blueprint.category || template.category),
    origin: String(blueprint.origin || template.origin || 'builtin'),
    operation: String(blueprint.operation || template.operation || template.atom_type),
    ports,
    evidence_refs: blueprint.evidence_refs || template.evidence_refs,
    readiness_status: String(blueprint.readiness_status || template.default_readiness_status || 'not_configured'),
    execution_status: String(blueprint.execution_status || 'not_run'),
    security_status: String(blueprint.security_status || 'trusted'),
    execution_scope: String(blueprint.execution_scope || template.default_execution_scope || 'run'),
    config: editableConfig({ ...(template.default_config || {}), ...((blueprint.config as Record<string, unknown>) || {}) }),
    metadata: {
      ...blueprintMetadata,
      template_id: template.id,
      parameter_options: template.parameter_options || {},
      parameter_specs: template.parameter_specs || {},
    },
    position,
  };
}

export function createEmptyMarkerAtom(spec: EmptyMarkerSpec, index: number) {
  const ports: AtomPortRecord[] = [
    { name: 'marker_in', direction: 'in', schema: spec.input_schema, required: false },
    { name: 'marker_out', direction: 'out', schema: spec.output_schema, required: false },
  ];
  return {
    id: spec.atom_id,
    atom_id: spec.atom_id,
    atom_type: 'empty_marker',
    type: 'empty_marker',
    template_id: spec.template_id,
    category: spec.category,
    origin: 'builtin',
    operation: 'empty_marker',
    description: `${spec.label}; no processing is executed.`,
    ports,
    input_ports: ports.filter((port) => port.direction === 'in'),
    output_ports: ports.filter((port) => port.direction === 'out'),
    evidence_refs: [],
    readiness_status: 'ready',
    execution_status: 'not_run',
    security_status: 'trusted',
    parameters: {},
    config: {
      empty_processing: true,
      state_marker: spec.atom_id,
      no_op: true,
      input_schema: spec.input_schema,
      output_schema: spec.output_schema,
    },
    metadata: {
      empty_atom: true,
      auto_generated_empty_atom: true,
      skipped_processing_category: spec.category,
      input_schema: spec.input_schema,
      output_schema: spec.output_schema,
    },
    position: { x: 680, y: 110 + index * 118 },
  };
}

export function generateAtomId(flow: Record<string, unknown>, template: Pick<AtomTemplate, 'operation' | 'atom_type' | 'id'>) {
  const baseId = template.operation || template.atom_type || template.id;
  const existingIds = new Set(flowAtoms(flow).map((atom) => String(atom.id)));
  let index = existingIds.size + 1;
  let id = `${baseId}_${index}`;
  while (existingIds.has(id)) {
    index += 1;
    id = `${baseId}_${index}`;
  }
  return id;
}

export function addAtomToFlow(flow: Record<string, unknown>, atom: Record<string, unknown>): Record<string, unknown> {
  const atomKey = atomCollectionKey(flow);
  const nextAtoms = [...asRecords(flow[atomKey]), atom];
  return {
    ...flow,
    [atomKey]: nextAtoms,
  };
}

export function addTemplateAtomToFlow(
  flow: Record<string, unknown>,
  template: AtomTemplate,
  position: { x: number; y: number }
) {
  const id = generateAtomId(flow, template);
  const atom = createFlowAtomFromTemplate(template, id, position);
  return { flow: addAtomToFlow(flow, atom), atom };
}

export function addMissingEmptyMarkerAtoms(
  flow: Record<string, unknown>,
  specs: EmptyMarkerSpec[]
): Record<string, unknown> {
  if (specs.length === 0) return flow;
  let nextFlow = flow;
  const existingIds = new Set(flowAtoms(flow).map((atom) => String(atom.id)));
  specs.forEach((spec, index) => {
    if (!existingIds.has(spec.atom_id)) {
      nextFlow = addAtomToFlow(nextFlow, createEmptyMarkerAtom(spec, index));
      existingIds.add(spec.atom_id);
    }
  });
  return nextFlow;
}

export function addEmptyMarkerForCategory(
  flow: Record<string, unknown>,
  specs: EmptyMarkerSpec[],
  category: string
): Record<string, unknown> {
  const spec = specs.find((item) => item.category === category);
  if (!spec) return flow;
  return addMissingEmptyMarkerAtoms(flow, [spec]);
}

export function removeUnconnectedAutoEmptyMarkerAtoms(flow: Record<string, unknown>): Record<string, unknown> {
  const atomKey = atomCollectionKey(flow);
  const atoms = asRecords(flow[atomKey]);
  const connectedIds = new Set(
    asRecords(flow.edges).flatMap((edge) => [String(edge.source || ''), String(edge.target || '')])
  );
  const nextAtoms = atoms.filter((atom) => {
    const metadata = (atom.metadata as Record<string, unknown>) || {};
    const autoEmpty = metadata.auto_generated_empty_atom === true && (
      atom.operation === 'empty_marker' || atom.atom_type === 'empty_marker' || metadata.empty_atom === true
    );
    return !autoEmpty || connectedIds.has(String(atom.id));
  });

  if (nextAtoms.length === atoms.length) return flow;
  return {
    ...flow,
    [atomKey]: nextAtoms,
  };
}

export function wouldCreateCycle(edges: Edge[], source: string, target: string): boolean {
  const adjacency = new Map<string, string[]>();
  [...edges, { id: '__next__', source, target } as Edge].forEach((edge) => {
    const current = adjacency.get(edge.source) || [];
    current.push(edge.target);
    adjacency.set(edge.source, current);
  });

  const stack = [target];
  const seen = new Set<string>();
  while (stack.length > 0) {
    const current = stack.pop();
    if (!current || seen.has(current)) continue;
    if (current === source) return true;
    seen.add(current);
    stack.push(...(adjacency.get(current) || []));
  }
  return false;
}

export function connectionProblem(
  connection: Connection,
  atoms: Array<Record<string, unknown>>,
  edges: Edge[],
  policy: OrderPolicy
): string | null {
  if (!connection.source || !connection.target) return 'Choose a source and target atom.';
  if (connection.source === connection.target) return 'Self-links are not allowed.';

  const atomById = new Map(atoms.map((atom) => [String(atom.id), atom]));
  const sourceAtom = atomById.get(connection.source);
  const targetAtom = atomById.get(connection.target);
  const sourcePort = findPort(sourceAtom, connection.sourceHandle, 'out');
  const targetPort = findPort(targetAtom, connection.targetHandle, 'in');
  if (!sourceAtom || !targetAtom) return 'Choose atoms that exist on the canvas.';
  if (!sourcePort) return `${String(sourceAtom.id)} has no output port for this link.`;
  if (!targetPort) return `${String(targetAtom.id)} has no input port for this link.`;

  const targetAlreadyConnected = edges.some(
    (edge) =>
      edge.target === connection.target &&
      String(edge.targetHandle || findPort(targetAtom, edge.targetHandle, 'in')?.name || 'input') === targetPort.name
  );
  if (targetAlreadyConnected) return `Input '${targetPort.name}' is already connected.`;

  const sourceSchema = outputSchema(sourceAtom, sourcePort, atomById, asRecords(edges));
  if (!schemaAccepts(sourceSchema, targetPort.schema)) {
    return `Schema mismatch: ${sourceSchema} cannot feed ${targetPort.schema} without an adapter.`;
  }

  if (wouldCreateCycle(edges, connection.source, connection.target)) return 'Cycle blocked: this link would feed a downstream atom back upstream.';

  const sourceCategory = String(sourceAtom?.category || '');
  const targetCategory = String(targetAtom?.category || '');
  if (!orderAllowsConnection(sourceAtom, targetAtom, policy)) {
    return `Order policy blocked: ${sourceCategory} cannot feed earlier-stage ${targetCategory}.`;
  }

  return null;
}

export function connectAtomRequiredInputs(
  flow: Record<string, unknown>,
  targetAtom: Record<string, unknown>,
  allowedSourceIds?: Set<string>
): Record<string, unknown> {
  return connectAtomRequiredInputsWithReport(flow, targetAtom, allowedSourceIds).flow;
}

export function connectAtomRequiredInputsWithReport(
  flow: Record<string, unknown>,
  targetAtom: Record<string, unknown>,
  allowedSourceIds?: Set<string>
): ConnectReport {
  const targetId = String(targetAtom.id);
  const allAtoms = flowAtoms(flow);
  const atoms = allAtoms.filter((item) => String(item.id) !== targetId);
  const atomById = new Map(allAtoms.map((atom) => [String(atom.id), atom]));
  let edges = asRecords(flow.edges);
  const connectedEdges: Array<Record<string, unknown>> = [];
  const skippedInputs: ConnectSkippedInput[] = [];
  const targetPorts = getAtomPorts(targetAtom).filter((port) => port.direction === 'in' && port.required);
  const policy = getOrderPolicy(flow);

  targetPorts.forEach((targetPort) => {
    const alreadyConnected = edges.some(
      (edge) => String(edge.target) === targetId && edgeTargetHandle(edge) === targetPort.name
    );
    if (alreadyConnected) {
      skippedInputs.push({
        target_atom_id: targetId,
        target_input: targetPort.name,
        schema: targetPort.schema,
        reason: 'already_connected',
      });
      return;
    }

    const candidates = atoms
      .map((candidate) => ({
        atom: candidate,
        port: getAtomPorts(candidate).find((port) => port.direction === 'out' &&
          schemaAccepts(outputSchema(candidate, port, atomById, edges), targetPort.schema)),
      }))
      .filter((candidate) => {
        if (!candidate.port) return false;
        if (allowedSourceIds && !allowedSourceIds.has(String(candidate.atom.id))) return false;
        if (!orderAllowsConnection(candidate.atom, targetAtom, policy)) return false;
        const edgeLike = edges.map((edge) => ({
          id: String(edge.id),
          source: String(edge.source),
          target: String(edge.target),
        })) as Edge[];
        return !wouldCreateCycle(edgeLike, String(candidate.atom.id), targetId);
      });
    const source = candidates[candidates.length - 1];
    if (!source?.port) {
      const allOutputAtoms = atoms.filter((atom) => getAtomPorts(atom).some((port) => port.direction === 'out'));
      const schemaMatches = allOutputAtoms.filter((atom) =>
        getAtomPorts(atom).some((port) => port.direction === 'out' &&
          schemaAccepts(outputSchema(atom, port, atomById, edges), targetPort.schema))
      );
      const allowedSchemaMatches = allowedSourceIds
        ? schemaMatches.filter((atom) => allowedSourceIds.has(String(atom.id)))
        : schemaMatches;
      const edgeLike = edges.map((edge) => ({
        id: String(edge.id),
        source: String(edge.source),
        target: String(edge.target),
      })) as Edge[];
      const cycleFreeMatches = allowedSchemaMatches.filter((atom) => !wouldCreateCycle(edgeLike, String(atom.id), targetId));
      const orderAllowedMatches = cycleFreeMatches.filter((atom) => orderAllowsConnection(atom, targetAtom, policy));
      let reason = 'no_schema_match';
      if (allOutputAtoms.length === 0) reason = 'no_upstream_atoms';
      else if (schemaMatches.length === 0) reason = 'schema_mismatch';
      else if (allowedSourceIds && allowedSchemaMatches.length === 0) reason = 'upstream_not_allowed';
      else if (cycleFreeMatches.length === 0) reason = 'would_create_cycle';
      else if (orderAllowedMatches.length === 0) reason = 'order_policy_blocked';
      skippedInputs.push({
        target_atom_id: targetId,
        target_input: targetPort.name,
        schema: targetPort.schema,
        reason,
      });
      return;
    }

    const edge = {
      id: nextEdgeId(edges.map((item) => ({ id: String(item.id) })), String(source.atom.id), targetId),
      source: String(source.atom.id),
      target: targetId,
      source_handle: source.port.name,
      target_handle: targetPort.name,
    };
    edges = [...edges, edge];
    connectedEdges.push(edge);
  });

  return { flow: { ...flow, edges }, connected_edges: connectedEdges, skipped_inputs: skippedInputs };
}

export function connectChecklistAtoms(flow: Record<string, unknown>, checklist: FlowChecklist): Record<string, unknown> {
  return connectChecklistAtomsWithReport(flow, checklist).flow;
}

export function connectChecklistAtomsWithReport(
  flow: Record<string, unknown>,
  checklist: FlowChecklist
): ConnectReport {
  let nextFlow = flow;
  const connectedEdges: Array<Record<string, unknown>> = [];
  const skippedInputs: ConnectSkippedInput[] = [];
  checklist.steps.forEach((step, index) => {
    const atoms = flowAtoms(nextFlow);
    const target = firstChecklistStepAtom(atoms, step);
    if (!target) return;
    const allowedSources = new Set<string>(
      checklist.steps.slice(0, index).flatMap((upstreamStep) => {
        const upstreamAtom = firstChecklistStepAtom(atoms, upstreamStep);
        return upstreamAtom ? [String(upstreamAtom.id)] : [];
      })
    );
    step.depends_on.forEach((slotId) => {
      const upstreamStep = checklist.steps.find((candidate) => candidate.slot_id === slotId);
      const upstreamAtom = upstreamStep ? firstChecklistStepAtom(atoms, upstreamStep) : undefined;
      if (upstreamAtom) allowedSources.add(String(upstreamAtom.id));
    });
    const report = connectAtomRequiredInputsWithReport(
      nextFlow,
      target,
      allowedSources.size > 0 ? allowedSources : undefined
    );
    nextFlow = report.flow;
    connectedEdges.push(...report.connected_edges);
    skippedInputs.push(...report.skipped_inputs);
  });
  return { flow: nextFlow, connected_edges: connectedEdges, skipped_inputs: skippedInputs };
}

function checklistStepSkipped(atoms: Array<Record<string, unknown>>, step: FlowChecklistStep): boolean {
  if (!step.allow_empty_marker) return false;
  return atoms.some((atom) => {
    const metadata = (atom.metadata as Record<string, unknown>) || {};
    return (
      (atom.operation === 'empty_marker' || atom.atom_type === 'empty_marker' || metadata.empty_atom === true) &&
      metadata.skipped_processing_category === step.category
    );
  });
}

export function buildChecklistMissingSequence(
  flow: Record<string, unknown>,
  checklist: FlowChecklist,
  templates: AtomTemplate[],
  choices: Record<string, ChecklistChoice> = {}
): ChecklistBuildPreview {
  let nextFlow = flow;
  const completed = new Set<string>();
  const addedAtoms: ChecklistAddedAtom[] = [];
  const connectedEdges: Array<Record<string, unknown>> = [];
  const skippedInputs: ConnectSkippedInput[] = [];

  checklist.steps.forEach((step, index) => {
    const currentAtoms = flowAtoms(nextFlow);
    const existing = firstChecklistStepAtom(currentAtoms, step);
    const skipped = checklistStepSkipped(currentAtoms, step);
    if (existing || skipped) {
      completed.add(step.slot_id);
      return;
    }
    if (step.depends_on.some((slot) => !completed.has(slot))) return;
    const template = findChecklistStepTemplate(step, templates, choices[step.slot_id]?.template_id);
    if (!template) return;
    const added = addTemplateAtomToFlow(nextFlow, template, {
      x: 120 + (index % 3) * 250,
      y: 90 + Math.floor(index / 3) * 150,
    });
    nextFlow = withChecklistChoice(added.flow, checklist.scenario_id, step.slot_id, {
      template_id: template.id,
      atom_id: String(added.atom.id),
      skipped: false,
    });
    addedAtoms.push({
      slot_id: step.slot_id,
      atom_id: String(added.atom.id),
      template_id: template.id,
      label: step.label,
    });
    const report = connectAtomRequiredInputsWithReport(nextFlow, added.atom);
    nextFlow = report.flow;
    connectedEdges.push(...report.connected_edges);
    skippedInputs.push(...report.skipped_inputs);
    completed.add(step.slot_id);
  });

  return { flow: nextFlow, added_atoms: addedAtoms, connected_edges: connectedEdges, skipped_inputs: skippedInputs };
}

export function previewEmptyRiskRemoval(flow: Record<string, unknown>): EmptyRiskRemovalPreview {
  const atomKey = atomCollectionKey(flow);
  const atoms = asRecords(flow[atomKey]);
  const removedAtoms: EmptyRiskRemovalPreview['removed_atoms'] = [];
  const clearedSlots = new Set<string>();
  const nextAtoms = atoms.filter((atom) => {
    const metadata = (atom.metadata as Record<string, unknown>) || {};
    const empty = atom.operation === 'empty_marker' || atom.atom_type === 'empty_marker' || metadata.empty_atom === true;
    if (!empty) return true;
    removedAtoms.push({
      atom_id: String(atom.id),
      category: String(metadata.skipped_processing_category || atom.category || ''),
      slot_id: metadata.checklist_slot_id ? String(metadata.checklist_slot_id) : undefined,
      skip_reason: metadata.skip_reason ? String(metadata.skip_reason) : undefined,
    });
    if (metadata.checklist_slot_id) clearedSlots.add(String(metadata.checklist_slot_id));
    return false;
  });
  const removedIds = new Set(removedAtoms.map((atom) => atom.atom_id));
  const nextEdges = asRecords(flow.edges).filter(
    (edge) => !removedIds.has(String(edge.source || '')) && !removedIds.has(String(edge.target || ''))
  );
  const metadata = (flow.metadata as Record<string, unknown>) || {};
  const checklist = ((metadata.checklist as Record<string, unknown>) || {}) as Record<string, unknown>;
  const choices = ((checklist.choices as Record<string, ChecklistChoice>) || {}) as Record<string, ChecklistChoice>;
  const nextChoices = Object.fromEntries(
    Object.entries(choices).map(([slotId, choice]) => {
      if (!clearedSlots.has(slotId)) return [slotId, choice];
      const { skipped: _skipped, skip_reason: _skipReason, ...rest } = choice;
      return [slotId, rest];
    })
  );
  const nextFlow = {
    ...flow,
    [atomKey]: nextAtoms,
    edges: nextEdges,
    metadata: {
      ...metadata,
      order_policy: {
        ...((metadata.order_policy as OrderPolicy) || {}),
        allow_empty_edges: false,
      },
      checklist: {
        ...checklist,
        choices: nextChoices,
        updated_at: new Date().toISOString(),
      },
    },
  };
  return { flow: nextFlow, removed_atoms: removedAtoms, cleared_slots: [...clearedSlots] };
}

export function generateChecklistReport(flow: Record<string, unknown>, checklist: FlowChecklist) {
  const atoms = flowAtoms(flow);
  const choices = getChecklistChoices(flow);
  const completed = new Set<string>();
  const steps = checklist.steps.map((step) => {
    const atom = firstChecklistStepAtom(atoms, step);
    const skipped = checklistStepSkipped(atoms, step) || choices[step.slot_id]?.skipped === true;
    const blocked_by = step.depends_on.filter((slot) => !completed.has(slot));
    const input_statuses = atom ? getAtomInputStatuses(flow, atom) : [];
    const missing_inputs = input_statuses.filter((input) => input.required && !input.connected).map((input) => input.schema);
    let status = step.required ? 'missing' : 'optional';
    if (atom && missing_inputs.length === 0) status = 'complete';
    else if (atom) status = 'needs_link';
    else if (skipped) status = 'skipped';
    else if (blocked_by.length > 0) status = 'blocked';
    if (status === 'complete' || status === 'skipped') completed.add(step.slot_id);
    return {
      slot_id: step.slot_id,
      label: step.label,
      required: step.required,
      status,
      atom_id: atom ? String(atom.id) : choices[step.slot_id]?.atom_id || '',
      template_id: atom ? atomTemplateId(atom) : choices[step.slot_id]?.template_id || '',
      skipped,
      skip_reason: choices[step.slot_id]?.skip_reason || '',
      blocked_by,
      missing_inputs,
      input_statuses,
    };
  });
  const metadata = getChecklistMetadata(flow);
  return {
    generated_at: new Date().toISOString(),
    scenario_id: checklist.scenario_id,
    scenario_label: checklist.label,
    checklist_version: checklist.version,
    recommendation_source: metadata.recommendation_source || '',
    summary: {
      total: steps.length,
      complete: steps.filter((step) => step.status === 'complete').length,
      skipped: steps.filter((step) => step.status === 'skipped').length,
      needs_link: steps.filter((step) => step.status === 'needs_link').length,
      missing: steps.filter((step) => step.status === 'missing' || step.status === 'blocked').length,
    },
    steps,
    edges: asRecords(flow.edges).map((edge) => ({
      id: edge.id,
      source: edge.source,
      target: edge.target,
      source_handle: edge.source_handle,
      target_handle: edge.target_handle,
    })),
  };
}
