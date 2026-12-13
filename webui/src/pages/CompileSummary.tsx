import { FileCode2 } from 'lucide-react';
import { useNavigate, useParams } from 'react-router-dom';
import { useShallow } from 'zustand/react/shallow';
import { useStore } from '../store';
import { DagLayerPreview } from '../components/DagLayerPreview';
import { selectProjectStatus } from '../features/project/projectStatus';

export function CompileSummary() {
  const lastResult = useStore((s) => s.compileResult);
  const loading = useStore((s) => s.loading);
  const snapshot = useStore((s) => s.snapshot);
  const compile = useStore((s) => s.compile);
  const createSnapshot = useStore((s) => s.createSnapshot);
  const status = useStore(useShallow(selectProjectStatus));
  const navigate = useNavigate();
  const { id: projectId } = useParams();
  const { hasFatalRisk } = status;
  const result = status.dirty ? null : lastResult;
  const readOnly = useStore((s) => !!s.importStatus?.read_only);
  const canCompile = !loading && !hasFatalRisk && !readOnly;

  return (
    <div className="page compile-summary work-page">
      <section className="page-header">
        <div>
          <span className="page-kicker">Readiness</span>
          <h2>Compile Summary</h2>
        </div>
        <div className="page-actions">
          <button className="primary-button" onClick={compile} disabled={!canCompile}>
            {loading ? 'Compiling…' : status.dirty ? 'Save and compile' : 'Compile Flow'}
          </button>
        </div>
      </section>

      {readOnly && <p className="muted">Create an editable copy in Import before compiling.</p>}
      {result && (
        <div className="compile-results">
          <dl className="compile-flow-meta">
            <div><dt>Flow ID</dt><dd><code>{result.flow_id || '—'}</code></dd></div>
            <div><dt>Flow revision</dt><dd>{result.revision ?? '—'}</dd></div>
          </dl>

          <DagLayerPreview layers={result.dag_layers} layerCount={result.layers} stepCount={result.steps} />

          {result.output_files && result.output_files.length > 0 && (
            <section className="compiled-files-panel">
              <h3>Compiled output files</h3>
              <ul className="file-list">
                {result.output_files.map((file, i) => (
                  <li key={i} className="file-item">
                    <FileCode2 size={14} />
                    <code>{file}</code>
                  </li>
                ))}
              </ul>
            </section>
          )}

          <section className="snapshot-panel">
            <div className="snapshot-header">
              <h3>Project snapshot</h3>
              <button className="ghost-button" onClick={createSnapshot} disabled={loading}>
                {loading ? 'Creating…' : 'Create snapshot'}
              </button>
            </div>
            {snapshot && (
              <div className="snapshot-info">
                <dl>
                  <div><dt>Snapshot ID</dt><dd>{snapshot.snapshot_id}</dd></div>
                  <div><dt>Flow revision</dt><dd><code>{snapshot.revision}</code></dd></div>
                  <div><dt>Created at</dt><dd>{new Date(snapshot.created_at).toLocaleString()}</dd></div>
                </dl>
              </div>
            )}
            {!snapshot && (
              <p className="muted">Create an immutable snapshot for execution and export tracking.</p>
            )}
          </section>
        </div>
      )}

      {!result && (
        <section className="workflow-panel">
          <div className="section-heading">
            <div>
              <h3>Before compiling</h3>
              <p className="muted">A compiled plan requires a saved Flow with no fatal validation risks.</p>
            </div>
            <button className="primary-button" onClick={compile} disabled={!canCompile}>
              {loading ? 'Compiling…' : status.dirty ? 'Save and compile' : 'Compile Flow'}
            </button>
          </div>
          {status.dirty && lastResult && <p>The previous compiled plan does not include the current changes.</p>}
          <div className="readiness-checklist">
            <CheckItem done={status.flowSaved} label={status.dirty ? 'Unsaved changes' : status.flowSaved ? 'Current Flow saved' : 'No saved Flow'} />
            <CheckItem done={status.validated && !hasFatalRisk} label="Validation passed without fatal risks" />
            <CheckItem done={status.dataDiscovered} label="Data discovered or relinked" />
          </div>
          {hasFatalRisk && projectId && (
            <button className="ghost-button" onClick={() => navigate(`/projects/${projectId}/checks`)}>
              Open validation fixes
            </button>
          )}
        </section>
      )}
    </div>
  );
}

function CheckItem({ done, label }: { done: boolean; label: string }) {
  return <div className={`check-item ${done ? 'done' : ''}`}>{done ? '✓' : '○'} {label}</div>;
}
