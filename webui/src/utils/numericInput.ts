// Validate the original decimal token before binary conversion loses its meaning.
export function parseDecimal(text: string): number | null {
  const match = /^[+-]?(\d+\.?\d*|\.\d+)(?:e([+-]?\d+))?$/i.exec(text);
  if (!match) return null;
  const value = Number(text);
  if (!Number.isFinite(value)) return null;
  const mantissa = match[1];
  if (value === 0) return /[1-9]/.test(mantissa) ? null : 0;
  if (Number.isInteger(value)) {
    const fractional = (mantissa.split('.')[1] ?? '').length - Number(match[2] ?? '0');
    if (fractional > 0 && /[1-9]/.test(mantissa.replace('.', '').slice(-fractional))) return null;
    if (!Number.isSafeInteger(value) && !match[2]) return null;
  }
  return value;
}

// JSON.parse otherwise discards duplicate keys and rounds numeric tokens
// before a caller can inspect them. Match complete quoted strings first.
export function parseParameterJson(text: string): unknown {
  const parsed: unknown = JSON.parse(text);
  const keys: Set<string>[] = [];
  const tokens = /"(?:[^"\\]|\\.)*"\s*:?|[{}]|-?\d+(?:\.\d+)?(?:e[+-]?\d+)?/gi;
  for (const [token] of text.matchAll(tokens)) {
    if (token === '{') keys.push(new Set());
    else if (token === '}') keys.pop();
    else if (token.startsWith('"')) {
      if (!token.endsWith(':')) continue;
      const key = JSON.parse(token.slice(0, -1)) as string;
      const seen = keys[keys.length - 1];
      if (seen.has(key)) throw new Error('Duplicate JSON key: ' + key);
      seen.add(key);
    } else if (parseDecimal(token) === null) {
      throw new Error('Unrepresentable parameter value: ' + token);
    }
  }
  return parsed;
}
