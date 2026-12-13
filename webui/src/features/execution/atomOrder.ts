// The recorded array follows DAG dispatch, including failed steps. Node IDs
// belong to the saved graph and their numeric suffixes are not step numbers.
export function atomExecutionRows<T extends { status: string }>(atoms: readonly T[]) {
  const executed: { atom: T; step: number | null }[] = [];
  const skipped: { atom: T; step: number | null }[] = [];
  for (const atom of atoms) {
    if (atom.status === 'skipped') skipped.push({ atom, step: null });
    else executed.push({ atom, step: executed.length + 1 });
  }
  return executed.concat(skipped);
}

export function atomOutputSummary(handles?: Record<string, unknown>) {
  return Object.entries(handles ?? {})
    .filter(([, value]) => value !== null && value !== undefined && value !== '')
    .map(([name, value]) => typeof value === 'object' ? name : String(value))
    .join(', ');
}
