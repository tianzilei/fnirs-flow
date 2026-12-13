import { templateDescription, templateLabels } from '../features/flow/templateCopy';
import { countLabel } from '../utils/wording';
import { useMemo, useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import { AtomImport } from '../features/atoms/AtomImport';
import { AtomTemplateDialog, type TemplateAction } from '../features/atoms/AtomTemplateDialog';
import { PythonEditor, AtomFileActions, type PythonDraft } from '../features/atoms/PythonEditor';
import { matchingPreset, templateMatches } from '../features/atoms/templateSearch';
import {
  Layers,
  Search,
  Sparkles,
  ArrowRight,
  CircleDot,
  Database,
  FlaskConical,
  Gauge,
  Activity,
  FileOutput,
  ShieldCheck,
  Braces,
} from 'lucide-react';
import { formatApiError, listAtomTemplates, type AtomImportItem, type AtomTemplate } from '../api/client';
import { SelectMenu } from '../components/SelectMenu';

const categoryColors: Record<string, string> = {
  data: '#0f766e',
  design: '#2563eb',
  preprocessing: '#b45309',
  analysis: '#7c3aed',
  output: '#0284c7',
  validation: '#dc2626',
  export: '#57534e',
};

const categoryIcons: Record<string, typeof Database> = {
  data: Database,
  design: FlaskConical,
  preprocessing: Gauge,
  analysis: Activity,
  output: FileOutput,
  validation: ShieldCheck,
  export: Braces,
};

const categoryOrder = ['data', 'design', 'preprocessing', 'analysis', 'output', 'validation', 'export'];

const executionLabels: Record<string, string> = {
  native_adapter: 'Native adapter',
  generic_scientific: 'Generic scientific handler',
  deep_learning: 'Deep learning handler',
  dedicated_handler: 'Dedicated handler',
  delegated: 'Project or workflow operation',
  literature_candidate: 'Method candidate',
  available: 'Dependencies available',
  needs_dependencies: 'Dependencies missing or incompatible',
  not_checked: 'Environment not checked',
  unverified: 'Numerical equivalence unverified',
};

const evidenceConditionLabels: Record<string, string> = {
  applicable_when: 'Applies when',
  not_applicable_when: 'Does not apply when',
  required_metadata_keys: 'Required metadata',
  required_user_confirmations: 'Review required',
  evidence_use: 'Evidence use',
  method_readiness: 'Method readiness',
};

export function AtomLibrary() {
  const navigate = useNavigate();
  const [templates, setTemplates] = useState<AtomTemplate[]>([]);
  const [loading, setLoading] = useState(true);
  const [query, setQuery] = useState('');
  const [activeCategory, setActiveCategory] = useState('all');
  const [selectedMethod, setSelectedMethod] = useState<AtomTemplate | null>(null);
  const [variantId, setVariantId] = useState('');
  const selectedAtom = selectedMethod?.variants?.find((variant) => variant.id === variantId) ?? selectedMethod;

  const [draft, setDraft] = useState<PythonDraft | null>(null);
  const [action, setAction] = useState<TemplateAction | null>(null);
  const [notice, setNotice] = useState<{ message: string; selectedId?: string; items?: AtomImportItem[] } | null>(null);
  const [loadError, setLoadError] = useState('');

  function onImported(items: AtomImportItem[]) {
    const message = items[0].python_source_sha256 ? 'Atom registered' :
      items.length === 1 ? 'Atom imported' : items.length + ' Atoms imported';
    setNotice({ message, selectedId: items[0].template_id, items });
  }

  function onSaved(message: string, selectedId?: string) {
    setAction(null);
    setSelectedMethod(null);
    setVariantId('');
    if (!selectedId) setQuery('');
    setNotice({ message, selectedId });
  }

  function showImported(items: AtomTemplate[], id: string) {
    const method = items.find(item => item.id === id || item.variants?.some(v => v.id === id));
    if (!method) return;
    setActiveCategory('all');
    setQuery(id);
    setSelectedMethod(method);
    setVariantId(id);
  }

  useEffect(() => {
    let active = true;
    setLoading(true);
    setLoadError('');
    listAtomTemplates()
      .then(items => {
        if (!active) return;
        setTemplates(items);
        if (notice?.selectedId) showImported(items, notice.selectedId);
      })
      .catch(err => { if (active) setLoadError(formatApiError(err)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [notice]);

  const categories = useMemo(() => {
    const seen = new Set(templates.map((t) => t.category));
    return categoryOrder.filter((c) => seen.has(c)).concat(
      [...seen].filter((c) => !categoryOrder.includes(c))
    );
  }, [templates]);

  const labels = useMemo(() => templateLabels(templates), [templates]);
  const filteredTemplates = useMemo(() => {
    const normalizedQuery = query.trim().toLowerCase();
    return templates.filter((t) => {
      const inCategory = activeCategory === 'all' || t.category === activeCategory;
      const text = [labels.get(t.id), t.display_name, t.atom_type, t.operation, templateDescription(t), t.category].join(' ').toLowerCase();
      return inCategory && (templateMatches(t, normalizedQuery) || text.includes(normalizedQuery));
    });
  }, [activeCategory, query, templates, labels]);

  return (
    <div className="page atom-library-page work-page">
      <section className="page-header">
        <div>
          <div className="atom-library-title">
            <h2>Atom Library</h2>
            <span className="template-count">{templates.length} methods</span>
          </div>
          <p>Browse methods, create a JSON preset or build and test a Python Atom.</p>
        </div>
        <AtomImport onImported={onImported} onPython={setDraft} onCreate={() => setAction({ mode: 'create' })} />
      </section>

      {action && <AtomTemplateDialog {...action} templates={templates} categories={categoryOrder}
        onClose={() => setAction(null)} onSaved={onSaved} />}
      {draft && <PythonEditor draft={draft} onClose={() => setDraft(null)}
        onRegistered={items => { onImported(items); setDraft(null); }} />}

      {loadError && <p className="error-message" role="alert">Could not reload the library. {loadError}</p>}
      {notice && (
        <div className="atom-import-success" role="status">
          <strong>{notice.message}</strong>
          {notice.items?.map(item => (
            <button key={item.template_id} type="button" disabled={loading}
              onClick={() => showImported(templates, item.template_id)}>{item.name}</button>
          ))}
          <button type="button" onClick={() => { setNotice(null); setQuery(''); }}>Dismiss</button>
        </div>
      )}

      <div className="atom-library-layout">
        <div className="atom-library-list">
          <label className="search-field">
            <Search size={15} aria-hidden="true" />
            <span>Search atoms</span>
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Name, type or operation"
              type="search"
            />
          </label>

          <div className="category-tabs" aria-label="Atom categories">
            <button className={activeCategory === 'all' ? 'active' : ''} onClick={() => setActiveCategory('all')}>
              All
            </button>
            {categories.map((category) => (
              <button
                key={category}
                className={activeCategory === category ? 'active' : ''}
                onClick={() => setActiveCategory(category)}
              >
                {category}
              </button>
            ))}
          </div>

          {loading ? (
            <div className="sidebar-loading">
              <Sparkles size={16} />
              <span>Loading templates…</span>
            </div>
          ) : (
            <div className="atom-library-items">
              {filteredTemplates.map((atom) => {
                const Icon = categoryIcons[atom.category] || CircleDot;
                return (
                  <button
                    type="button"
                    key={atom.id}
                    className={`atom-library-item ${selectedMethod?.id === atom.id ? 'selected' : ''}`}
                    aria-pressed={selectedMethod?.id === atom.id}
                    onClick={() => {
                      const match = matchingPreset(atom, query);
                      if (match || selectedMethod?.id !== atom.id) setVariantId(match?.id ?? '');
                      setSelectedMethod(atom);
                    }}
                    draggable
                    onDragStart={(event) => {
                      const template = selectedMethod?.id === atom.id ? selectedAtom : matchingPreset(atom, query) ?? atom;
                      event.dataTransfer.setData('application/atom-template', JSON.stringify(template));
                      event.dataTransfer.effectAllowed = 'copy';
                    }}
                  >
                    <span className="atom-icon" style={{ color: categoryColors[atom.category] || '#525252' }}>
                      <Icon size={16} />
                    </span>
                    <span className="atom-info">
                      <span className="atom-name">{labels.get(atom.id)}</span>
                      <span className="atom-operation">{atom.operation || atom.atom_type}</span>
                    </span>
                    <span className="atom-category-badge" style={{ borderColor: categoryColors[atom.category] || '#94a3b8' }}>
                      {atom.category}
                    </span>
                    {atom.evidence_refs.length > 0 && (
                      <span className="atom-evidence" title={countLabel(atom.evidence_refs.length, 'reference')}>
                        {countLabel(atom.evidence_refs.length, 'reference')}
                      </span>
                    )}
                  </button>
                );
              })}

              {filteredTemplates.length === 0 && (
                <div className="empty-state compact">
                  <p>No matching atoms.</p>
                </div>
              )}
            </div>
          )}
        </div>

        <aside className="atom-detail-panel">
          {selectedAtom ? (
            <>
              <div className="atom-detail-header">
                <span className="atom-detail-category" style={{ color: categoryColors[selectedAtom.category] || '#525252' }}>
                  {selectedAtom.category}
                </span>
                <h3>{labels.get(selectedAtom.id) ?? selectedAtom.display_name}</h3>
                <p className="atom-detail-type">{selectedAtom.atom_type}</p>
              </div>
              {selectedMethod && !!selectedMethod.variants?.length && (
                <SelectMenu
                  aria-label={`${selectedMethod.display_name} variant`}
                  value={selectedAtom.id}
                  options={[selectedMethod, ...selectedMethod.variants].map((template) => ({
                    value: template.id,
                    label: template.display_name,
                  }))}
                  onChange={setVariantId}
                />
              )}

              <AtomFileActions key={selectedAtom.id} atom={selectedAtom} onEdit={setDraft} />
              {selectedAtom.webui_managed && (
                <div className="button-group">
                  <button type="button" className="ghost-button" aria-haspopup="dialog"
                    onClick={() => setAction({ mode: 'edit', target: selectedAtom })}>Edit JSON</button>
                  <button type="button" className="ghost-button danger" aria-haspopup="dialog"
                    onClick={() => setAction({ mode: 'delete', target: selectedAtom })}>Delete template</button>
                </div>
              )}

              {selectedAtom.origin === 'imported' && (
                <div className="atom-detail-section local-atom-info">
                  <h4>{selectedAtom.python_source_sha256 ? 'Local Python Atom' : 'Local Atom'}</h4>
                  <code>{selectedAtom.id}</code>
                  {selectedAtom.python_source_sha256 && <p>Version <code>{selectedAtom.python_source_sha256.slice(0, 12)}</code></p>}
                  <p>Drag this template onto the canvas. After compilation, review and trust it in Runs.</p>
                  <button type="button" className="primary-button"
                    onClick={() => navigate('../flow?template=' + encodeURIComponent(selectedAtom.id))}>
                    <ArrowRight size={14} aria-hidden="true" /> Find in Flow
                  </button>
                </div>
              )}

              <div className="atom-detail-section">
                <h4>Operation</h4>
                <p>{selectedAtom.operation || '-'}</p>
                {selectedAtom.operation_contract && (
                  <ul>
                    {[
                      selectedAtom.operation_contract.execution_route,
                      selectedAtom.operation_contract.environment_status,
                      selectedAtom.operation_contract.numerical_equivalence,
                    ].filter((value): value is string => Boolean(value && executionLabels[value])).map((value) => (
                      <li key={value}>{executionLabels[value]}</li>
                    ))}
                  </ul>
                )}
                {selectedAtom.operation_contract?.blocked_reason && (
                  <p>{selectedAtom.operation_contract.blocked_reason}</p>
                )}
              </div>

              {Object.keys(selectedAtom.evidence_conditions || {}).length > 0 && (
                <div className="atom-detail-section">
                  <h4>Evidence conditions</h4>
                  <dl>
                    {Object.entries(selectedAtom.evidence_conditions || {}).map(([key, value]) => (
                      <div key={key}>
                        <dt>{evidenceConditionLabels[key] || key}</dt>
                        <dd>{typeof value === 'string' ? value : JSON.stringify(value)}</dd>
                      </div>
                    ))}
                  </dl>
                </div>
              )}

              {templateDescription(selectedAtom) && (
                <div className="atom-detail-section">
                  <h4>Description</h4>
                  <p>{templateDescription(selectedAtom)}</p>
                </div>
              )}

              {selectedAtom.input_ports.length > 0 && (
                <div className="atom-detail-section">
                  <h4>Ports: in</h4>
                  {selectedAtom.input_ports.map((port) => (
                    <div key={port.name} className="port-row port-row-in">
                      <span className="port-dot in" />
                      <span className="port-direction-badge in">in</span>
                      <span>{port.name}</span>
                      <code>{port.schema}</code>
                      {port.required && <span className="port-required">required</span>}
                    </div>
                  ))}
                </div>
              )}

              {selectedAtom.output_ports.length > 0 && (
                <div className="atom-detail-section">
                  <h4>Ports: out</h4>
                  {selectedAtom.output_ports.map((port) => (
                    <div key={port.name} className="port-row port-row-out">
                      <span className="port-dot out" />
                      <span className="port-direction-badge out">out</span>
                      <span>{port.name}</span>
                      <code>{port.schema}</code>
                    </div>
                  ))}
                </div>
              )}

              {selectedAtom.evidence_refs.length > 0 && (
                <div className="atom-detail-section">
                  <h4>Evidence References ({selectedAtom.evidence_refs.length})</h4>
                  <ul className="evidence-list">
                    {selectedAtom.evidence_refs.map((ref, i) => (
                      <li key={i}>{ref}</li>
                    ))}
                  </ul>
                </div>
              )}

              <div className="atom-detail-actions">
                <button className="primary-button" onClick={() => navigate(-1)}>
                  <ArrowRight size={14} />
                  Back to Flow
                </button>
              </div>
            </>
          ) : (
            <div className="atom-detail-empty">
              <Layers size={32} />
              <p>Select a template to view details</p>
            </div>
          )}
        </aside>
      </div>
    </div>
  );
}
