import assert from 'node:assert/strict';
import test from 'node:test';
import { canvasPositions } from '../src/features/flow/canvasModel.ts';
import { deleteAtomCommand } from '../src/features/flow/commands.ts';
import { syncCanvasFlow } from '../src/features/flow/canvasModel.ts';
import { toCanvasEdges } from '../src/features/flow/edgeModel.ts';
import { normalizeValidation, withDiscoveredDatasetDefault } from '../src/features/flow/normalization.ts';
import { selectAtomDetail } from '../src/features/flow/selectionModel.ts';
import { parameterOptionsForNode, parameterSpecForNode } from '../src/features/flow/nodeModel.ts';
import { parseContrastWeight, contrastWeights, namedContrast } from '../src/features/flow/studyDesignModel.ts';
import { makeCanonicalFlow } from './fixtures.ts';

test('validation fills optional lists and preserves failures on every response path', () => {
  assert.deepEqual(normalizeValidation({ is_valid: true }), {
    is_valid: true, errors: [], warnings: [], risks: [],
  });
  assert.equal(normalizeValidation({ is_valid: false }).is_valid, false);
  assert.equal(normalizeValidation({ is_valid: true, errors: ['Failed'] }).is_valid, false);
  const fatal = { severity: 'fatal', message: 'Blocked' };
  const blocked = normalizeValidation({ is_valid: true, risks: [fatal] });
  assert.equal(blocked.is_valid, false);
  assert.deepEqual(blocked.risks, [fatal]);
  for (const value of [{}, null, { is_valid: true, risks: [null] }, { is_valid: true, errors: 'Failed' }]) {
    const result = normalizeValidation(value as Parameters<typeof normalizeValidation>[0]);
    assert.equal(result.is_valid, false);
    assert.equal(result.errors.length, 1);
  }
});

test('a saved local node keeps its defaults, options and limits after a preset changes or disappears', () => {
  const snapshot = {
    name: 'Saved preset', default_config: { method: 'fir', l_freq: 0.01 },
    parameter_options: { method: ['fir', 'iir'] }, parameter_specs: { l_freq: { minimum: 0.01 } },
  };
  const node = { id: 'p1', template_id: 'local', origin: 'imported', operation: 'bandpass',
    template_snapshot: snapshot, config: { l_freq: 0.03 } };
  const current = {
    id: 'local', display_name: 'Updated preset', operation: 'bandpass', category: 'preprocessing',
    atom_type: 'filter', input_ports: [], output_ports: [], evidence_refs: [],
    default_config: { method: 'iir', extra: 10 }, parameter_options: { method: ['iir'], extra: [10, 20] },
    parameter_specs: { l_freq: { maximum: 2 } },
  };
  for (const templates of [[current], [{ ...current, id: 'bandpass_filter' }], []]) {
    const detail = selectAtomDetail({ flow_atoms: [node] }, 'p1', templates)!;
    assert.equal(detail.display_name, snapshot.name);
    assert.deepEqual(detail.config, { method: 'fir', l_freq: 0.03 });
    assert.deepEqual(parameterSpecForNode('l_freq', detail, templates), { minimum: 0.01 });
    assert.deepEqual(parameterOptionsForNode('method', 'fir', detail, templates), ['fir', 'iir']);
    assert.equal(parameterOptionsForNode('extra', 10, detail, templates), undefined);
  }
  const legacy = { ...node, template_snapshot: {} };
  assert.equal(selectAtomDetail({ flow_atoms: [legacy] }, 'p1', [current])?.config.extra, 10);
});

test('dataset discovery fills editable flows without changing reviewed AI parameters', () => {
  const flow = { flow_atoms: [{ id: 'n1', operation: 'dataset_discovery', config: { dataset_id: '' } }] };
  const reviewed = { ...flow, metadata: { ai_generation: { confirmed_flow_sha256: 'approved' } } };
  assert.equal(withDiscoveredDatasetDefault(reviewed, 'tapping'), reviewed);
  assert.deepEqual(withDiscoveredDatasetDefault(flow, 'tapping').flow_atoms, [
    { ...flow.flow_atoms[0], config: { dataset_id: 'tapping' }, readiness_status: undefined },
  ]);
  assert.equal(reviewed.flow_atoms[0].config.dataset_id, '');
});

