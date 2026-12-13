type Condition = string | ({ name: string } & Record<string, unknown>);
type Contrast = string | Record<string, unknown>;

function list(value: unknown): unknown[] {
  if (typeof value === 'string') {
    try { value = JSON.parse(value); } catch { return []; }
  }
  return Array.isArray(value) ? value : [];
}

export function conditionName(condition: Condition): string {
  return (typeof condition === 'string' ? condition : condition.name).trim();
}

export function studyConditions(value: unknown): Condition[] {
  return list(value).filter((item): item is Condition => typeof item === 'string'
    || Boolean(item && typeof item === 'object' && typeof (item as Record<string, unknown>).name === 'string'));
}

export function studyContrasts(value: unknown): Contrast[] {
  return list(value).filter((item): item is Contrast => typeof item === 'string'
    || Boolean(item && typeof item === 'object' && !Array.isArray(item)));
}

export function contrastName(contrast: Contrast): string {
  return typeof contrast === 'string' ? contrast.replace(/ /g, '_') : String(contrast.name ?? '');
}

export function parseContrastWeight(text: string): number | null {
  if (!/^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(text)) return null;
  const weight = Number(text);
  return Number.isFinite(weight) ? weight : null;
}

export function contrastWeights(contrast: Contrast, names: string[]): Map<string, number> {
  if (typeof contrast === 'string') {
    const [condition, baseline] = contrast.split('>', 2).map((part) => part.trim());
    return new Map(baseline === undefined
      ? names.slice(0, 1).map((name) => [name, 1])
      : [[condition, 1], [baseline, -1]]);
  }
  const conditions = Array.isArray(contrast.conditions) ? contrast.conditions : names;
  if (Array.isArray(contrast.weights)) {
    return new Map(contrast.weights.flatMap((weight, index) =>
      typeof weight === 'number' && Number.isFinite(weight) && typeof conditions[index] === 'string'
        ? [[conditions[index], weight] as [string, number]] : []));
  }
  if (typeof contrast.condition === 'string' && typeof contrast.baseline === 'string') {
    return new Map([[contrast.condition, 1], [contrast.baseline, -1]]);
  }
  return new Map();
}

export function namedContrast(
  contrast: Contrast, names: string[], weights: Map<string, number>, name = contrastName(contrast),
) {
  const definition = typeof contrast === 'object' ? contrast : {};
  return { ...definition, name, conditions: names, weights: names.map((condition) => weights.get(condition) ?? 0) };
}

export function updateStudyDesignOverlays(
  flow: Record<string, unknown>, previous: Record<string, unknown>, changes: Record<string, unknown>,
): Record<string, unknown> {
  const keys = ['conditions', 'contrasts', 'excluded_event_conditions'].filter((key) => key in changes);
  if (!keys.length) return flow;

  const projectDesign = flow.study_design as Record<string, unknown> | undefined;
  const overrides = projectDesign && keys.filter((key) => Object.prototype.hasOwnProperty.call(projectDesign, key));
  if (overrides?.length) {
    flow = { ...flow, study_design: {
      ...projectDesign, ...Object.fromEntries(overrides.map((key) => [key, changes[key]])),
    } };
  }

  const previousContrasts = studyContrasts(previous.contrasts);
  if (!keys.includes('contrasts') || !Array.isArray(flow.flow_atoms)) return flow;
  const names = studyConditions(previous.conditions).map(conditionName);
  const signature = (contrasts: Contrast[]) => JSON.stringify(contrasts.map((contrast) => [
    contrastName(contrast), [...contrastWeights(contrast, names)].sort(([left], [right]) => left.localeCompare(right)),
  ]));
  const previousSignature = signature(previousContrasts);
  return { ...flow, flow_atoms: flow.flow_atoms.map((atom: Record<string, unknown>) => {
    const config = atom.config as Record<string, unknown> | undefined;
    if (!['contrast', 'estimate_contrast'].includes(String(atom.operation || atom.atom_type))
      || !config || !Array.isArray(config.contrasts)
      || signature(studyContrasts(config.contrasts)) !== previousSignature) return atom;
    // Older generated Flows also stored the project contrast list on the estimate node.
    return { ...atom, config: { ...config, contrasts: changes.contrasts } };
  }) };
}
