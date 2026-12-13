import { ConfirmButton } from './ConfirmButton';
import { type FormEvent, useCallback, useId, useState } from 'react';
import { ChevronRight } from 'lucide-react';
import {
  checkoutDesignBranch,
  createDesignBranch,
  createDesignCommit,
  deleteDesignBranch,
  formatApiError,
  getDesignDiff,
  getDesignHistory,
  initializeDesignHistory,
  listDesignCommits,
  renameDesignBranch,
  type DiffResult,
} from '../api/client';
import { useAsyncResource } from '../utils/useAsyncResource';
import type { HistoryControls } from './ProjectHistoryPanel';

type Editor = { kind: 'commit' | 'createBranch' } | { kind: 'renameBranch'; name: string };

function shortHash(hash: string) {
  return hash.slice(0, 8);
}

export function DesignHistoryPanel({ projectId, projectName, refreshKey, busy, runChange, setNotice }: HistoryControls & { projectName: string }) {
  const load = useCallback((signal: AbortSignal) => getDesignHistory(projectId, signal), [projectId, refreshKey]);
  const { data: status, loading, error } = useAsyncResource(load);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [editor, setEditor] = useState<Editor | null>(null);
  const [draft, setDraft] = useState('');
  const [actionError, setActionError] = useState('');
  const [diff, setDiff] = useState<DiffResult | null>(null);
  const [comparing, setComparing] = useState(false);
  const id = useId();
  const branches = status?.branches ? [...status.branches].sort((a, b) =>
    Number(b.is_current) - Number(a.is_current) || a.name.localeCompare(b.name)) : [];

  async function change(operation: () => Promise<void>, message: string) {
    setActionError('');
    setNotice('');
    try {
      await runChange(async () => {
        await operation();
        setDiff(null);
        setNotice(message);
      });
    } catch (failure) {
      setActionError(formatApiError(failure));
    }
  }

  function openEditor(next: Editor) {
    setEditor(next);
    setDraft(next.kind === 'renameBranch' ? next.name : '');
    setActionError('');
    setNotice('');
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    const name = draft.trim();
    if (!editor || !name) return;
    switch (editor.kind) {
      case 'commit':
        await change(async () => {
          await createDesignCommit(projectId, name);
          setEditor(null);
        }, 'Design committed.');
        break;
      case 'createBranch':
        await change(async () => {
          await createDesignBranch(projectId, name);
          setExpanded((previous) => ({ ...previous, [`branch:${name}`]: true }));
          setEditor(null);
        }, `Branch “${name}” created.`);
        break;
      case 'renameBranch':
        await change(async () => {
          await renameDesignBranch(projectId, editor.name, name);
          setExpanded((previous) => {
            const next = { ...previous };
            const oldKey = `branch:${editor.name}`;
            if (Object.prototype.hasOwnProperty.call(next, oldKey)) {
              next[`branch:${name}`] = next[oldKey];
              delete next[oldKey];
            }
            return next;
          });
          setEditor(null);
        }, `Branch renamed to “${name}”.`);
        break;
    }
  }

  async function compare(from: string, to: string) {
    setActionError('');
    setComparing(true);
    try {
      setDiff(await getDesignDiff(projectId, from, to));
    } catch (failure) {
      setActionError(formatApiError(failure));
    } finally {
      setComparing(false);
    }
  }

  function renderEditor() {
    if (!editor) return null;
    const committing = editor.kind === 'commit';
    const renaming = editor.kind === 'renameBranch';
    return (
      <form className="history-editor" onSubmit={submit}>
        <label>
          {committing ? 'Commit message' : renaming ? 'New branch name' : 'Branch name'}
          <input autoFocus value={draft} maxLength={committing ? undefined : 128}
            onChange={(event) => setDraft(event.target.value)} disabled={busy} />
        </label>
        <div className="history-actions">
          <button type="submit" className="ghost-button compact"
            disabled={busy || !draft.trim() || (renaming && draft.trim() === editor.name)}>
            {busy ? 'Saving…' : committing ? 'Save commit' : renaming ? 'Save name' : 'Create branch'}
          </button>
          <button type="button" className="ghost-button compact" disabled={busy} onClick={() => setEditor(null)}>Cancel</button>
        </div>
      </form>
    );
  }

  function renderBranch(head: string, name?: string, current = false) {
    const branchKey = name === undefined ? 'detached' : `branch:${name}`;
    const open = Object.prototype.hasOwnProperty.call(expanded, branchKey) ? expanded[branchKey] : current;
    const contentId = `${id}-${branchKey}`;
    return (
      <li className="history-node" key={branchKey}>
        <div className={`history-row ${current ? 'history-current' : ''}`}>
          <button type="button" className="history-disclosure history-branch-toggle" aria-expanded={open}
            aria-controls={contentId} onClick={() => setExpanded((previous) => ({ ...previous, [branchKey]: !open }))}>
            <ChevronRight size={15} aria-hidden="true" />
            <strong>{name ?? 'No branch selected (detached HEAD)'}</strong>
            <code className="history-node-meta">{shortHash(head)}</code>
            {current && <span className="history-current-badge">Current</span>}
          </button>
          {name !== undefined && (
            <div className="history-actions">
              {!current && (
                <button type="button" className="ghost-button compact" aria-label={`Switch to branch ${name}`}
                  title={status?.dirty ? 'Commit design changes before switching branches.' : undefined}
                  disabled={busy || comparing || editor !== null || status?.dirty} onClick={() => change(async () => {
                    await checkoutDesignBranch(projectId, name);
                    setExpanded((previous) => ({ ...previous, [branchKey]: true }));
                  }, `Switched to “${name}”.`)}>Switch</button>
              )}
              <button type="button" className="ghost-button compact" aria-label={`Rename branch ${name}`}
                disabled={busy || comparing} onClick={() => openEditor({ kind: 'renameBranch', name })}>Rename</button>
              {!current && (
                <ConfirmButton className="ghost-button compact danger" aria-label={`Delete branch ${name}`}
                  question={`Delete branch “${name}” from “${projectName}”?`}
                  detail={`This removes the design branch from project ${projectId}. Check the branch name before continuing.`}
                  action="Delete branch" disabled={busy || comparing || editor !== null} onConfirm={() => change(async () => {
                    await deleteDesignBranch(projectId, name);
                    setExpanded((previous) => {
                      const next = { ...previous };
                      delete next[branchKey];
                      return next;
                    });
                  }, `Branch “${name}” deleted.`)}>Delete branch…</ConfirmButton>
              )}
            </div>
          )}
        </div>
        {editor?.kind === 'renameBranch' && editor.name === name && renderEditor()}
        <div id={contentId} hidden={!open}>
          {open && <DesignCommitList projectId={projectId} refreshKey={refreshKey} branch={name}
            head={current ? status?.head?.commit_id : undefined} busy={busy || comparing} onCompare={compare} />}
        </div>
      </li>
    );
  }

  return (
    <>
      {(error || actionError) && <p className="history-error" role="alert">{error || actionError}</p>}
      {loading && <p className="history-empty">Loading design history…</p>}
      {status && !status.head && (
        <div className="history-toolbar">
          <span className="history-empty">Design history not initialized</span>
          <button type="button" className="ghost-button compact" disabled={busy} onClick={() => change(async () => {
            await initializeDesignHistory(projectId);
          }, 'Design history initialized.')}>Initialize</button>
        </div>
      )}
      {status?.head && (
        <>
          <div className="history-toolbar">
            <div className="history-actions">
              <button type="button" className="ghost-button compact" disabled={busy || comparing}
                onClick={() => openEditor({ kind: 'commit' })}>Commit</button>
              <button type="button" className="ghost-button compact" disabled={busy || comparing}
                onClick={() => openEditor({ kind: 'createBranch' })}>New branch</button>
            </div>
            {status.dirty && <span className="history-node-meta">Uncommitted changes</span>}
          </div>
          {editor?.kind !== 'renameBranch' && renderEditor()}
          <ul className="history-tree" aria-label="Design branches">
            {!branches.some((branch) => branch.is_current) && renderBranch(status.head.commit_id, undefined, true)}
            {branches.map((branch) => renderBranch(branch.commit_id, branch.name, branch.is_current))}
          </ul>
          {diff && <DesignDiff result={diff} onClose={() => setDiff(null)} />}
        </>
      )}
    </>
  );
}

