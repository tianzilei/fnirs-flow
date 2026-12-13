import { useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import {
  Boxes, CheckCircle2, FileJson, FlaskConical,
  BarChart3, XCircle
} from 'lucide-react';
import { CopyPathButton } from '../components/CopyPathButton';
import { useStore } from '../store';
import type { Run } from '../store/types';
import { hasSavedResults, hasScopedOutputs, isSuccessfulRun, selectCurrentAttempt } from '../features/execution/store';
import { ExecutionTime } from '../features/execution/ExecutionTime';
import { atomExecutionRows, atomOutputSummary } from '../features/execution/atomOrder';
import { selectImportStatus } from '../features/packages/store';
import { selectProject } from '../features/project/store';
import { getExecutionAttempt, isExecutionActive, type ArtifactSummary, type ProjectResults } from '../api/client';
import { useProjectResults } from '../features/results/useProjectResults';
import { QcChannelDetails } from '../features/results/QcChannelDetails';
import { ResultValue } from '../features/results/ResultValue';
import { isResultMetric } from '../features/results/resultFormat';
import { sanitizeSvg } from '../utils/sanitizeSvg';
import { useAsyncResource } from '../utils/useAsyncResource';

interface LocatedArtifact extends ArtifactSummary {
  run_id?: string;
}

const RESULT_TABS = [
  { id: 'artifacts', label: 'Artifacts', icon: FileJson },
  { id: 'qc', label: 'QC Results', icon: BarChart3 },
  { id: 'channel', label: 'Channel', icon: BarChart3 },
  { id: 'roi', label: 'ROI', icon: BarChart3 },
  { id: 'group', label: 'Group', icon: BarChart3 },
] as const;

type ResultTab = typeof RESULT_TABS[number]['id'];
const RESULT_PAGE_SIZE = 100;

export function ResultsWorkspace() {
  const [params] = useSearchParams();
  const requestedRun = params.get('run_id');
  const { id: projectId } = useParams();
  const currentAttempt = useStore(selectCurrentAttempt);
  const historyError = useStore((state) => state.executionHistoryError);
  const selectedProject = useStore(selectProject);
  const loadingProjectHistory = useStore((state) => state.loadingProjectHistory);
  const project = selectedProject?.id === projectId ? selectedProject : null;
  const loadingHistory = !project || loadingProjectHistory;
  const loadRun = useMemo(() => {
    if (!projectId || !requestedRun) return null;
    return (signal: AbortSignal) => getExecutionAttempt(projectId, requestedRun, signal);
  }, [projectId, requestedRun]);
  const { data: requestedAttempt, loading: loadingRun, error: runError } = useAsyncResource(loadRun);
  const importStatus = useStore(selectImportStatus);
  const latest = project && !importStatus?.read_only && currentAttempt?.project_id === project.id ? currentAttempt : null;
  const attempt = requestedRun ? requestedAttempt : latest;
  const unavailableRun = Boolean(requestedRun && !loadingRun && !runError && (
    !hasSavedResults(attempt) || attempt?.attempt_id !== requestedRun || attempt?.project_id !== projectId
  ));
  const showingAttempt = unavailableRun ? null : attempt;
  const guided = showingAttempt?.submission_scope?.startsWith('formal:');
  // A link with run_id may point at the newest execution, too.
  const knownLatest = loadingHistory || historyError ? null : latest;
  const historical = knownLatest && showingAttempt && showingAttempt.attempt_id !== knownLatest.attempt_id;
  const runs: Run[] = showingAttempt?.result?.runs ?? [];
  const resultAvailable = Boolean(showingAttempt?.result);
  const importedResults = !requestedRun && !loadingHistory && !latest && importStatus?.imported;
  const importedExecution = importedResults ? importStatus?.execution : null;
  const flow = useStore((state) => state.flow);
  const processedHb = showingAttempt
    ? runs.some((run) => run.artifacts?.some((file) => file.type === 'processed_hb_derivative'))
    : (flow.data_semantics as Record<string, unknown> | undefined)?.branch === 'vendor_processed_hb';
  const legacyPaths = Boolean(requestedRun && showingAttempt && !hasScopedOutputs(showingAttempt));
  const [selectedTab, setSelectedTab] = useState<ResultTab>(requestedRun || importStatus?.execution ? 'channel' : 'artifacts');
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const { data: backendResults, loading: resultsLoading, error: resultsError } = useProjectResults(
    resultAvailable || importedResults ? project?.id : undefined,
    selectedTab === 'artifacts' ? null : selectedTab, showingAttempt?.completed_at,
    showingAttempt?.attempt_id,
  );

  const allArtifacts: LocatedArtifact[] = runs.flatMap((run) =>
    (run.artifacts || []).filter((artifact) => artifact.path).map((a) => ({ ...a, run_id: run.run_id }))
  );
  const atomRows = runs.flatMap((run) =>
    atomExecutionRows(run.atom_results ?? []).map(({ atom, step }) => ({
      run_id: run.run_id,
      atom,
      step,
      hasLegacyUnassignedFiles: Boolean(
        run.artifacts?.some((artifact) => artifact.path && !artifact.atom_id)
      ),
    }))
  );

  const completedRuns = runs.filter((r) => r.status === 'completed');
  const failedRuns = runs.filter((r) => r.status === 'failed');

  const handleTabKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    let nextIndex: number | null = null;
    if (event.key === 'ArrowRight') nextIndex = (index + 1) % RESULT_TABS.length;
    if (event.key === 'ArrowLeft') nextIndex = (index - 1 + RESULT_TABS.length) % RESULT_TABS.length;
    if (event.key === 'Home') nextIndex = 0;
    if (event.key === 'End') nextIndex = RESULT_TABS.length - 1;
    if (nextIndex === null) return;
    event.preventDefault();
    const nextTab = RESULT_TABS[nextIndex].id;
    setSelectedTab(nextTab);
    tabRefs.current[nextIndex]?.focus();
  };

  return (
    <div className="page results-workspace work-page">
      <section className="page-header">
        <div>
          <span className="page-kicker">Results</span>
          <div className="results-heading">
            <h2>Results Workspace</h2>
            {showingAttempt && (
              <div className="results-execution" aria-live="polite" aria-atomic="true">
                {knownLatest && <strong className={historical ? 'historical' : 'latest'}>
                  {historical ? 'Historical' : 'Latest'}
                </strong>}
                <ExecutionTime createdAt={showingAttempt.created_at} />
              </div>
            )}
          </div>
          {showingAttempt && <p className="results-execution-id">
            <span>{guided ? 'Guided analysis run' : 'Execution attempt'} · <code>{showingAttempt.attempt_id}</code></span>
            {showingAttempt.snapshot_id && <span>Snapshot · <code>{showingAttempt.snapshot_id}</code></span>}
          </p>}
          {importedExecution && <p className="results-execution-id">
            <span>Imported execution · <code>{importedExecution.run_id}</code></span>
            {importedExecution.snapshot_id && <span>Snapshot · <code>{importedExecution.snapshot_id}</code></span>}
          </p>}
        </div>
        {requestedRun && <div className="page-actions">
          {knownLatest && requestedRun !== knownLatest.attempt_id && (
            <Link className="ghost-button" to={`/projects/${projectId}/results`}>Back to latest</Link>
          )}
          <Link className="ghost-button" to={`/projects/${projectId}/runs?attempt=${encodeURIComponent(requestedRun)}`}>
            Back to run
          </Link>
        </div>}
      </section>

      {loadingRun && <p role="status">Loading the selected run…</p>}
      {runError && <p role="alert">{runError}</p>}
      {unavailableRun && <p role="alert">No saved results are available for this execution.</p>}
      {!requestedRun && !resultAvailable && loadingHistory && <p role="status">Loading saved runs…</p>}
      {!requestedRun && !loadingHistory && historyError && <p role="alert">Could not verify the latest execution. {historyError}</p>}
      {!requestedRun && !resultAvailable && !importedExecution && !loadingHistory && !historyError && (
        <div className="empty-state">
          <FlaskConical size={48} />
          <p>
            {latest
              ? isExecutionActive(latest)
                ? 'The latest execution is in progress. Results will appear here when it finishes.'
                : 'No results were saved for the latest execution.'
              : importedResults
                ? 'Choose a result tab to check for saved results in this package.'
                : 'No execution results yet. Run the analysis first to see results here.'}
          </p>
          {latest && <Link to={`/projects/${projectId}/runs`}>Execution History</Link>}
        </div>
      )}

      {resultAvailable && (
          <section className="metrics-grid">
            <div className="metric">
              <Boxes size={18} />
              <span className="metric-value">{runs.length}</span>
              <span className="metric-label">Runs</span>
            </div>
            <div className="metric">
              <CheckCircle2 size={18} />
              <span className="metric-value">{completedRuns.length}</span>
              <span className="metric-label">Completed</span>
            </div>
            <div className="metric">
              <XCircle size={18} />
              <span className="metric-value">{failedRuns.length}</span>
              <span className="metric-label">Failed</span>
            </div>
            <div className="metric">
              <FileJson size={18} />
              <span className="metric-value">{allArtifacts.length}</span>
              <span className="metric-label">Artifacts</span>
            </div>
          </section>
      )}

      {project && (resultAvailable || importedResults) && (
          <section className="results-tabs">
            <div className="results-toolbar">
              <div className="tab-bar" role="tablist" aria-label="Result views">
                {RESULT_TABS.map((tab, index) => {
                  const Icon = tab.icon;
                  const selected = selectedTab === tab.id;
                  return (
                    <button
                      key={tab.id}
                      ref={(element) => { tabRefs.current[index] = element; }}
                      id={`results-tab-${tab.id}`}
                      role="tab"
                      aria-selected={selected}
                      aria-controls={`results-panel-${tab.id}`}
                      tabIndex={selected ? 0 : -1}
                      type="button"
                      className="tab"
                      onClick={() => setSelectedTab(tab.id)}
                      onKeyDown={(event) => handleTabKeyDown(event, index)}
                    >
                      <Icon size={14} aria-hidden="true" /> {tab.label}
                    </button>
                  );
                })}
              </div>
              {showingAttempt && isSuccessfulRun(showingAttempt) && (
                <Link className="ghost-button" to={`/projects/${projectId}/package?run_id=${encodeURIComponent(showingAttempt.attempt_id)}`}>
                  Export this run
                </Link>
              )}
            </div>

            <ResultPanels selected={selectedTab}>
              {selectedTab === 'artifacts' && importedExecution && (
                <section className="artifacts-panel">
                  <h3>Imported run record</h3>
                  <p>{importedExecution.record_ids.length} recordings in this execution</p>
                  <ul className="text-list">
                    {importedExecution.record_ids.map(id => <li key={id}><code>{id}</code></li>)}
                  </ul>
                </section>
              )}
              {selectedTab === 'artifacts' && !importedExecution && (
                <div className="artifacts-panel">
                  <div className="results-section-heading">
                    <h3>Atom derivative locations</h3>
                    <span>Steps follow the recorded execution order for each run. Skipped atoms appear last.</span>
                  </div>
                  {atomRows.length > 0 ? (
                    <ResultsTable label="Atom derivative locations table" className="atom-output-table">
                      <thead>
                        <tr>
                          <th>Run</th>
                          <th>Step / Node ID</th>
                          <th>Status</th>
                          <th>Output</th>
                          <th>Derivative location and actions</th>
                        </tr>
                      </thead>
                      <tbody>
                        {atomRows.map(({ run_id, atom, step, hasLegacyUnassignedFiles }) => {
                          const files = (atom.artifacts || []).filter((artifact) => artifact.path);
                          const outputType = atomOutputSummary(atom.output_handles);
                          return (
                            <tr key={`${run_id}-${atom.atom_id}`}>
                              <td>{run_id}</td>
                              <td>
                                {step !== null && <strong className="execution-step">Step {step}</strong>}
                                <code className="muted-cell">{atom.atom_id}</code>
                              </td>
                              <td><span className={`status-chip ${atom.status}`}>{atom.status}</span></td>
                              <td>{outputType || '-'}</td>
                              <td>
                                {files.length > 0 ? (
                                  <div className="table-location-list">
                                    {files.map((artifact) => (
                                      <div key={`${artifact.artifact_id}-${artifact.path}`}>
                                        <ArtifactPaths artifact={artifact} legacy={legacyPaths} />
                                        {!legacyPaths && <CopyPathButton path={artifact.uri || artifact.path} />}
                                      </div>
                                    ))}
                                  </div>
                                ) : (
                                  <span className="no-file-label">
                                    {hasLegacyUnassignedFiles
                                      ? 'Legacy attempt · rerun to map files to Atoms'
                                      : atom.status === 'skipped'
                                      ? 'Skipped · no derivative file'
                                      : atom.status === 'failed'
                                        ? 'Failed · no derivative file'
                                        : outputType
                                          ? 'In-memory result only'
                                          : 'No derivative file generated'}
                                  </span>
                                )}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </ResultsTable>
                  ) : (
                    <div className="empty-state compact"><p>No atom results available yet.</p></div>
                  )}

                  <div className="results-section-heading artifact-index-heading">
                    <h3>Derivative file index</h3>
                    <span>Open Full paths to see the portable project URI and the server path when available.</span>
                  </div>
                  {allArtifacts.length > 0 ? (
                    <ResultsTable label="Derivative file index table" className="artifact-index-table">
                      <thead>
                        <tr>
                          <th>Type</th>
                          <th>Path</th>
                          <th>Integrity SHA-256</th>
                          <th>Run</th>
                          <th>Atom</th>
                          <th>Actions</th>
                        </tr>
                      </thead>
                      <tbody>
                        {allArtifacts.map((artifact, i) => (
                          <tr key={i}>
                            <td>
                              <span className="artifact-type-badge">{artifact.type}</span>
                            </td>
                            <td>
                              <ArtifactPaths artifact={artifact} legacy={legacyPaths} />
                            </td>
                            <td>
                              {artifact.checksum && (
                                <details className="artifact-checksum">
                                  <summary><code>{artifact.checksum.slice(0, 12)}…</code></summary>
                                  <code>{artifact.checksum}</code>
                                </details>
                              )}
                            </td>
                            <td>{artifact.run_id || '-'}</td>
                            <td>{artifact.atom_id || artifact.step_id || '-'}</td>
                            <td>
                              {!legacyPaths && <CopyPathButton path={artifact.uri || artifact.path} />}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </ResultsTable>
                  ) : (
                    <div className="empty-state compact">
                      <p>No artifacts generated yet.</p>
                    </div>
                  )}
                </div>
              )}

              {selectedTab === 'qc' && (
                <ResultDataPanel title="QC Results" result={backendResults} loading={resultsLoading} error={resultsError} />
              )}

              {selectedTab === 'channel' && (
                <ResultDataPanel title="Channel Results" result={backendResults} loading={resultsLoading} error={resultsError} />
              )}

              {selectedTab === 'roi' && (
                processedHb
                  ? <div className="empty-state compact">
                    <p>Region of interest (ROI) unavailable: no versioned, hashed channel-to-ROI mapping is bound. No MNI atlas was selected automatically.</p>
                    <Link className="ghost-button compact" to={`/projects/${projectId}/flow`}>Open Flow</Link>
                  </div>
                  : <ResultDataPanel title="ROI Results" result={backendResults} loading={resultsLoading} error={resultsError}
                    emptyAction={<Link className="ghost-button compact" to={`/projects/${projectId}/flow`}>Open Flow</Link>} />
              )}

              {selectedTab === 'group' && (
                <ResultDataPanel title="Group Summary" result={backendResults} loading={resultsLoading} error={resultsError} />
              )}
            </ResultPanels>
          </section>
      )}
    </div>
  );
}

function ResultPanels({ selected, children }: { selected: ResultTab; children: ReactNode }) {
  return RESULT_TABS.map(({ id }) => (
    <div
      key={id}
      className="tab-content"
      id={`results-panel-${id}`}
      role="tabpanel"
      aria-labelledby={`results-tab-${id}`}
      hidden={id !== selected}
      tabIndex={id === selected ? 0 : -1}
    >
      {id === selected && children}
    </div>
  ));
}

function ArtifactPaths({ artifact, legacy }: { artifact: ArtifactSummary; legacy: boolean }) {
  const portable = artifact.uri || artifact.path;
  const visible = artifact.relative_path || portable;
  if (legacy) return <code className="artifact-relative-path">{visible} · recorded path only</code>;
  const showPortable = visible !== portable;
  const local = artifact.resolved_path;
  return (
    <div className="artifact-paths">
      <code className="artifact-relative-path">{visible}</code>
      {(showPortable || (local && local !== visible)) && (
        <details>
          <summary>Full paths</summary>
          {showPortable && <code title="Portable project URI">{portable}</code>}
          {local && local !== visible && <code title="Resolved server path">{local}</code>}
        </details>
      )}
    </div>
  );
}

function ResultsTable({ label, className = '', minWidth, children }: {
  label: string;
  className?: string;
  minWidth?: string;
  children: ReactNode;
}) {
  const tableRef = useRef<HTMLTableElement>(null);
  useLayoutEffect(() => {
    const table = tableRef.current;
    const head = table?.tHead;
    const workspace = table?.closest<HTMLElement>('.results-workspace');
    const toolbar = workspace?.querySelector<HTMLElement>('.results-toolbar');
    if (!table || !head || !workspace || !toolbar) return;
    const updateHeading = () => {
      const bounds = table.getBoundingClientRect();
      const height = head.offsetHeight;
      const offset = Math.max(0, Math.min(
        toolbar.getBoundingClientRect().bottom - bounds.top,
        bounds.height - height,
      ));
      head.style.setProperty('--result-heading-offset', `${offset}px`);
      table.style.setProperty('--result-heading-height', `${height}px`);
    };
    // The table owns horizontal overflow. Keep its original header in the same
    // columns and follow the outer workspace only on the vertical axis.
    const resize = new ResizeObserver(updateHeading);
    [workspace, toolbar, table, head].forEach((element) => resize.observe(element));
    workspace.addEventListener('scroll', updateHeading, { passive: true });
    updateHeading();
    return () => {
      resize.disconnect();
      workspace.removeEventListener('scroll', updateHeading);
    };
  }, []);

  const scrollWithArrow = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.target !== event.currentTarget || (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight')) return;
    const tableRegion = event.currentTarget;
    if (tableRegion.scrollWidth <= tableRegion.clientWidth) return;
    event.preventDefault();
    tableRegion.scrollBy({ left: event.key === 'ArrowLeft' ? -80 : 80 });
  };

  return (
    <div className="results-table-scroll" role="region" aria-label={label} tabIndex={0} onKeyDown={scrollWithArrow}>
      <table ref={tableRef} className={`artifacts-table ${className}`} style={{ minInlineSize: minWidth }}>
        {children}
      </table>
    </div>
  );
}

function resultColumns(kind: ProjectResults['kind'], rows: Record<string, unknown>[]) {
  const channelFields = kind === 'qc'
    ? ['sci_values', 'bad_channel_mask'].filter(field => rows.some(row => Array.isArray(row[field])))
    : [];
  const fields = Array.from(new Set(rows.flatMap(row => Object.keys(row))));
  const columns = fields
    .filter(field => !channelFields.includes(field) || rows.some(row => row[field] != null && !Array.isArray(row[field])))
    .map(field => {
      const metric = isResultMetric(field);
      const numeric = metric || rows.some(row => typeof row[field] === 'number');
      const compact = metric || (numeric && rows.every(row => String(row[field] ?? '').length <= 10));
      const numericWidth = compact ? Math.min(14, Math.max(8, field.length / 2 + 2)) : 14;
      return {
        key: `field-${field}`,
        label: field.replace(/^__/, ''),
        width: field === '__file' ? 18 : numeric ? numericWidth : 9,
        className: numeric ? 'result-number' : undefined,
        render: (row: Record<string, unknown>) => {
          const value = row[field];
          const metricName = field === 'value' && typeof row.metric === 'string' ? row.metric : field;
          if (channelFields.includes(field) && Array.isArray(value)) return null;
          return <ResultValue field={metricName} value={value} />;
        },
      };
    });
  if (channelFields.length) {
    columns.splice(1, 0, {
      key: 'channel-details', label: 'Channel QC', width: 11, className: undefined,
      render: row => <QcChannelDetails row={row} />,
    });
  }
  return columns;
}

function ResultDataPanel({
  title,
  result,
  loading,
  error,
  emptyAction,
}: {
  title: string;
  result: ProjectResults | null;
  loading: boolean;
  error: string;
  emptyAction?: ReactNode;
}) {
  const [page, setPage] = useState(0);
  const headingRef = useRef<HTMLHeadingElement>(null);
  useEffect(() => setPage(0), [result]);
  if (loading) return <div className="loading-state" role="status">Loading {title}…</div>;
  if (error) return <div className="error-message" role="alert">{error}</div>;
  if (!result || result.file_count === 0) {
    if (!result?.figures?.length) {
      const emptyCopy = title === 'ROI Results'
        ? 'No region of interest (ROI) results were saved for this run. ROI summaries require a channel-to-ROI mapping in the analysis plan.'
        : `No ${title.toLowerCase()} files available.`;
      return (
        <div className="artifacts-panel result-data-panel">
          <div className="results-section-heading">
            <h3>{title}</h3>
          </div>
          <div className="empty-state compact"><p>{emptyCopy}</p>{emptyAction}</div>
        </div>
      );
    }
  }
  const figures = result.figures || [];
  const rowsByFile = result.files.map((file) => {
    const data = (file.data ?? {}) as Record<string, unknown> | unknown[];
    const values = Array.isArray(data)
      ? data
      : Array.isArray((data as Record<string, unknown>).summaries)
        ? (data as Record<string, unknown>).summaries as unknown[]
        : [data];
    return values.map((value): Record<string, unknown> => ({
      __file: file.path,
      ...(value && typeof value === 'object' ? value as Record<string, unknown> : { value }),
    }));
  });
  const rowCountAvailable = rowsByFile.reduce((count, fileRows) => count + fileRows.length, 0);
  const rows = rowCountAvailable > RESULT_PAGE_SIZE
    ? [...rowsByFile.flatMap((fileRows) => fileRows.slice(0, 1)), ...rowsByFile.flatMap((fileRows) => fileRows.slice(1))]
    : rowsByFile.flat();
  const pageCount = Math.max(1, Math.ceil(rows.length / RESULT_PAGE_SIZE));
  const currentPage = Math.min(page, pageCount - 1);
  const pageStart = currentPage * RESULT_PAGE_SIZE;
  const pageRows = rows.slice(pageStart, pageStart + RESULT_PAGE_SIZE);
  const rowCount = pageCount > 1
    ? `Showing rows ${pageStart + 1}–${pageStart + pageRows.length} of ${rows.length}`
    : `${rows.length} ${rows.length === 1 ? 'row' : 'rows'}`;
  const columns = resultColumns(result.kind, rows);
  const tableWidth = columns.reduce((sum, column) => sum + column.width, 0);
  const changePage = (next: number) => {
    setPage(next);
    headingRef.current?.focus();
  };
  const pagination = pageCount > 1 && {
    currentPage, pageCount, changePage,
  };
  return (
    <div className="artifacts-panel result-data-panel">
      <div className="results-section-heading">
        <h3 ref={headingRef} tabIndex={pageCount > 1 ? -1 : undefined}>{title}</h3>
      </div>
      <div className="results-preview-header">
        <p className="muted">
          {result.file_count} {result.file_count === 1 ? 'file' : 'files'} · {rowCount}
          {figures.length > 0 && ` · ${figures.length} ${figures.length === 1 ? 'figure' : 'figures'}`}
          {(result.truncated || result.files.some((file) => file.rows_truncated)) && ' · source preview limited'}
        </p>
        {pagination && <ResultsPagination label={`${title} pages above table`} {...pagination} />}
      </div>
      {figures.length > 0 && (
        <div className="result-figures">
          {figures.map((figure) => (
            <figure key={figure.path}>
              <figcaption>{figure.path}</figcaption>
              <div className="result-svg-frame" dangerouslySetInnerHTML={{ __html: sanitizeSvg(figure.svg) }} />
            </figure>
          ))}
        </div>
      )}
      {rows.length > 0 && (
        <ResultsTable label={`${title} table`} minWidth={`${tableWidth}rem`}>
          <colgroup>{columns.map(({ key, width }) => <col key={key} style={{ width: `${width}rem` }} />)}</colgroup>
          <thead><tr>{columns.map((column) => (
            <th scope="col" key={column.key} className={column.className}>{column.label}</th>
          ))}</tr></thead>
          <tbody>
            {pageRows.map((row, index) => (
              <tr key={`${String(row.__file)}-${index}`}>
                {columns.map((column) => (
                  <td key={column.key} className={column.className}>{column.render(row)}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </ResultsTable>
      )}
      {pagination && <ResultsPagination label={`${title} pages`} {...pagination} />}
    </div>
  );
}

function ResultsPagination({ label, currentPage, pageCount, changePage }: {
  label: string;
  currentPage: number;
  pageCount: number;
  changePage: (page: number) => void;
}) {
  return (
    <nav className="results-pagination" aria-label={label}>
      <button type="button" className="ghost-button compact" disabled={currentPage === 0}
        onClick={() => changePage(currentPage - 1)}>Previous page</button>
      <span>Page {currentPage + 1} of {pageCount}</span>
      <button type="button" className="ghost-button compact" disabled={currentPage === pageCount - 1}
        onClick={() => changePage(currentPage + 1)}>Next page</button>
    </nav>
  );
}
