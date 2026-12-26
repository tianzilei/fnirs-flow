import assert from 'node:assert/strict';
import test from 'node:test';
import { formatResultValue } from '../src/features/results/resultFormat.ts';

test('QC and summary measurements are rounded to hundredths, including zero and whole values', () => {
  assert.equal(formatResultValue('sci_mean', 0.8614730305537092), '0.86');
  assert.equal(formatResultValue('sci_values', 0), '0.00');
  assert.equal(formatResultValue('sci_pass_rate', 1), '1.00');
  assert.equal(formatResultValue('bad_channel_percentage', 12.345), '12.35');
  assert.equal(formatResultValue('snr_min', 2.5), '2.50');
  assert.equal(formatResultValue('Left_vs_Right_t_statistic', -3.1278), '-3.13');
  assert.equal(formatResultValue('sci_threshold', 0.8), '0.80');
  assert.equal(formatResultValue('sci_threshold', 0.805), '0.805');
  assert.equal(formatResultValue('sd_distance_min', 0.0075), '0.0075');
});

test('small measurements retain their sign and magnitude across channel, ROI and group results', () => {
  assert.equal(formatResultValue('Left_vs_Control_beta', 5.902186395905851e-9), '5.90e-9');
  assert.equal(formatResultValue('Left_vs_Right_beta_mean', -3.706572570984217e-9), '-3.71e-9');
  assert.equal(formatResultValue('std_beta', 0.00123456), '1.23e-3');
  assert.equal(formatResultValue('mean_beta', -0.01), '-0.01');
  assert.equal(formatResultValue('ci_upper', 0.000004), '4.00e-6');
});

test('p and q values, identifiers, counts, metadata and missing data remain intact', () => {
  for (const key of ['p_value', 'Tapping_p_value', 'adjusted_p', 'q_value', 'alpha', 'unknown']) {
    assert.equal(formatResultValue(key, 0.049999), '0.049999');
  }
  for (const key of ['channel_idx', 'n_invalid_sci', 'n_channels', 'n_subjects', 'Left_df']) {
    assert.equal(formatResultValue(key, 5), '5');
  }
  assert.equal(formatResultValue('channel', '0007'), '0007');
  assert.equal(formatResultValue('contrast', '15.0'), '15.0');
  assert.equal(formatResultValue('sci_values', null), '');
  assert.equal(formatResultValue('sci_mean', false), 'false');
  assert.equal(formatResultValue('metadata', { exact: 0.876543 }), '{"exact":0.876543}');
});

test('processed Hb numeric text uses the same formatting without coercing missing values', () => {
  assert.equal(formatResultValue('rho_ar1', '-0.883'), '-0.88');
  assert.equal(formatResultValue('beta', '1.618e-7'), '1.62e-7');
  assert.equal(formatResultValue('statistic', '1.5'), '1.50');
  assert.equal(formatResultValue('p_value', '0.049900'), '0.049900');
  for (const value of ['', ' ', 'NaN', 'NA', '—', '12%']) {
    assert.equal(formatResultValue('residual_rms', value), value);
  }
});

test('numeric results outside the display range retain their original text', () => {
  assert.equal(formatResultValue('beta', '1e-999'), '1e-999');
  assert.equal(formatResultValue('beta', '9007199254740993'), '9007199254740993');
});
