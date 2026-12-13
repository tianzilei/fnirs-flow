import { countLabel } from '../utils/wording';
import { TrustAtomButton } from '../components/TrustAtomButton';
import { Fragment, useState } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { AlertTriangle, Boxes, CheckCircle2, ChevronDown, ChevronRight, Clock3, CopyCheck, FileJson, GitFork, Play, Radar, XCircle } from 'lucide-react';
import { CopyPathButton } from '../components/CopyPathButton';
import { useShallow } from 'zustand/react/shallow';
import { useStore } from '../store';
import {
  selectCurrentAttempt,
  hasSavedResults,
  hasScopedOutputs,
  runResultsPath,
  selectProgressEvents,
} from '../features/execution/store';
import { ExecutionHistory, attemptStatus } from '../features/execution/ExecutionHistory';
import { atomExecutionRows, atomOutputSummary } from '../features/execution/atomOrder';
import { selectImportStatus } from '../features/packages/store';
import { selectProjectStatus } from '../features/project/projectStatus';
import { isExecutionActive, type AtomExecutionSummary } from '../api/client';
import type { Run } from '../store/types';
import { resultRows, useProjectResults } from '../features/results/useProjectResults';
import { SelectMenu } from '../components/SelectMenu';

interface ProcessedQcRow {
  fnirs_record_id?: string;
  model_id?: string;
  channel?: string;
  chromophore?: string;
  solver_requested?: string;
  solver_effective?: string;
  ar1_rho?: string;
  ar_iterations?: string;
  ar_converged?: string;
  irls_iterations?: string;
  irls_converged?: string;
  low_weight_fraction?: string;
  rank?: string;
  condition_number?: string;
  residual_df?: string;
  covariance_status?: string;
  qc_status?: string;
  reason_code?: string;
}

const statusIcons: Record<string, typeof Clock3> = {
  completed: CheckCircle2,
  failed: XCircle,
  running: Radar,
  planned: Clock3,
};

