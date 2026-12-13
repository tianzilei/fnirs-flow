import { formatResultValue } from './resultFormat';

export function ResultValue({ field, value }: { field: string; value: unknown }) {
  const text = formatResultValue(field, value);
  const raw = typeof value === 'number' || typeof value === 'string' ? String(value) : undefined;
  return <code title={text !== raw ? raw : undefined}>{text}</code>;
}
