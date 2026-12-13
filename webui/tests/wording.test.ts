import assert from 'node:assert/strict';
import test from 'node:test';
import type { AtomTemplate } from '../src/api/client.ts';
import type { StoreState } from '../src/store/types.ts';
import { parameterCopy, optionLabel } from '../src/features/flow/parameterCopy.ts';
import { templateDescription, templateLabels } from '../src/features/flow/templateCopy.ts';
import { selectProjectStatus } from '../src/features/project/projectStatus.ts';
import { countLabel } from '../src/utils/wording.ts';

test('copy handles zero, one and irregular plurals', () => {
  assert.equal(countLabel(0, 'warning'), '0 warnings');
  assert.equal(countLabel(1, 'fatal risk'), '1 fatal risk');
  assert.equal(countLabel(2, 'entry', 'entries'), '2 entries');
  assert.equal(countLabel(1, 'needs links', 'need links'), '1 needs links');
  assert.equal(countLabel(2, 'needs links', 'need links'), '2 need links');
});

test('display hints respect explicit metadata and preserve unfamiliar keys', () => {
  assert.deepEqual(parameterCopy('l_freq', 'Lower bound', 'Hz'), { label: 'Lower cutoff (Hz)', hint: 'Lower bound' });
  assert.equal(parameterCopy('short_channel_threshold').label, 'Short-channel threshold (m)');
  assert.equal(parameterCopy('custom_field', 'Local description').label, 'custom_field');
  assert.equal(optionLabel(''), 'Not specified');
  assert.equal(optionLabel('iir'), 'IIR');
  assert.equal(optionLabel('decision_tree'), 'Decision tree');
  assert.equal(optionLabel('ROI/Left'), 'ROI/Left');
});

test('template labels distinguish sources without renaming saved templates', () => {
  const templates = [
    { id: 'filter', origin: 'builtin', display_name: 'Filter' },
    { id: 'atom_bandpass_filter', origin: 'evidence_derived', display_name: 'Filter', description: 'Filter' },
    { id: 'custom', webui_managed: true, display_name: 'Trial', description: 'My method' },
  ] as AtomTemplate[];
  const original = structuredClone(templates);
  const labels = templateLabels(templates);
  assert.match(labels.get('filter')!, /built-in · filter/);
  assert.match(labels.get('atom_bandpass_filter')!, /literature-derived · atom_bandpass_filter/);
  assert.notEqual(templateDescription(templates[1]), 'Filter');
  assert.equal(templateDescription(templates[2]), 'My method');
  assert.deepEqual(templates, original);
});

test('saved and compiled indicators refer to this draft even with an older readiness response', () => {
  const state = {
    flow: { flow_id: 'a', metadata: { checklist: { recommendation_source: 'flow_atoms', scenario_id: 'one' } } },
    savedFlow: { flow_id: 'a' },
    readiness: { flow_saved: true, validated: true, compiled: true, data_discovered: true },
  } as unknown as StoreState;
  assert.equal(selectProjectStatus(state).flowSaved, true);
  assert.equal(selectProjectStatus(state).runBlocker, '');
  const draft = selectProjectStatus({ ...state, flow: { flow_id: 'b' } });
  assert.equal(draft.dirty, true);
  assert.equal(draft.flowSaved, false);
  assert.equal(draft.validated, false);
  assert.equal(draft.compiled, false);
  assert.match(draft.runBlocker, /Save and compile/);
  assert.match(selectProjectStatus({ ...state, validation: {
    is_valid: false, errors: ['Incomplete'], warnings: [], risks: [],
  } } as StoreState).runBlocker, /validation errors/);
  assert.match(selectProjectStatus({ ...state, importStatus: {
    quarantined_atoms: ['training'],
  } } as StoreState).runBlocker, /quarantined atoms/);
});
