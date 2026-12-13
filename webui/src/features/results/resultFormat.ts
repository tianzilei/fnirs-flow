const hundredths = new Intl.NumberFormat('en', {
  minimumFractionDigits: 2, maximumFractionDigits: 2, useGrouping: false,
});

// Match measurements, including contrast-prefixed columns. Leave identifiers,
// counts, p/q values and unrecognized fields at their recorded precision.
const qcMetric = /^(?:sci|sci_values|cv|snr|rho_ar1|residual_lag1_before|residual_lag1_after|residual_rms|effective_sample_size)$/i;
const metricSuffix = /(?:^|_)(?:mean|std|min|max|rate|fraction|percentage|beta|estimate|standard_error|variance|stat|statistic|ci_lower|ci_upper)$/i;
const decimal = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i;

export function isResultMetric(field: string): boolean {
  return qcMetric.test(field) || metricSuffix.test(field);
}

export function formatResultValue(field: string, value: unknown): string {
  if (value == null) return '';
  if (typeof value === 'object') return JSON.stringify(value);
  const raw = String(value);
  const limit = field.endsWith('_threshold') || field === 'min_sci_pass_rate' || /^sd_distance_(min|max)$/.test(field);
  if (!limit && !isResultMetric(field)) return raw;
  // Processed Hb CSV cells arrive as strings. Never coerce blank or non-numeric text to zero.
  if (typeof value !== 'number' && !(typeof value === 'string' && decimal.test(value))) return raw;
  const number = Number(value);
  if (!Number.isFinite(number)) return raw;
  const rounded = hundredths.format(number || 0);
  if (limit && Number(rounded) !== number) return raw;
  if (number !== 0 && Math.abs(number) < 0.01) return number.toExponential(2);
  return rounded;
}
