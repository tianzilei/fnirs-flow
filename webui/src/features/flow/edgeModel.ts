import type { Edge, EdgeChange } from 'reactflow';
import { asRecords, findPort } from '../../flow/atomFactory.ts';

export function toCanvasEdges(flow: Record<string, unknown>): Edge[] {
  return asRecords(flow.edges).map((edge) => ({
    id: String(edge.id),
    source: String(edge.source),
    target: String(edge.target),
    sourceHandle: String(edge.source_handle || edge.sourceHandle || '') || undefined,
    targetHandle: String(edge.target_handle || edge.targetHandle || '') || undefined,
    data: edge.adapter_id ? { adapter_id: edge.adapter_id } : undefined,
    animated: true,
    className: 'flow-edge',
  }));
}

export function serializeCanvasEdges(
  flowAtoms: Array<Record<string, unknown>>,
  edges: Edge[],
  savedEdges: Array<Record<string, unknown>>,
): Array<Record<string, unknown>> {
  const atomById = new Map(flowAtoms.map((atom) => [String(atom.id), atom]));
  const savedById = new Map(savedEdges.map((edge) => [String(edge.id), edge]));
  return edges.map((edge, index) => {
    const source = String(edge.source);
    const target = String(edge.target);
    const sourcePort = findPort(atomById.get(source), edge.sourceHandle, 'out');
    const targetPort = findPort(atomById.get(target), edge.targetHandle, 'in');
    return {
      ...savedById.get(String(edge.id)),
      id: String(edge.id || `edge-${index + 1}`),
      source,
      target,
      source_handle: String(edge.sourceHandle || sourcePort?.name || ''),
      target_handle: String(edge.targetHandle || targetPort?.name || ''),
    };
  });
}

export const shouldSyncEdgeChanges = (changes: EdgeChange[]) =>
  changes.some((change) => change.type === 'remove');
