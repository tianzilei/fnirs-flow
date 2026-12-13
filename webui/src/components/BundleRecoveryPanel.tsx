import { type FormEvent, useCallback, useEffect, useId, useRef, useState } from 'react';
import { ChevronRight, Loader2 } from 'lucide-react';
import {
  formatApiError,
  getVersionHistory,
  restoreProjectRevision,
  setBundleRevisionLabel,
  type VersionHistoryEntry,
} from '../api/client';
import { useAsyncResource } from '../utils/useAsyncResource';
import type { HistoryControls } from './ProjectHistoryPanel';

interface RevisionNode {
  entry: VersionHistoryEntry;
  restoredFrom?: number;
  children: RevisionNode[];
}

function buildRevisionTree(entries: VersionHistoryEntry[]): RevisionNode[] {
  const nodes = new Map<number, RevisionNode>();
  const roots: RevisionNode[] = [];
  for (const entry of [...entries].sort((a, b) => a.revision - b.revision)) {
    const source = /^restored_revision_(\d+)$/.exec(entry.reason);
    const restoredFrom = source ? Number(source[1]) : undefined;
    const node: RevisionNode = { entry, restoredFrom, children: [] };
    const parent = nodes.get(restoredFrom ?? entry.revision - 1);
    (parent?.children ?? roots).push(node);
    nodes.set(entry.revision, node);
  }
  return roots;
}

type RevisionAction = { kind: 'rename' | 'restore'; revision: number; baseRevision: number };