export function RunMonitor() {
  const navigate = useNavigate();
  const { id: projectId } = useParams();
  const [params] = useSearchParams();
  const requestedId = params.get('attempt');
  const basePath = `/projects/${projectId}/runs`;
  const [expandedRunId, setExpandedRunId] = useState<string | null>(null);
  const [processedQcFilter, setProcessedQcFilter] = useState<'all' | 'pass' | 'fail'>('all');
  const liveAttempt = useStore(selectCurrentAttempt);
  const history = useStore((s) => s.executionHistory);
  const historyError = useStore((s) => s.executionHistoryError);
  const refreshHistory = useStore((s) => s.refreshExecutionHistory);
  const importStatus = useStore(selectImportStatus);
  const progressEvents = useStore(selectProgressEvents);
  const loading = useStore((s) => s.loading);
  const loadingProjectHistory = useStore((s) => s.loadingProjectHistory);
  const dryRun = useStore((s) => s.dryRun);
  const dryRunResult = useStore((s) => s.dryRunResult);
  // History is a read-only view. Never replace the job that Execute and Cancel control.
  const currentAttempt = requestedId !== null
    ? history.find((attempt) => attempt.attempt_id === requestedId) ?? null
    : dryRunResult ? null : liveAttempt;
  const historical = requestedId !== null && requestedId !== liveAttempt?.attempt_id;
  const executeInfo = currentAttempt?.result;
  const plan = requestedId === null ? dryRunResult : null;
  const runs: Run[] = plan?.planned_runs ?? executeInfo?.runs ?? [];
  const flow = useStore((s) => s.flow);
  const project = useStore((s) => s.project);
  const processedHb = currentAttempt?.result
    ? runs.some((run) => run.artifacts?.some((file) => file.type === 'processed_hb_derivative'))
    : !historical && (flow.data_semantics as Record<string, unknown> | undefined)?.branch === 'vendor_processed_hb';
  const processedSummary = (plan?.summary?.processed_hb || plan?.summary || {}) as Record<string, unknown>;
  const execute = useStore((s) => s.execute);
  const cancelExecution = useStore((s) => s.cancelExecution);
  const fork = useStore((s) => s.fork);
  const projectStatus = useStore(useShallow(selectProjectStatus));
  const quarantinedAtoms = Array.from(new Set([
    ...(importStatus?.quarantined_atoms ?? []),
    ...projectStatus.quarantinedAtoms,
  ]));
  const quarantined = quarantinedAtoms.length > 0;

  const { data: qcResults } = useProjectResults(
    processedHb && !plan && runs.length > 0 ? project?.id : undefined, 'qc', `${runs.length}:${currentAttempt?.completed_at ?? ''}`,
    currentAttempt?.attempt_id,
  );
  const processedQcRows = resultRows<ProcessedQcRow>(qcResults, 'residual_qc.csv', 'design_matrix_manifest.csv');
  const displayedProcessedQcRows = processedQcRows.filter((row) => {
    if (processedQcFilter === 'pass') return (row.qc_status || 'pass') === 'pass';
    if (processedQcFilter === 'fail') return row.qc_status === 'fail' || Boolean(row.reason_code);
    return true;
  });

  const handleFork = async () => {
    const newProject = await fork();
    if (newProject) navigate(`/projects/${newProject.id}/flow`);
  };

  const { hasFatalRisk, runBlocker } = projectStatus;
  const canPlanRun = !runBlocker;
  const completed = runs.filter((run) => run.status === 'completed').length;
  const failed = runs.filter((run) => run.status === 'failed').length;
  const artifacts = runs.reduce(
    (count, run) => count + (run.artifacts?.filter((artifact) => artifact.path).length || 0),
    0
  );
  const latestEvents = currentAttempt && !historical
    ? progressEvents.filter((event) => event.attempt_id === currentAttempt.attempt_id).slice(-8) : [];
  const attemptLabel = currentAttempt && attemptStatus(currentAttempt);
  const guidedAttempt = currentAttempt?.submission_scope?.startsWith('formal:');
  const sharedPaths = historical && Boolean(currentAttempt && !hasScopedOutputs(currentAttempt));
  const attemptActive = isExecutionActive(currentAttempt);
  const start = (action: () => Promise<void>) => {
    if (requestedId !== null) navigate(basePath, { replace: true });
    setExpandedRunId(null);
    void action();
  };

  if (loadingProjectHistory || project?.id !== projectId) {
    return (
      <div className="page run-monitor work-page">
        <section className="page-header"><h2>Run Monitor</h2></section>
        <p role="status">Loading saved runs…</p>
      </div>
    );
  }

  return (
    <div className="page run-monitor work-page" role="region" aria-labelledby="run-monitor-title" tabIndex={0}
      onKeyDown={(event) => {
        if (event.target !== event.currentTarget || !['Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        event.currentTarget.scrollTop = event.key === 'Home' ? 0 : event.currentTarget.scrollHeight;
      }}>
      <section className="page-header">
        <div>
          <span className="page-kicker">Execution</span>
          <h2 id="run-monitor-title">Run Monitor</h2>
        </div>
        <div className="page-actions">
          {requestedId !== null && <Link className="ghost-button" to={basePath}>
            {dryRunResult ? 'Back to dry run' : 'Back to latest'}
          </Link>}
          {project && currentAttempt && hasSavedResults(currentAttempt) && (
            <Link className="ghost-button" to={runResultsPath(project.id, currentAttempt.attempt_id)}>
              View results
            </Link>
          )}
          <button
            className="ghost-button"
            onClick={() => start(dryRun)}
            disabled={loading || !canPlanRun}
            type="button"
            title={runBlocker || 'List planned runs without executing them'}
          >
            <CopyCheck size={16} />
            <span>Preview run plan</span>
          </button>
          <button
            className="primary-button"
            onClick={() => start(execute)}
            disabled={loading || !canPlanRun}
            type="button"
            title={runBlocker || 'Run analysis'}
          >
            <Play size={16} />
            <span>Run analysis</span>
          </button>
          {attemptActive && currentAttempt && !historical && (
            <button className="ghost-button" onClick={cancelExecution} disabled={currentAttempt.status === 'cancelling'} type="button">
              <XCircle size={16} />
              <span>{currentAttempt.status === 'cancelling' ? 'Cancelling…' : 'Cancel'}</span>
            </button>
          )}
          {importStatus?.imported && importStatus.read_only && (
            <button className="ghost-button" onClick={handleFork} disabled={loading} type="button">
              <GitFork size={16} />
              <span>Create editable copy</span>
            </button>
          )}
        </div>
      </section>

      {requestedId !== null && !currentAttempt && (
        <p className="notice-panel warning" role="alert">This attempt is unavailable in this project. Choose an entry in Execution History.</p>
      )}
      {sharedPaths && executeInfo && (
        <p className="notice-panel warning" role="status">Legacy execution. Original file paths may have been reused. Results requires a verified copy of this run.</p>
      )}
      {currentAttempt?.error && <p className="notice-panel warning" role="alert">{currentAttempt.error}</p>}
      {Boolean(executeInfo?.failed) && (
        <section className="notice-panel warning" role="status">
          <AlertTriangle size={18} />
          <div>
            <strong>{executeInfo?.failed} of {countLabel(executeInfo?.total_runs ?? 0, 'recording')} failed</strong>
            <span>Expand a failed recording below to see the failing step and its error.</span>
          </div>
        </section>
      )}

      {runBlocker && !attemptActive && <p className="muted" role="status">{runBlocker}</p>}
      {(importStatus?.imported || quarantined) && (
        <section className="notice-panel warning">
          <AlertTriangle size={18} />
          <div>
            <strong>{importStatus?.imported ? 'Imported package' : 'Local Atom review required'}</strong>
            <span>{importStatus?.imported
              ? (importStatus.read_only ? 'Read-only package. Create an editable copy before editing.' : 'Editable imported project.')
              : 'Review each local Atom definition and capability manifest before execution.'}</span>
          </div>
          {quarantinedAtoms.length > 0 && (
            <div className="quarantine-actions">
              {quarantinedAtoms.map((atomId) => (
                <TrustAtomButton key={atomId} atomId={atomId} showId />
              ))}
            </div>
          )}
        </section>
      )}

      {processedHb && (
        <section className="notice-panel warning processed-hb-monitor">
          <AlertTriangle size={18} />
          <div>
            <strong>Experimental vendor-processed Hb</strong>
            <span>Absolute units are unverified. Monitor requested/effective solver, AR and IRLS convergence, design rank, and covariance status for every channel/chromophore.</span>
            {Object.keys(processedSummary).length > 0 && (
              <ProcessedDryRunSummary summary={processedSummary} />
            )}
            {processedQcRows.length > 0 && (
              <div className="processed-hb-details">
                <div className="processed-hb-filter-row">
                  <label htmlFor="processed-qc-filter">QC status</label>
                  <SelectMenu
                    id="processed-qc-filter"
                    aria-label="QC status"
                    value={processedQcFilter}
                    onChange={(value) => setProcessedQcFilter(value as typeof processedQcFilter)}
                    options={[{ value: 'all', label: 'All' }, { value: 'pass', label: 'Pass' }, { value: 'fail', label: 'Fail' }]}
                  />
                </div>
                <div className="metadata-table-scroll">
                  <table className="runs-table processed-qc-table">
                    <thead><tr><th>Record / model</th><th>Series</th><th>Solver</th><th>AR(1)</th><th>IRLS</th><th>Design</th><th>Covariance</th><th>QC</th></tr></thead>
                    <tbody>{displayedProcessedQcRows.map((row, index) => (
                      <tr key={`${row.fnirs_record_id}-${row.model_id}-${row.channel}-${row.chromophore}-${index}`}>
                        <td><strong>{row.fnirs_record_id || '-'}</strong><span className="muted-cell">{row.model_id || '-'}</span></td>
                        <td>{[row.channel, row.chromophore].filter(Boolean).join(' / ') || 'model'}</td>
                        <td>{row.solver_requested ? `${row.solver_requested} → ${row.solver_effective}` : '-'}</td>
                        <td>{row.ar1_rho ? `ρ ${row.ar1_rho}; ${row.ar_iterations || 0} iter; ${row.ar_converged}` : '-'}</td>
                        <td>{row.irls_iterations ? `${row.irls_iterations} iter; ${row.irls_converged}; low ${row.low_weight_fraction}` : '-'}</td>
                        <td>{row.rank ? `rank ${row.rank}; κ ${row.condition_number}; df ${row.residual_df}` : '-'}</td>
                        <td>{row.covariance_status || '-'}</td>
                        <td><span className={`status-chip ${row.qc_status || (row.reason_code ? 'failed' : 'completed')}`}>{row.qc_status || (row.reason_code ? 'fail' : 'pass')}</span>{row.reason_code && <span className="muted-cell">{row.reason_code}</span>}</td>
                      </tr>
                    ))}</tbody>
                  </table>
                </div>
              </div>
            )}
          </div>
        </section>
      )}

      <section className="metrics-grid">
        <Metric icon={Boxes} label="Runs" value={runs.length} />
        <Metric icon={CheckCircle2} label="Completed" value={completed} />
        <Metric icon={XCircle} label="Failed" value={failed} />
        <Metric icon={FileJson} label="Artifacts" value={artifacts} />
      </section>

      <section className="run-grid">
        <div className="run-table-panel">
          <div className="panel-heading">
            <h3>Runs</h3>
            {currentAttempt
              ? <span>{guidedAttempt ? 'Guided analysis run' : 'Attempt'} {currentAttempt.attempt_id} · {attemptLabel}</span>
              : plan && <span>Dry run · planned recordings</span>}
          </div>
          {runs.length > 0 ? (
            <table className="runs-table">
              <thead>
                <tr>
                  <th>Status</th>
                  <th>Run</th>
                  <th>Atoms</th>
                  <th>Artifacts</th>
                  <th>Started</th>
                  <th>Completed</th>
                </tr>
              </thead>
              <tbody>
                {runs.map((run, index) => {
                  const Icon = statusIcons[run.status] || Clock3;
                  const derivativeCount = run.artifacts?.filter((artifact) => artifact.path).length || 0;
                  const skippedAtoms = run.atom_results?.filter((atom) => atom.status === 'skipped').length || 0;
                  const executedAtoms = (run.atom_results?.length ?? 0) - skippedAtoms;
                  const runKey = run.run_id || `${run.subject || 'run'}-${run.session || 'session'}-${run.run || index}`;
                  const expansionKey = JSON.stringify([currentAttempt?.attempt_id, runKey]);
                  const isExpanded = expandedRunId === expansionKey;
                  return (
                    <Fragment key={runKey}>
                      <tr>
                        <td>
                          <span className={`status-chip ${run.status}`}>
                            <Icon size={14} />
                            {run.status}
                          </span>
                        </td>
                        <td>
                          <strong>{run.run_id}</strong>
                          <span className="muted-cell">{[run.subject, run.session, run.run].filter(Boolean).join(' / ')}</span>
                        </td>
                        <td>
                          {run.atom_results && run.atom_results.length > 0 ? (
                            <button
                              className="ghost-button compact atom-count-toggle"
                              onClick={() => setExpandedRunId(isExpanded ? null : expansionKey)}
                              aria-expanded={isExpanded}
                              aria-label={`Show atom details for ${run.run_id || runKey}`}
                              type="button"
                              title="Show atom outputs and derivative locations"
                            >
                              {isExpanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                              {executedAtoms > 0 && <span>
                                {run.atom_results.filter((atom) => atom.status === 'completed').length}/{executedAtoms} completed
                              </span>}
                              {skippedAtoms > 0 && <span className="atom-count-note">{skippedAtoms} skipped</span>}
                            </button>
                          ) : '-'}
                        </td>
                        <td>{derivativeCount || '-'}</td>
                        <td>{run.started_at ? new Date(run.started_at).toLocaleTimeString() : '-'}</td>
                        <td>{run.completed_at ? new Date(run.completed_at).toLocaleTimeString() : '-'}</td>
                      </tr>
                      {isExpanded && run.atom_results && (
                        <tr className="atom-results-row">
                          <td colSpan={6}>
                            <div className="atom-results-list">
                              <h4>Atom execution order</h4>
                              {atomExecutionRows(run.atom_results).map(({ atom, step }) => (
                                <AtomResultDetails
                                  key={atom.atom_id}
                                  atom={atom}
                                  step={step}
                                  sharedPaths={sharedPaths}
                                  archived={Boolean(executeInfo?.run_archive_sha256)}
                                  hasLegacyUnassignedFiles={Boolean(
                                    run.artifacts?.some((artifact) => artifact.path && !artifact.atom_id)
                                  )}
                                />
                              ))}
                            </div>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          ) : (
            <div className="empty-state compact">
              <div className="run-empty-guide">
                {attemptActive ? (
                  <p role="status">Preparing recording results for this run…</p>
                ) : currentAttempt || requestedId !== null ? (
                  <p>No recording results were saved for this attempt.</p>
                ) : (
                  <>
                    <strong>No runs yet.</strong>
                    <span>{canPlanRun ? 'Select Preview run plan to see which recordings would run.' : 'Complete the readiness checks before planning execution.'}</span>
                    <div className="readiness-checklist compact-list">
                      <CheckItem done={projectStatus.compiled} label="Compiled plan" />
                      <CheckItem done={projectStatus.dataDiscovered} label="Bound data" />
                      <CheckItem done={!hasFatalRisk} label="No fatal validation risks" />
                      <CheckItem done={!quarantined} label="No quarantined atoms" />
                    </div>
                  </>
                )}
              </div>
            </div>
          )}
        </div>

        <aside className="run-side-panel">
          <ExecutionHistory history={history} error={historyError} refresh={refreshHistory}
            selectedId={currentAttempt?.attempt_id} basePath={basePath} busy={loading} planned={Boolean(dryRunResult)} />
          {executeInfo && (
            <div className="summary-block">
              <h3>Execution Summary</h3>
              <dl>
                <div><dt>Successful</dt><dd>{executeInfo.successful}</dd></div>
                <div><dt>Failed</dt><dd>{executeInfo.failed}</dd></div>
                <div><dt>Failures</dt><dd>{executeInfo.failure_ids?.length ? executeInfo.failure_ids.join(', ') : 'None'}</dd></div>
              </dl>
            </div>
          )}

          <div className="summary-block">
            <h3>{attemptActive || latestEvents.length ? 'Progress stream' : executeInfo ? 'Saved run details' : 'Run progress'}</h3>
            {latestEvents.length > 0 ? (
              <div className="event-list">
                {latestEvents.map((event, index) => (
                  <div key={`${event.type}-${index}`} className="event-item">
                    <span className="event-dot" />
                    <div>
                      <strong>{event.type === 'atom_completed' && event.status
                        ? `atom ${event.status}` : event.type.replace(/_/g, ' ')}</strong>
                      {event.run_id != null && <span>{String(event.run_id)}</span>}
                      {event.atom_id !== undefined && event.atom_id !== null ? <span>{String(event.atom_id)}</span> : null}
                      {event.successful !== undefined && <span>{String(event.successful)} successful / {String(event.failed)} failed</span>}
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <p className="muted">{executeInfo ? 'Expand a recording to inspect its saved steps and outputs.' : 'Live events appear here during execution.'}</p>
            )}
          </div>
        </aside>
      </section>
    </div>
  );
}

function ProcessedDryRunSummary({ summary }: { summary: Record<string, unknown> }) {
  const counts = (summary.counts || {}) as Record<string, number>;
  const estimands = (summary.estimands || {}) as Record<string, { eligible_record_pairs?: number }>;
  return (
    <div className="processed-hb-details">
      <div className="metrics-grid compact-metrics">
        <Metric icon={Boxes} label="Frozen total" value={counts.total || 0} />
        <Metric icon={CheckCircle2} label="Eligible" value={counts.eligible || 0} />
        <Metric icon={XCircle} label="Missing" value={counts.missing || 0} />
      </div>
      <div className="metadata-table-scroll">
        <table className="runs-table"><thead><tr><th>Model</th><th>Eligible record pairs</th></tr></thead>
          <tbody>{Object.entries(estimands).map(([model, value]) => <tr key={model}><td>{model}</td><td>{value.eligible_record_pairs ?? 0}</td></tr>)}</tbody>
        </table>
      </div>
    </div>
  );
}

function CheckItem({ done, label }: { done: boolean; label: string }) {
  return <div className={`check-item ${done ? 'done' : ''}`}>{done ? '✓' : '○'} {label}</div>;
}

function AtomResultDetails({
  atom,
  step,
  sharedPaths,
  archived,
  hasLegacyUnassignedFiles,
}: {
  atom: AtomExecutionSummary;
  step: number | null;
  sharedPaths: boolean;
  archived: boolean;
  hasLegacyUnassignedFiles: boolean;
}) {
  const derivativeFiles = (atom.artifacts || []).filter((artifact) => artifact.path);
  const outputType = atomOutputSummary(atom.output_handles);
  const emptyMessage = hasLegacyUnassignedFiles
    ? 'This older attempt has run-level files but no Atom association; rerun it to create the mapping.'
    : atom.status === 'skipped'
    ? 'No derivative file: this atom was skipped.'
    : atom.status === 'failed'
      ? 'No derivative file was produced before failure.'
      : outputType
        ? 'In-memory result only; no derivative file was generated.'
        : 'This atom did not generate a derivative file.';

  return (
    <div className="atom-result-card">
      <div className="atom-result-heading">
        {step !== null && <strong className="execution-step">Step {step}</strong>}
        <span className="atom-node-id">Node ID <code>{atom.atom_id}</code></span>
        <span className={`status-chip ${atom.status}`}>{atom.status}</span>
        {outputType && <span className="atom-output-type">Output: {outputType}</span>}
      </div>
      {derivativeFiles.length > 0 ? (
        <div className="derivative-location-list">
          {derivativeFiles.map((artifact) => (
            <div className="derivative-location" key={`${artifact.artifact_id}-${artifact.path}`}>
              <div>
                <span>
                  {artifact.type || 'Derivative file'}
                  {sharedPaths ? ' · recorded path' : archived ? ' · see run archive' : artifact.exists === false ? ' · missing' : ''}
                </span>
                {artifact.relative_path && <code>{artifact.relative_path}</code>}
                <code title="Portable project URI">{artifact.uri || artifact.path}</code>
                {!sharedPaths && artifact.resolved_path && <code title="Resolved local path">{artifact.resolved_path}</code>}
              </div>
              {!sharedPaths && <CopyPathButton path={artifact.uri || artifact.path} />}
            </div>
          ))}
        </div>
      ) : (
        <p className="atom-no-derivative">{emptyMessage}</p>
      )}
      {atom.error && <p className="atom-result-error">{atom.error}</p>}
      {!atom.error && atom.warnings?.length > 0 && (
        <p className="atom-result-warning">{atom.warnings.join(' ')}</p>
      )}
    </div>
  );
}

function Metric({ icon: Icon, label, value }: { icon: typeof Boxes; label: string; value: number }) {
  return (
    <div className="metric">
      <Icon size={18} />
      <span className="metric-value">{value}</span>
      <span className="metric-label">{label}</span>
    </div>
  );
}
