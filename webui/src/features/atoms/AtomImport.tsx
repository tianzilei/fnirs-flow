import { useLayoutEffect, useRef, useState } from 'react';
import { Code2, Download, FileUp, FlaskConical, Upload } from 'lucide-react';
import { formatApiError, importAtomFile, type AtomImportItem } from '../../api/client';
import example from './atom-template.json';
import pythonTemplate from './python-template.py?raw';
import type { PythonDraft } from './PythonEditor';
import './atomImport.css';

const templateName = 'atom-template.json';
const template = JSON.stringify(example, null, 2) + '\n';

type ImportActions = {
  onImported: (items: AtomImportItem[]) => void;
  onPython: (draft: PythonDraft) => void;
};

export function AtomImport({ onImported, onPython, onCreate }: ImportActions & { onCreate: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="page-actions atom-import-actions">
      <a className="ghost-button" download={templateName}
        href={'data:application/octet-stream;charset=utf-8,' + encodeURIComponent(template)}>
        <Download size={16} aria-hidden="true" /> Download template (JSON)
      </a>
      <a className="ghost-button" download="demo_od_center.py"
        href={'data:text/plain;charset=utf-8,' + encodeURIComponent(pythonTemplate)}>
        <Download size={16} aria-hidden="true" /> Download Python template
      </a>
      <button type="button" className="ghost-button" aria-haspopup="dialog" onClick={onCreate}>
        <Code2 size={16} aria-hidden="true" /> New JSON Atom
      </button>
      <button type="button" className="ghost-button" aria-haspopup="dialog"
        onClick={() => onPython({ filename: 'demo_od_center.py', content: pythonTemplate })}>
        <Code2 size={16} aria-hidden="true" /> New Python Atom
      </button>
      <button className="primary-button" type="button" aria-haspopup="dialog"
        onClick={event => { event.currentTarget.focus(); setOpen(true); }}>
        <Upload size={16} aria-hidden="true" /> Import Atom
      </button>
      {open && <AtomImportDialog onClose={() => setOpen(false)} onImported={onImported} onPython={onPython} />}
    </div>
  );
}

function AtomImportDialog({ onClose, onImported, onPython }: ImportActions & { onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const [pasted, setPasted] = useState<string | null>(null);
  const [file, setFile] = useState<{ name: string; content: string; items: AtomImportItem[] } | null>(null);
  const [busy, setBusy] = useState<'checking' | 'installing' | null>(null);
  const [error, setError] = useState('');
  const installing = busy === 'installing';

  useLayoutEffect(() => {
    const current = dialog.current!;
    current.showModal();
    return () => current.close();
  }, []);

  async function inspect(source: File) {
    setFile(null);
    setError('');
    setBusy('checking');
    try {
      const content = await source.text();
      if (/\.py$/i.test(source.name) && /^(?:async\s+)?def\s+/m.test(content)) {
        onClose();
        onPython({ filename: source.name, content });
        return;
      }
      const items = await importAtomFile(source.name, content, true);
      if (items.some(item => item.python_source_sha256)) {
        onClose();
        onPython({ filename: source.name, content });
        return;
      }
      setFile({ name: source.name, content, items });
    } catch (err) {
      setError(formatApiError(err));
    } finally {
      setBusy(null);
    }
  }

  async function install() {
    if (!file || busy) return;
    setBusy('installing');
    setError('');
    try {
      const items = await importAtomFile(file.name, file.content, false);
      onClose();
      onImported(items);
    } catch (err) {
      setError(formatApiError(err));
      setBusy(null);
    }
  }

  return (
    <dialog ref={dialog} className="atom-import-dialog" aria-labelledby="atom-import-title"
      onCancel={event => { event.preventDefault(); if (!installing) onClose(); }}>
      <header>
        <h2 id="atom-import-title">Import Atom</h2>
        <p>Choose a JSON declaration or a Python file. Files with a function open in the code editor.</p>
      </header>
      <div className="atom-import-body">
        <div className="atom-import-source">
          <input ref={picker} type="file" accept=".json,.py" hidden aria-label="Atom file"
            onChange={event => {
              const selected = event.target.files?.[0];
              event.target.value = '';
              if (selected) { setPasted(null); void inspect(selected); }
            }} />
          <button className="ghost-button" type="button" disabled={!!busy} onClick={() => picker.current?.click()}>
            <FileUp size={16} aria-hidden="true" />{file ? 'Change file' : 'Choose file'}
          </button>
          {pasted === null && <button type="button" className="ghost-button" disabled={!!busy}
            onClick={() => { setPasted(''); setFile(null); setError(''); }}>
            Paste JSON
          </button>}
          {pasted === null && (file ? <span>{file.name}</span> : (
            <button type="button" className="ghost-button" disabled={!!busy}
              onClick={() => void inspect(new File([template], templateName))}>
              <FlaskConical size={16} aria-hidden="true" /> Use example
            </button>
          ))}
        </div>
        {pasted !== null && <>
          <label className="atom-import-json">
            Template JSON
            <textarea autoFocus rows={7} spellCheck={false} disabled={!!busy} value={pasted}
              placeholder="Paste one template, an array or an object with a templates array."
              onChange={event => { setPasted(event.target.value); setFile(null); setError(''); }} />
          </label>
          <button className="ghost-button" type="button" disabled={!!busy || !pasted.trim()}
            onClick={() => void inspect(new File([pasted], 'pasted.json'))}>Preview JSON</button>
        </>}
        {error && <p role="alert" className="error-message">{error}</p>}
        <div role="status">{busy === 'checking' ? 'Checking file…' : file &&
          (file.items.length === 1 ? '1 Atom found' : file.items.length + ' Atoms found')}</div>
        {file?.items.map(item => (
          <article className="atom-import-item" key={item.template_id}>
            <h3>{item.name}</h3>
            <code>{item.template_id}</code>
            <dl>
              <dt>Category</dt><dd>{item.category}</dd>
              <dt>Operation</dt><dd>{item.operation}</dd>
              <dt>Inputs</dt><dd>{item.inputs.join(', ') || 'None'}</dd>
              <dt>Outputs</dt><dd>{item.outputs.join(', ') || 'None'}</dd>
              {Object.keys(item.default_config).length > 0 && <>
                <dt>Defaults</dt>
                <dd className="atom-import-defaults">
                  {Object.entries(item.default_config).map(([key, value]) => (
                    <code key={key}>{key} = {typeof value === 'string' ? value : JSON.stringify(value)}</code>
                  ))}
                </dd>
              </>}
            </dl>
            {item.implementation ? <p>Requires {item.implementation} in the server environment.</p>
              : !item.registered_operation && <p>Definition only. No runtime handler is registered for this operation.</p>}
          </article>
        ))}
        <p>Templates are shared across projects on this server. This preview does not run Python.
          After compilation, review and trust local Atoms in Runs before execution.</p>
      </div>
      <footer className="page-actions">
        <button type="button" className="ghost-button" disabled={installing} onClick={onClose}>Cancel</button>
        <button type="button" className="primary-button" disabled={!file || !!busy} onClick={() => void install()}>
          {installing ? 'Importing…' : 'Confirm import'}
        </button>
      </footer>
    </dialog>
  );
}