export function BundleRecoveryPanel({ projectId, refreshKey, busy, runChange, setNotice }: HistoryControls) {
  const load = useCallback(async (signal: AbortSignal) => {
    const revisions = await getVersionHistory(projectId, signal);
    if (!Array.isArray(revisions)) throw new Error('Invalid version history response');
    return revisions;
  }, [projectId, refreshKey]);
  const { data, loading, error } = useAsyncResource(load);
  const [collapsed, setCollapsed] = useState<Set<number>>(() => new Set());
  const [action, setAction] = useState<RevisionAction | null>(null);
  const [draft, setDraft] = useState('');
  const [actionError, setActionError] = useState('');
  const modalBusy = useRef(false);
  const confirmationRef = useRef<HTMLDialogElement>(null);
  const restoreTriggerRef = useRef<HTMLButtonElement | null>(null);
  const id = useId();

  const closeAction = useCallback(() => {
    if (modalBusy.current) return;
    confirmationRef.current?.close();
    restoreTriggerRef.current?.focus();
    restoreTriggerRef.current = null;
    setAction(null);
  }, []);
  useEffect(() => {
    const dialog = confirmationRef.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, [action, data]);

  function startAction(kind: RevisionAction['kind'], entry: VersionHistoryEntry) {
    setAction({
      kind, revision: entry.revision,
      baseRevision: data?.find(version => version.current)?.revision ?? 0,
    });
    setDraft(entry.label ?? '');
    setActionError('');
    setNotice('');
  }

  function toggle(revision: number) {
    setCollapsed((previous) => {
      const next = new Set(previous);
      if (next.has(revision)) next.delete(revision);
      else next.add(revision);
      return next;
    });
  }

  async function rename(event: FormEvent) {
    event.preventDefault();
    if (!action) return;
    const { revision } = action;
    const label = draft.trim() || null;
    setActionError('');
    try {
      await runChange(async () => {
        await setBundleRevisionLabel(projectId, revision, label);
        setAction(null);
        setNotice(label ? `Revision ${revision} renamed to “${label}”.` : `Name removed from revision ${revision}.`);
      }, false);
    } catch (failure) {
      setActionError(formatApiError(failure));
    }
  }

  async function restore() {
    if (!action) return;
    const { revision } = action;
    setActionError('');
    modalBusy.current = true;
    try {
      await runChange(async () => {
        const project = await restoreProjectRevision(projectId, revision, action.baseRevision);
        restoreTriggerRef.current = null;
        setCollapsed((previous) => {
          const next = new Set(previous);
          next.delete(revision);
          return next;
        });
        setAction(null);
        setNotice(`Revision ${revision} restored as revision ${project.revision}.`);
        return project;
      });
    } catch (failure) {
      setActionError(formatApiError(failure));
    } finally {
      modalBusy.current = false;
    }
  }

  function renderRevision({ entry, restoredFrom, children }: RevisionNode) {
    const { revision, label, current } = entry;
    const expanded = !collapsed.has(revision);
    const childrenId = `${id}-revision-${revision}`;
    const activeAction = action?.revision === revision ? action.kind : null;
    return (
      <li key={revision} className="history-node">
        <div className={`history-row ${current ? 'history-current' : ''}`}>
          <div className="history-row-main">
            {children.length > 0 ? (
              <button
                type="button"
                className="history-disclosure history-node-toggle"
                aria-label={`Descendants of revision ${revision}`}
                aria-expanded={expanded}
                aria-controls={childrenId}
                onClick={() => toggle(revision)}
                disabled={action !== null}
              ><ChevronRight size={15} aria-hidden="true" /></button>
            ) : <span className="history-node-dot" aria-hidden="true" />}
            <div className="history-node-copy">
              <div className="history-node-title">
                <strong>{label || `Revision ${revision}`}</strong>
                {label && <span className="history-node-meta">Revision {revision}</span>}
                {current && <span className="history-current-badge">Current</span>}
              </div>
              <div className="history-node-meta">
                <span>{restoredFrom === undefined ? entry.reason.replace(/_/g, ' ') : `Restored from revision ${restoredFrom}`}</span>
                <time dateTime={entry.saved_at}>{new Date(entry.saved_at).toLocaleString()}</time>
              </div>
            </div>
          </div>
          <div className="history-actions">
            <button type="button" className="ghost-button compact" aria-label={`Rename revision ${revision}`}
              onClick={() => startAction('rename', entry)} disabled={busy || action?.kind === 'restore'}>Rename</button>
            {!current && (
              <button type="button" className="ghost-button compact" aria-label={`Restore revision ${revision}`}
                onClick={(event) => {
                  restoreTriggerRef.current = event.currentTarget;
                  startAction('restore', entry);
                }} disabled={busy}>
                Restore
              </button>
            )}
          </div>
        </div>
        {activeAction === 'rename' && (
          <form className="history-editor" onSubmit={rename}>
            <label>
              Revision name
              <input autoFocus value={draft} maxLength={120} placeholder={`Revision ${revision}`}
                onChange={(event) => setDraft(event.target.value)} disabled={busy} />
            </label>
            {actionError && <p className="history-error" role="alert">{actionError}</p>}
            <div className="history-actions">
              <button type="submit" className="ghost-button compact" disabled={busy || (draft.trim() || null) === (label ?? null)}>
                {busy ? 'Saving…' : 'Save name'}
              </button>
              <button type="button" className="ghost-button compact" onClick={closeAction} disabled={busy}>Cancel</button>
            </div>
          </form>
        )}
        {activeAction === 'restore' && (
          <dialog ref={confirmationRef} className="history-restore-confirmation"
            role="alertdialog" aria-label={`Restore revision ${revision}`}
            onCancel={(event) => { event.preventDefault(); closeAction(); }}>
            <p>Restore revision {revision} as a new project revision? This also restores its design history.</p>
            {actionError && <p className="history-error" role="alert">{actionError}</p>}
            <div className="history-actions">
              <button type="button" className="primary-button" onClick={restore} disabled={busy}>
                {busy ? 'Restoring…' : 'Confirm restore'}
              </button>
              <button type="button" className="ghost-button compact" onClick={closeAction} disabled={busy}>Cancel</button>
            </div>
          </dialog>
        )}
        {children.length > 0 && (
          <ul className="history-tree history-descendants" id={childrenId} hidden={!expanded}>
            {children.map(renderRevision)}
          </ul>
        )}
      </li>
    );
  }

  return (
    <>
      {error && <p className="history-error" role="alert">{error}</p>}
      {loading && <p className="inline-loading" role="status"><Loader2 size={16} className="spin" aria-hidden="true" /> Loading revisions…</p>}
      {data && (data.length > 0 ? (
        <ul className="history-tree" aria-label="Bundle revisions">{buildRevisionTree(data).map(renderRevision)}</ul>
      ) : <p className="history-empty">No version history available</p>)}
    </>
  );
}

// Backward-compatible alias
export { BundleRecoveryPanel as VersionHistoryPanel };
