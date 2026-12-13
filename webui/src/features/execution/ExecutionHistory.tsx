import { useState } from 'react';
import { ArrowRight, History, RefreshCw } from 'lucide-react';
import { Link } from 'react-router-dom';
import type { ExecutionJob } from '../../api/client';
import { ExecutionTime } from './ExecutionTime';
import { hasSavedResults, runResultsPath } from './store';

export function attemptStatus(attempt: ExecutionJob) {
  const result = attempt.result;
  if (attempt.status === 'completed' && result?.failed) return result.successful ? 'partial' : 'failed';
  return attempt.status;
}

export function ExecutionHistory({ history, selectedId, error, refresh, busy, basePath, planned }: {
  history: ExecutionJob[];
  selectedId?: string;
  error: string;
  refresh: () => Promise<void>;
  busy: boolean;
  basePath: string;
  planned: boolean;
}) {
  const [refreshing, setRefreshing] = useState(false);
  return (
    <section className="summary-block execution-history" aria-labelledby="execution-history-title">
      <header>
        <History size={16} aria-hidden="true" />
        <h3 id="execution-history-title">Execution History</h3>
        <span className="muted">{history.length}</span>
        <button type="button" className="icon-button compact" aria-label="Refresh execution history"
          title="Refresh execution history" disabled={busy || refreshing} onClick={async () => {
            setRefreshing(true);
            try { await refresh(); } finally { setRefreshing(false); }
          }}>
          <RefreshCw className={refreshing ? 'spin' : ''} size={14} aria-hidden="true" />
        </button>
      </header>
      {error && <p role="alert">Could not load execution history. {error}</p>}
      {!error && !history.length && <p className="muted">No saved attempts yet.</p>}
      {history.length > 0 && (
        <ol className="execution-history-list" aria-label="Attempts, newest first">
          {history.map((attempt, index) => {
            const result = attempt.result;
            const latest = index === 0;
            const status = attemptStatus(attempt);
            return (
              <li key={attempt.attempt_id}>
                <Link className="history-attempt" aria-current={selectedId === attempt.attempt_id ? 'page' : undefined}
                  to={latest && !planned ? basePath : `${basePath}?attempt=${encodeURIComponent(attempt.attempt_id)}`}>
                  <strong><ExecutionTime createdAt={attempt.created_at} /></strong>
                  <span className={`status-chip ${status}`}>{status}</span>
                  <span className="execution-history-meta">
                    {latest && <b>Latest</b>}
                    {result && <span>{result.successful}/{result.total_runs} completed</span>}
                    {attempt.snapshot_id && <span>{attempt.snapshot_id}</span>}
                  </span>
                  <span className="execution-history-details">
                    <code>{attempt.attempt_id}</code>
                    {result?.approved_by && result.approved_at && (
                      <span>Plan approved by {result.approved_by} · <ExecutionTime createdAt={result.approved_at} /></span>
                    )}
                    {result?.archived_by && result.archived_at && (
                      <span>Archived by {result.archived_by} · <ExecutionTime createdAt={result.archived_at} /></span>
                    )}
                  </span>
                </Link>
                {hasSavedResults(attempt) && (
                  <Link className="history-results" to={runResultsPath(attempt.project_id, attempt.attempt_id)}
                    aria-label={`Open results for ${attempt.attempt_id}`}>
                    Results <ArrowRight size={14} aria-hidden="true" />
                  </Link>
                )}
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}
