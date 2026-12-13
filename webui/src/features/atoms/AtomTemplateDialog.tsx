import { templateTitle } from '../flow/templateCopy';
import { useEffect, useRef, useState, type FormEvent } from 'react';
import {
  deleteLocalAtomTemplate, formatApiError, getLocalAtomTemplate, importAtomFile, updateLocalAtomTemplate,
  type AtomTemplate,
} from '../../api/client';

export type TemplateAction =
  | { mode: 'create'; target?: undefined }
  | { mode: 'edit' | 'delete'; target: AtomTemplate };

type Props = {
  templates: AtomTemplate[];
  categories: string[];
  onClose: () => void;
  onSaved: (message: string, selectedId?: string) => void;
} & TemplateAction;

const actionLabels: Record<TemplateAction['mode'], { title: string; submit: string }> = {
  create: { title: 'New JSON Atom', submit: 'Create template' },
  edit: { title: 'Edit JSON template', submit: 'Save changes' },
  delete: { title: 'Delete template', submit: 'Delete template' },
};

function parseJSON(text: string, label: string): unknown {
  try {
    return JSON.parse(text.trim());
  } catch {
    throw new Error(`${label} must be valid JSON.`);
  }
}

export function AtomTemplateDialog({ mode, target, templates, categories, onClose, onSaved }: Props) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const [name, setName] = useState('');
  const [templateId, setTemplateId] = useState('');
  const [category, setCategory] = useState('analysis');
  const [baseId, setBaseId] = useState('');
  const [operation, setOperation] = useState('');
  const [description, setDescription] = useState('');
  const [defaults, setDefaults] = useState('{}');
  const [ports, setPorts] = useState('[]');
  const [source, setSource] = useState('');
  const [version, setVersion] = useState('');
  const [savedName, setSavedName] = useState(target?.display_name ?? '');
  const [loading, setLoading] = useState(Boolean(target));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const editing = mode === 'edit';
  const deleting = mode === 'delete';
  const targetId = target?.id;
  const labels = actionLabels[mode];
  const methods = templates.flatMap(method => [method, ...(method.variants ?? [])]).filter(template =>
    template.operation_contract && template.operation_contract.execution_route !== 'literature_candidate'
    && !template.python_source_sha256 && !template.implementation_module,
  );
  const base = methods.find(template => template.id === baseId);

  useEffect(() => {
    const dialog = dialogRef.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, []);

  useEffect(() => {
    if (targetId === undefined) return;
    const controller = new AbortController();
    getLocalAtomTemplate(targetId, controller.signal)
      .then(({ declaration, version: currentVersion }) => {
        if (controller.signal.aborted) return;
        setSavedName(String(declaration.name ?? targetId));
        setSource(JSON.stringify(declaration, null, 2));
        setVersion(currentVersion);
      })
      .catch((problem) => {
        if (!controller.signal.aborted) setError(formatApiError(problem));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [targetId]);

  function chooseBase(id: string) {
    const selected = methods.find((template) => template.id === id);
    setBaseId(id);
    setOperation(selected?.operation ?? '');
    setCategory(selected?.category ?? 'analysis');
    setDefaults(JSON.stringify(selected?.default_config ?? {}, null, 2));
    setPorts(JSON.stringify(selected?.flow_atom_blueprint?.ports ?? [], null, 2));
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || loading || (target && !version)) return;
    setError('');
    setBusy(true);
    try {
      if (deleting) {
        await deleteLocalAtomTemplate(target.id, version);
        onSaved('Template deleted.');
        return;
      }
      if (editing) {
        const declaration = parseJSON(source, 'Template JSON');
        if (!declaration || typeof declaration !== 'object' || Array.isArray(declaration)) {
          throw new Error('Enter one template object.');
        }
        await updateLocalAtomTemplate(target.id, declaration, version);
        onSaved('Template updated.', target.id);
        return;
      }
      const id = templateId.trim();
      const operationId = (base?.operation ?? operation.trim()) || id;
      const inherited = base?.flow_atom_blueprint;
      const declaration = {
        template_id: id,
        name: name.trim(),
        category,
        atom_type: base?.atom_type ?? id,
        operation: operationId,
        description: description.trim(),
        default_config: parseJSON(defaults, 'Parameter defaults'),
        ports: parseJSON(ports, 'Ports'),
        default_readiness_status: base?.default_readiness_status ?? 'not_configured',
        default_execution_scope: base?.default_execution_scope,
        parameter_options: base?.parameter_options,
        parameter_specs: base?.parameter_specs,
        backend_binding: inherited?.backend_binding,
        dependency_profile_id: inherited?.dependency_profile_id,
        dependency_optional: inherited?.dependency_optional,
        required_capabilities: inherited?.required_capabilities,
        capability_manifest: { allowed_operations: [operationId] },
      };
      const [item] = await importAtomFile('preset.json', JSON.stringify(declaration), false);
      onSaved('Template created.', item.template_id);
    } catch (problem) {
      setError(formatApiError(problem));
    } finally {
      setBusy(false);
    }
  }

  return (
    <dialog
      ref={dialogRef}
      className="atom-import-dialog atom-template-dialog"
      aria-labelledby="atom-template-title"
      onCancel={(event) => {
        event.preventDefault();
        if (!busy) onClose();
      }}
    >
      <form onSubmit={submit}>
        <header>
          <h2 id="atom-template-title">{labels.title}</h2>
        </header>
        <fieldset className="atom-import-body" disabled={busy || loading}>
          {loading ? (
            <p role="status">Loading template…</p>
          ) : target && !version ? null : deleting ? (
            <p>
              Delete <strong>{savedName}</strong> (<code>{target.id}</code>) from the Atom Library?
              Existing Flow nodes keep their saved definitions.
            </p>
          ) : editing ? (
            <>
              <p>Keep the template ID. Changes apply to new Flow nodes in all projects on this server.</p>
              <label>
                Template JSON
                <textarea className="atom-template-json" rows={10} required value={source} spellCheck={false}
                  onChange={(event) => setSource(event.target.value)} />
              </label>
            </>
          ) : (
            <>
              <label>
                Base method
                <select aria-label="Base method" value={baseId} onChange={(event) => chooseBase(event.target.value)}>
                  <option value="">Start from a blank template</option>
                  {methods.map((template) => (
                    <option key={template.id} value={template.id}>{templateTitle(template)} ({template.id})</option>
                  ))}
                </select>
              </label>
              <div className="atom-template-fields">
                <label>Name<input required value={name} onChange={(event) => setName(event.target.value)} /></label>
                <label>Template ID<input required value={templateId} onChange={(event) => setTemplateId(event.target.value)}
                  placeholder="lab_bandpass" spellCheck={false} /></label>
                <label>
                  Category
                  <select value={category} onChange={(event) => setCategory(event.target.value)}>
                    {categories.map((item) => <option key={item}>{item}</option>)}
                  </select>
                </label>
                <label>
                  Operation
                  <input value={operation} onChange={(event) => setOperation(event.target.value)}
                    readOnly={Boolean(base)} placeholder="Defaults to the template ID" spellCheck={false} />
                </label>
              </div>
              <label>Description<textarea placeholder="Optional" rows={2} value={description} onChange={(event) => setDescription(event.target.value)} /></label>
              <details>
                <summary>Parameters and ports</summary>
                <div className="atom-template-fields">
                  <label>Parameter defaults (JSON object)<textarea className="atom-template-json" rows={5} value={defaults} spellCheck={false}
                    onChange={(event) => setDefaults(event.target.value)} /></label>
                  <label>Ports (JSON array)<textarea className="atom-template-json" rows={5} value={ports} spellCheck={false}
                    onChange={(event) => setPorts(event.target.value)} /></label>
                </div>
              </details>
            </>
          )}
          {mode === 'create' && (
            <p>Presets are shared across projects. Choose a registered method to reuse its algorithm.
              A blank template needs a registered operation before it can run.</p>
          )}
          {error && <p className="error-message" role="alert">{error}</p>}
        </fieldset>
        <footer className="page-actions">
          <button type="button" className="ghost-button" onClick={onClose} disabled={busy}>Cancel</button>
          <button type="submit" className={deleting ? 'ghost-button danger' : 'primary-button'}
            disabled={busy || loading || (Boolean(target) && !version)}>
            {busy ? 'Working…' : labels.submit}
          </button>
        </footer>
      </form>
    </dialog>
  );
}
