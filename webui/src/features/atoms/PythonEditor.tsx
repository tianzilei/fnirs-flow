import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useParams } from 'react-router-dom';
import { Check, Code2, Download, FlaskConical, Save, X } from 'lucide-react';
import {
  exportAtom, formatApiError, importAtomFile, listRawRecordings, testPythonAtom,
  type AtomImportItem, type AtomTemplate, type AtomTestResult,
} from '../../api/client';
import './pythonEditor.css';

export type PythonDraft = {
  filename: string;
  content: string;
  editing_id?: string;
  previous_sha256?: string;
};

function saveFile(filename: string, content: string) {
  const url = URL.createObjectURL(new Blob([content], { type: 'text/plain;charset=utf-8' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function AtomFileActions({ atom, onEdit }: {
  atom: AtomTemplate;
  onEdit: (draft: PythonDraft) => void;
}) {
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  async function open(edit: boolean) {
    setBusy(true);
    setError('');
    try {
      const file = await exportAtom(atom.id);
      if (edit) onEdit({ ...file, editing_id: atom.id, previous_sha256: file.sha256 });
      else saveFile(file.filename, file.content);
    } catch (err) {
      setError(formatApiError(err));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="atom-file-actions button-group">
      {atom.python_source_sha256 && (
        <button type="button" className="ghost-button" disabled={busy} aria-haspopup="dialog" onClick={() => void open(true)}>
          <Code2 size={15} aria-hidden="true" /> Edit Code
        </button>
      )}
      <button type="button" className="ghost-button" disabled={busy} onClick={() => void open(false)}>
        <Download size={15} aria-hidden="true" /> Export Atom
      </button>
      {error && <p role="alert" className="error-message">{error}</p>}
    </div>
  );
}

export function PythonEditor({ draft, onClose, onRegistered }: {
  draft: PythonDraft;
  onClose: () => void;
  onRegistered: (items: AtomImportItem[]) => void;
}) {
  const { id = '' } = useParams();
  const dialog = useRef<HTMLDialogElement>(null);
  const gutter = useRef<HTMLDivElement>(null);
  const sidebar = useRef<HTMLElement>(null);
  const [code, setCode] = useState(draft.content);
  const [recording, setRecording] = useState('');
  const [recordings, setRecordings] = useState<string[]>([]);
  const [dataError, setDataError] = useState('');
  const [result, setResult] = useState<AtomTestResult | null>(null);
  const [info, setInfo] = useState<AtomImportItem | null>(null);
  const [busy, setBusy] = useState<'testing' | 'saving' | null>(null);
  const [error, setError] = useState('');
  const [discard, setDiscard] = useState(false);
  const editing = !!draft.editing_id;
  const dirty = draft.content !== code;
  const { editing_id, previous_sha256 } = draft;
  const lines = code.split('\n').length;
  const canSubmit = !!code.trim() && !busy && !discard;
  const cancel = () => {
    if (busy) return;
    if (dirty) setDiscard(true);
    else onClose();
  };

  useLayoutEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    listRawRecordings(id, controller.signal).then(items => {
      if (!controller.signal.aborted) setRecordings(items);
    }).catch(err => { if (!controller.signal.aborted) setDataError(formatApiError(err)); });
    return () => controller.abort();
  }, [id]);

  useEffect(() => {
    if (!code.trim()) return;
    let active = true;
    const timer = window.setTimeout(() => {
      void importAtomFile(draft.filename, code, true, { editing_id, previous_sha256 })
        .then(items => { if (active) setInfo(items[0]); })
        .catch(err => { if (active) setError(formatApiError(err)); });
    }, 450);
    return () => { active = false; window.clearTimeout(timer); };
  }, [code, draft.filename, editing_id, previous_sha256]);

  async function submit(action: 'testing' | 'saving') {
    if (!canSubmit) return;
    setBusy(action);
    setError('');
    try {
      if (action === 'saving') {
        onRegistered(await importAtomFile(draft.filename, code, false, { editing_id, previous_sha256 }));
      } else {
        setResult(null);
        const output = await testPythonAtom(id, code, recording);
        setResult(output);
      }
    } catch (err) {
      setError(formatApiError(err));
    } finally {
      setBusy(null);
      sidebar.current?.scrollTo(0, 0);
    }
  }

  return (
    <dialog ref={dialog} className="python-editor" aria-labelledby="python-editor-title"
      onCancel={e => { e.preventDefault(); cancel(); }}>
      <header>
        <div>
          <h2 id="python-editor-title">{editing ? 'Edit Code' : 'Python Atom'}</h2>
          <span>{draft.filename}{dirty ? ' · Edited' : ''}</span>
        </div>
        <div className="button-group">
          <button type="button" className="ghost-button" onClick={() => saveFile(draft.filename, code)}>
            <Download size={15} aria-hidden="true" /> Export draft
          </button>
          <button type="button" className="ghost-button" disabled={!!busy} onClick={cancel} aria-label="Close editor">
            <X size={17} aria-hidden="true" />
          </button>
        </div>
      </header>

      <div className="python-editor-body">
        <div className="python-editor-source">
          <div className="python-gutter" aria-hidden="true" ref={gutter}>
            {Array.from({ length: lines }, (_, n) => n + 1).join('\n')}
          </div>
          <textarea aria-label="Python source" autoCapitalize="off" autoCorrect="off" autoComplete="off"
            spellCheck={false} wrap="off" value={code} readOnly={!!busy || discard}
            onScroll={event => { if (gutter.current) gutter.current.scrollTop = event.currentTarget.scrollTop; }}
            onKeyDown={event => {
              if (event.key !== 'Enter' || event.nativeEvent.isComposing || event.currentTarget.readOnly) return;
              const input = event.currentTarget;
              const before = input.value.slice(0, input.selectionStart);
              const line = before.slice(before.lastIndexOf('\n') + 1);
              const indent = (line.match(/^\s*/)?.[0] ?? '') + (line.trimEnd().endsWith(':') ? '    ' : '');
              if (indent) {
                event.preventDefault();
                input.setRangeText('\n' + indent, input.selectionStart, input.selectionEnd, 'end');
                input.dispatchEvent(new Event('input', { bubbles: true }));
              }
            }}
            onChange={event => {
              setCode(event.target.value);
              setInfo(null);
              setResult(null);
              setError('');
            }} />
        </div>
        <aside className="python-test-panel" ref={sidebar}>
          <section>
            <h3>Test Atom</h3>
            <label htmlFor="atom-recording">Test input</label>
            <select id="atom-recording" disabled={!!busy || discard} value={recording}
              onChange={event => { setRecording(event.target.value); setResult(null); setError(''); }}>
              <option value="">Demo signal · 60 s</option>
              {recordings.map(item => <option key={item} value={item}>{item}</option>)}
            </select>
            {dataError && <p role="alert">{dataError}</p>}
            <p>{recording ? 'Uses the linked recording and converts it to the declared signal type.' :
              recordings.length ? 'Choose a project recording above to test with your data.' :
              'Link SNIRF data in Data Workspace to test a project recording.'}</p>
            <p>Testing runs this code with local file access in a separate process. Only run code you trust.</p>
            <button className="ghost-button" type="button" disabled={!canSubmit} onClick={() => void submit('testing')}>
              <FlaskConical size={16} aria-hidden="true" />{busy === 'testing' ? 'Testing…' : 'Test Atom'}
            </button>
          </section>
          {error && <div className="python-test-error" role="alert">{error}</div>}
          <div role="status">
            {busy === 'testing' ? 'Running with default parameters…' : result && (
              <section className="python-result">
                <h3><Check size={16} aria-hidden="true" /> Test passed · {(result.duration_ms / 1000).toFixed(2)} s</h3>
                <p>Input · {result.input_summary}</p>
                <p>Output · {result.output_summary}</p>
                <pre>{result.preview}</pre>
                {result.log && <pre>{result.log}</pre>}
              </section>
            )}
          </div>
          {info && (
            <section className="python-declaration">
              <h3>{info.name}</h3>
              <p><code>{info.template_id}</code> · {info.category}</p>
              <dl>
                <dt>Operation</dt><dd>{info.operation}</dd>
                <dt>Entry point</dt><dd>{info.implementation?.split(':').pop()}(context)</dd>
                <dt>Inputs</dt><dd>{info.inputs.join(', ') || 'None'}</dd>
                <dt>Outputs</dt><dd>{info.outputs.join(', ') || 'None'}</dd>
                {Object.entries(info.default_config).map(([key, value]) => (
                  <div key={key}><dt>{key}</dt><dd>{JSON.stringify(value)}</dd></div>
                ))}
              </dl>
            </section>
          )}
        </aside>
      </div>
      <footer>
        {discard ? <>
          <span role="alert">Discard your unsaved changes?</span>
          <div className="button-group">
            <button type="button" className="ghost-button" onClick={() => setDiscard(false)}>Keep editing</button>
            <button type="button" className="primary-button" onClick={onClose}>Discard changes</button>
          </div>
        </> : <>
          <span>{editing ? 'Existing Flow nodes keep their saved code. Add a new node to use this version.' :
            'Registration saves the code for all projects on this server. Review it in Runs before execution.'}</span>
          <div className="button-group">
            <button type="button" className="ghost-button" disabled={!!busy} onClick={cancel}>Cancel</button>
            <button type="button" className="primary-button" disabled={!canSubmit || !info || (editing && !dirty)}
              onClick={() => void submit('saving')}>
              <Save size={16} aria-hidden="true" />
              {busy === 'saving' ? 'Saving…' : editing ? 'Save changes' : 'Register Atom'}
            </button>
          </div>
        </>}
      </footer>
    </dialog>
  );
}
