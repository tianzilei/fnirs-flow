import type { Edge, Node, NodeChange } from 'reactflow';
import { asRecords } from '../../flow/atomFactory.ts';
import { serializeCanvasEdges } from './edgeModel.ts';

// Legacy flows can share an origin or use a pitch smaller than the 190px cards.
// Resolve collisions for display without mutating the loaded Flow.
export function canvasPositions(atoms: Record<string, unknown>[]) {
  const placed: Node['position'][] = [];
  for (const atom of atoms) {
    const { x = 0, y = 0 } = (atom.position ?? {}) as Partial<Node['position']>;
    const position = { x, y };
    const column = placed.filter((other) => Math.abs(other.x - x) < 190)
      .sort((a, b) => a.y - b.y);
    for (const other of column) {
      if (Math.abs(position.y - other.y) < 150) position.y = other.y + 180;
    }
    placed.push(position);
  }
  return placed;
}

export function syncCanvasFlow(
  flow: Record<string, unknown>,
  nodes: Node[],
  edges: Edge[],
): Record<string, unknown> {
  const existingAtoms = asRecords(flow.flow_atoms);
  const atomById = new Map(existingAtoms.map((atom) => [String(atom.id), atom]));
  const nextAtoms = nodes.map((node) => ({
    ...(atomById.get(String(node.id)) || { id: String(node.id), type: String(node.id) }),
    id: String(node.id),
    position: node.position,
  }));
  const nextAtomIds = new Set(nextAtoms.map((atom) => atom.id));
  const nextEdges = serializeCanvasEdges(
    existingAtoms,
    edges.filter((edge) => nextAtomIds.has(edge.source) && nextAtomIds.has(edge.target)),
    asRecords(flow.edges)
  );
  return { ...flow, flow_atoms: nextAtoms, edges: nextEdges };
}

export const shouldSyncNodeChanges = (changes: NodeChange[]) =>
  changes.some((change) => change.type === 'remove' || (change.type === 'position' && Boolean(change.position)));