test('contrast weights accept only complete finite numbers in ASCII notation', () => {
  for (const text of ['0.5', '.5', '5e-1']) {
    assert.equal(parseContrastWeight(text), 0.5, text);
  }
  assert.equal(parseContrastWeight('-0.25'), -0.25);
  assert.equal(parseContrastWeight('0.'), 0);
  for (const text of [
    '0。5', '0．5', '0，5', '０.５', '０．５', '－0.5', '−0.5', '0,5',
    '', '-', '.', '-.', '1e', '1e999', '0.5.1', '0,5.1', '0.5abc', 'NaN', 'Infinity', '0x10',
  ]) {
    assert.equal(parseContrastWeight(text), null, text);
  }
});

test('selection model resolves canonical flow atoms', () => {
  const flow = makeCanonicalFlow();
  const detail = selectAtomDetail(flow, 'b', []);
  assert.equal(detail?.atom_type, 'optical_density');
  assert.equal(selectAtomDetail(flow, 'missing', []), null);
});

test('delete command removes the atom and connected edges atomically', () => {
  const flow = makeCanonicalFlow();
  const result = deleteAtomCommand(
    flow,
    'a',
    [{ id: 'a', position: { x: 0, y: 0 }, data: {} }, { id: 'b', position: { x: 1, y: 0 }, data: {} }],
    [{ id: 'a-b', source: 'a', target: 'b' }],
  );
  assert.deepEqual(result.nodes.map((node) => node.id), ['b']);
  assert.deepEqual(result.edges, []);
  assert.deepEqual((result.flow.flow_atoms as Array<{ id: string }>).map((atom) => atom.id), ['b']);
});

test('canvas placement separates crowded and missing positions without rewriting the loaded flow', () => {
  const atoms = [
    { position: { x: 0, y: 0 } }, { position: { x: 100, y: 0 } },
    { position: { x: 200, y: 0 } }, { position: { x: 0, y: 0 } }, {},
    { position: { x: -240, y: -50 } },
  ];
  const original = structuredClone(atoms);
  const positions = canvasPositions(atoms);
  assert.deepEqual(atoms, original);
  assert.deepEqual(positions[2], atoms[2].position);
  assert.deepEqual(positions[5], atoms[5].position);
  for (const [index, point] of positions.entries()) {
    for (const other of positions.slice(0, index)) {
      assert.ok(Math.abs(point.x - other.x) >= 190 || Math.abs(point.y - other.y) >= 150);
    }
  }
  assert.deepEqual(canvasPositions(positions.map((position) => ({ position }))), positions);
});

test('editing the canvas keeps existing link bindings, metadata and handles', () => {
  const flow = makeCanonicalFlow();
  const initial = { ...flow, edges: [{ ...flow.edges[0], adapter_id: 'verified', metadata: { note: 'retained' } }] };
  const nodes = [{ id: 'a', position: { x: 10, y: 20 }, data: {} }, { id: 'b', position: { x: 1, y: 0 }, data: {} }];
  const saved = syncCanvasFlow(initial, nodes, toCanvasEdges(initial));
  assert.deepEqual(saved.edges, initial.edges);
  assert.deepEqual(syncCanvasFlow(initial, nodes.slice(0, 1), toCanvasEdges(initial)).edges, []);
});

test('weights distinguish an underflow from real zero', () => {
  assert.equal(parseContrastWeight('-1e-999'), null);
  assert.equal(parseContrastWeight('0.00e-999'), 0);
  assert.equal(parseContrastWeight('5e-324'), Number.MIN_VALUE);
});

test('editing the condition list preserves the named single-condition contrast', () => {
  const weights = contrastWeights('right', ['left', 'right']);
  assert.deepEqual(namedContrast('right', ['left', 'distractor', 'right'], weights).weights, [0, 0, 1]);
  assert.deepEqual(namedContrast('right', ['left'], weights).weights, [0]);
});
