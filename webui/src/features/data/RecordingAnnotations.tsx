import { useEffect, useRef, useState } from 'react';
import { deleteRecordingAnnotation, formatApiError, saveRecordingAnnotation } from '../../api/client';
import type { RecordingAnnotation } from '../../api/generated';

type Draft = Omit<RecordingAnnotation, 'time_s'> & { time_s: string };
const timeLabel = new Intl.NumberFormat('en', { maximumFractionDigits: 4 });

export function newAnnotation(channel: number, time: number): Draft {
  return { id: crypto.randomUUID(), channel, time_s: String(time), text: '', version: 0 };
}

export function RecordingAnnotations({
  projectId, recording, duration, annotations, draft, setDraft, onAdd, onChanged, onLocate,
}: {
  projectId: string; recording: string; duration: number; annotations: RecordingAnnotation[];
  draft: Draft | null; setDraft: (draft: Draft | null) => void; onAdd: () => void;
  onChanged: () => void; onLocate: (time: number) => void;
}) {
  const contents = useRef<HTMLTextAreaElement>(null);
  const addButton = useRef<HTMLButtonElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [status, setStatus] = useState('');
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);
  const editing = draft?.id;
  const time = draft?.time_s.trim() ? Number(draft.time_s) : NaN;
  const ready = Boolean(draft?.text.trim()) && time >= 0 && time < duration;

  useEffect(() => {
    if (editing) contents.current?.focus();
    setError('');
  }, [editing]);

  function closeEditor() {
    setDraft(null);
    addButton.current?.focus();
  }

  async function save(change: Draft) {
    setBusy(true);
    setError('');
    setStatus('');
    try {
      const { id, ...input } = change;
      await saveRecordingAnnotation(projectId, recording, id, { ...input, time_s: time });
      onChanged();
      closeEditor();
      setStatus('Annotation saved.');
    } catch (failure) {
      onChanged();
      setError(formatApiError(failure));
    } finally {
      setBusy(false);
    }
  }

  async function remove(annotation: RecordingAnnotation) {
    setBusy(true);
    setError('');
    setStatus('');
    try {
      await deleteRecordingAnnotation(projectId, recording, annotation);
      setConfirmDelete(null);
      if (draft?.id === annotation.id) closeEditor();
      else addButton.current?.focus();
      setStatus('Annotation deleted.');
    } catch (failure) {
      setError(formatApiError(failure));
    } finally {
      onChanged();
      setBusy(false);
    }
  }

  return (
    <div className="recording-annotations">
      <div className="button-group">
        <h5>Annotations</h5>
        <button ref={addButton} type="button" className="ghost-button compact" aria-disabled={busy}
          onClick={() => { if (!busy) onAdd(); }}>Add annotation</button>
      </div>
      {draft && <form className="recording-annotation-form" onSubmit={event => {
        event.preventDefault();
        if (ready && !busy) void save(draft);
      }}>
        <label>Time (s)
          <input type="number" step="any" min="0" value={draft.time_s} readOnly={busy}
            onChange={event => setDraft({ ...draft, time_s: event.target.value })} />
        </label>
        <label>Annotation text
          <textarea ref={contents} rows={2} maxLength={1000} value={draft.text} readOnly={busy}
            onChange={event => setDraft({ ...draft, text: event.target.value })} />
        </label>
        {draft.time_s.trim() && !(time >= 0 && time < duration) && (
          <p>Enter a time from 0 to less than {timeLabel.format(duration)} s.</p>
        )}
        <div className="button-group">
          <button type="submit" className="primary-button compact" aria-disabled={!ready || busy}>Save annotation</button>
          <button type="button" className="ghost-button compact" disabled={busy} onClick={closeEditor}>Cancel</button>
        </div>
      </form>}
      {annotations.length > 0 && <ul className="recording-annotation-list">
        {annotations.map(annotation => <li key={annotation.id}>
          <button type="button" className="ghost-button compact" onClick={() => onLocate(annotation.time_s)}>
            {timeLabel.format(annotation.time_s)} s
          </button>
          <span>{annotation.text}</span>
          <div className="button-group">
            {confirmDelete === annotation.id ? <>
              <button type="button" className="ghost-button compact" disabled={busy}
                onClick={() => void remove(annotation)}>Confirm delete</button>
              <button type="button" className="ghost-button compact" onClick={() => setConfirmDelete(null)}>Keep annotation</button>
            </> : <>
              <button type="button" className="ghost-button compact" disabled={busy} onClick={() => {
                setDraft({ ...annotation, time_s: String(annotation.time_s) });
              }}>Edit annotation</button>
              <button type="button" className="ghost-button compact" disabled={busy}
                onClick={() => setConfirmDelete(annotation.id)}>Delete annotation</button>
            </>}
          </div>
        </li>)}
      </ul>}
      {error && <p role="alert">{error}</p>}
      <p role="status" className={status ? undefined : 'visually-hidden'}>{status}</p>
    </div>
  );
}