interface DesignCommitListProps {
  projectId: string;
  refreshKey: number;
  branch?: string;
  head?: string;
  busy: boolean;
  onCompare: (from: string, to: string) => void;
}

const COMMIT_PAGE_SIZE = 50;

function DesignCommitList({ projectId, refreshKey, branch, head, busy, onCompare }: DesignCommitListProps) {
  const [limit, setLimit] = useState(COMMIT_PAGE_SIZE);
  const load = useCallback((signal: AbortSignal) => listDesignCommits(projectId, branch, limit + 1, 0, signal),
    [projectId, refreshKey, branch, limit]);
  const { data, loading, error } = useAsyncResource(load);
  if (loading) return <p className="history-empty history-descendants">Loading commits…</p>;
  if (error) return <p className="history-error history-descendants" role="alert">{error}</p>;
  if (!data?.length) return <p className="history-empty history-descendants">No commits yet</p>;

  return (
    <ul className="history-tree history-descendants" aria-label={branch ? `Commits on ${branch}` : 'Commits outside a branch'}>
      {data.slice(0, limit).map((commit) => (
        <li key={commit.commit_id} className="history-node">
          <div className="history-row">
            <div className="history-row-main">
              <span className="history-node-dot" aria-hidden="true" />
              <div className="history-node-copy">
                <div className="history-node-title">
                  <strong>{commit.message || 'Untitled commit'}</strong>
                  <code className="history-node-meta">{shortHash(commit.commit_id)}</code>
                  {commit.commit_id === head && <span className="history-current-badge">HEAD</span>}
                </div>
                <div className="history-node-meta">
                  <span>{commit.author.display_name}</span>
                  <time dateTime={commit.created_at}>{new Date(commit.created_at).toLocaleString()}</time>
                </div>
              </div>
            </div>
            <div className="history-actions">
              {commit.parents.map((parent, index) => (
                <button type="button" key={parent} className="ghost-button compact" disabled={busy}
                  aria-label={`Compare changes ${shortHash(commit.commit_id)} against ${shortHash(parent)}`}
                  onClick={() => onCompare(parent, commit.commit_id)}>
                  {commit.parents.length > 1 ? `Compare with parent ${index + 1}` : 'Compare changes'}
                </button>
              ))}
            </div>
          </div>
        </li>
      ))}
      {data.length > limit && (
        <li><button type="button" className="ghost-button compact" onClick={() => setLimit(limit + COMMIT_PAGE_SIZE)}>
          Load earlier commits
        </button></li>
      )}
    </ul>
  );
}

function DesignDiff({ result, onClose }: { result: DiffResult; onClose: () => void }) {
  return (
    <div className="history-editor">
      <div className="history-toolbar">
        <strong>Diff {shortHash(result.from_commit)} → {shortHash(result.to_commit)}</strong>
        <button type="button" className="ghost-button compact" onClick={onClose}>Close diff</button>
      </div>
      {result.changes.length === 0 ? <p className="history-empty">No changes</p> : (
        <ul className="history-diff">
          {result.changes.map((change, index) => (
            <li key={index}>
              <strong>{change.kind.replace(/_/g, ' ')}</strong>
              {change.node_id && <span> node {change.node_id}</span>}
              {change.edge_id && <span> edge {change.edge_id}</span>}
              {change.path && <span> {change.path}</span>}
              {change.before !== undefined && <del>{JSON.stringify(change.before)}</del>}
              {change.after !== undefined && <ins>{JSON.stringify(change.after)}</ins>}
            </li>
          ))}
        </ul>
      )}
      {result.from_flow_hash !== result.to_flow_hash && (
        <p className="history-node-meta">Flow hash {shortHash(result.from_flow_hash)} → {shortHash(result.to_flow_hash)}</p>
      )}
    </div>
  );
}
