import assert from 'node:assert/strict';
import test from 'node:test';
import {
  atomToDetailWithDefaults, parameterOptionsForNode, parameterSpecForNode, visibleParameterEntries,
} from '../src/features/flow/nodeModel.ts';

test('unconfigured research atoms retain choices and numeric bounds', () => {
  const atom = {
    id: 'research', operation: 'mtrenirs_embedding', atom_type: 'mtrenirs_embedding',
    config: { sfreq: null, chromophore: null },
    parameter_specs: { sfreq: { type: 'number', exclusiveMinimum: 0 } },
    parameter_options: { chromophore: ['hbo', 'hbr'] },
  };
  const node = atomToDetailWithDefaults(atom, []);
  assert.equal(Object.fromEntries(visibleParameterEntries(node)).sfreq, null);
  assert.equal(parameterSpecForNode('sfreq', node, []).exclusiveMinimum, 0);
  assert.deepEqual(parameterOptionsForNode('chromophore', null, node, []), ['hbo', 'hbr']);
});
