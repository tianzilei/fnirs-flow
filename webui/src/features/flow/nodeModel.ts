import type { AtomTemplate } from '../../api/client';
import { editableConfig, getAtomPorts } from '../../flow/atomFactory.ts';

export interface NodeDetail {
  id: string;
  display_name: string;
  template_id: string;
  atom_type: string;
  operation: string;
  category: string;
  readiness_status: string;
  config: Record<string, unknown>;
  parameters: Record<string, unknown>;
  parameter_options: Record<string, unknown[]>;
  parameter_specs: Record<string, Record<string, unknown>>;
  ports: Array<{ name: string; direction: string; schema: string }>;
  usesTemplateSnapshot?: boolean;
}

export function atomDisplayName(atom: Record<string, unknown>, templates: AtomTemplate[] = []): string {
  const snapshot = atom.template_snapshot as Record<string, unknown> | undefined;
  const metadata = atom.metadata as Record<string, unknown> | undefined;
  const templateId = atom.template_id || metadata?.template_id;
  const template = templates.find((item) => item.id === templateId)
    ?? templates.find((item) => item.id === atom.operation || item.operation === atom.operation);
  return String(snapshot?.name || atom.label || template?.display_name || atom.operation || atom.atom_type || atom.id);
}

function localTemplateSnapshot(atom: Record<string, unknown>): Record<string, unknown> | undefined {
  const snapshot = atom.template_snapshot as Record<string, unknown> | undefined;
  return atom.origin === 'imported' && snapshot && Object.keys(snapshot).length ? snapshot : undefined;
}

function atomToDetail(atom: Record<string, unknown>): NodeDetail {
  const metadata = (atom.metadata as Record<string, unknown>) || {};
  const snapshot = localTemplateSnapshot(atom);
  return {
    id: String(atom.id),
    display_name: atomDisplayName(atom),
    template_id: String(atom.template_id || metadata.template_id || ''),
    atom_type: String(atom.atom_type || ''),
    operation: String(atom.operation || ''),
    category: String(atom.category || ''),
    readiness_status: String(atom.readiness_status || atom.status || ''),
    config: (atom.config as Record<string, unknown>) || {},
    parameters: (atom.parameters as Record<string, unknown>) || {},
    parameter_options: {
      ...((snapshot?.parameter_options as Record<string, unknown[]> | undefined) || {}),
      ...((metadata.parameter_options as Record<string, unknown[]> | undefined) || {}),
      ...((atom.parameter_options as Record<string, unknown[]> | undefined) || {}),
    },
    parameter_specs: {
      ...((snapshot?.parameter_specs as Record<string, Record<string, unknown>> | undefined) || {}),
      ...((metadata.parameter_specs as Record<string, Record<string, unknown>> | undefined) || {}),
      ...((atom.parameter_specs as Record<string, Record<string, unknown>> | undefined) || {}),
    },
    ports: getAtomPorts(atom).map(({ name, direction, schema }) => ({ name, direction, schema })),
    ...(snapshot && { usesTemplateSnapshot: true }),
  };
}

function templateForNode(node: NodeDetail, templates: AtomTemplate[]): AtomTemplate | undefined {
  if (node.usesTemplateSnapshot) return undefined;
  const exact = templates.find((template) => template.id === node.template_id);
  if (exact || !node.operation) return exact;
  return templates.find((template) => template.id === node.operation && template.operation === node.operation)
    || templates.find((template) => template.operation === node.operation);
}

function defaultConfig(atom: Record<string, unknown>, templates: AtomTemplate[]): Record<string, unknown> {
  const snapshot = localTemplateSnapshot(atom);
  if (snapshot) return (snapshot.default_config as Record<string, unknown> | undefined) || {};
  const metadata = (atom.metadata as Record<string, unknown> | undefined) || {};
  const preferredIds = [String(atom.template_id || ''), String(metadata.template_id || '')].filter(Boolean);
  const byId = templates.find((item) => preferredIds.includes(item.id));
  if (byId) return byId.default_config || {};
  const operation = String(atom.operation || '');
  const byOperation = operation && templates.find((item) => item.operation === operation || item.id === operation);
  if (byOperation) return byOperation.default_config || {};
  const atomType = String(atom.atom_type || '');
  const matches = atomType ? templates.filter((item) => item.atom_type === atomType || item.id === atomType) : [];
  return matches.length === 1 ? matches[0].default_config || {} : {};
}

export function atomToDetailWithDefaults(atom: Record<string, unknown>, templates: AtomTemplate[]): NodeDetail {
  const detail = atomToDetail(atom);
  return {
    ...detail, display_name: atomDisplayName(atom, templates),
    config: editableConfig({ ...defaultConfig(atom, templates), ...detail.config }),
  };
}

export function visibleParameterEntries(node: NodeDetail): Array<[string, unknown]> {
  const config = { ...node.config, ...node.parameters };
  if (node.operation === 'dataset_discovery' && node.config.dataset_id !== undefined) {
    config.dataset_id = node.config.dataset_id;
  }
  const entries = Object.entries(editableConfig(config));
  return node.operation === 'bids_import' ? entries.filter(([name]) => name !== 'datatype') : entries;
}

export function parameterSpecForNode(
  name: string,
  node: NodeDetail,
  templates: AtomTemplate[],
): Record<string, unknown> {
  const templateSpec = templateForNode(node, templates)?.parameter_specs?.[name] || {};
  return { ...templateSpec, ...(node.parameter_specs[name] || {}) };
}

export function parameterOptionsForNode(
  name: string,
  value: unknown,
  node: NodeDetail,
  templates: AtomTemplate[],
): unknown[] | undefined {
  if (value != null && typeof value !== 'string' && typeof value !== 'number') return undefined;
  const templateOptions = templateForNode(node, templates)?.parameter_options?.[name];
  const seen = new Set<string>();
  const options = (templateOptions ?? node.parameter_options[name] ?? []).filter((option) => {
    if (typeof option !== 'string' && typeof option !== 'number') return false;
    const key = `${typeof option}:${String(option)}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
  return options.length ? options : undefined;
}

export function parameterTypeForValue(value: unknown): string {
  if (typeof value === 'boolean') return 'boolean';
  if (typeof value === 'number') return 'number';
  if (Array.isArray(value) && value.every((item) => typeof item === 'number')) return 'number-list';
  return 'text';
}
