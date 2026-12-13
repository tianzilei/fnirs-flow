import type { AtomTemplate } from '../../api/client';

const keywords = (item: AtomTemplate) =>
  [item.id, item.display_name, item.atom_type, item.operation, item.description, item.category,
    ...(item.legacy_template_ids ?? [])].join(' ').toLowerCase();

export function templateMatches(item: AtomTemplate, query: string) {
  return !query || keywords(item).includes(query) || item.variants?.some(variant => keywords(variant).includes(query));
}

// If only a local preset matches the search, dragging the result should add that preset.
export function matchingPreset(item: AtomTemplate, query: string) {
  const search = query.trim().toLowerCase();
  if (!search || !item.variants) return undefined;
  const exact = item.variants.find(variant => variant.id === query.trim());
  if (exact || keywords(item).includes(search)) return exact;
  const matches = item.variants.filter(variant => keywords(variant).includes(search));
  return matches.length === 1 && matches[0].origin === 'imported' ? matches[0] : undefined;
}
