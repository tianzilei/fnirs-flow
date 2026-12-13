import { countLabel } from '../utils/wording';
import { useEffect, useMemo, useRef, useState } from 'react';
import { CheckCircle2, Download } from 'lucide-react';
import { useSearchParams } from 'react-router-dom';
import { useShallow } from 'zustand/react/shallow';
import { useStore } from '../store';
import {
  formatApiError, listExecutionAttempts, previewExport,
  type ConfirmedExport, type ExportPreview, type ExecutionJob,
} from '../api/client';
import { selectProjectStatus } from '../features/project/projectStatus';
import { hasSavedResults, isSuccessfulRun } from '../features/execution/store';
import { SelectMenu } from '../components/SelectMenu';
import { CopyPathButton } from '../components/CopyPathButton';
import { ExecutionTime } from '../features/execution/ExecutionTime';
import { ArchiveNotice, ExportReview, fileCount, PackageFiles } from '../features/packages/ExportReview';
import { useAsyncResource } from '../utils/useAsyncResource';
import { MethodsPanel } from '../features/packages/MethodsPanel';
import '../styles/packages.css';

function runLabel(run: ExecutionJob) {
  const type = run.submission_scope?.startsWith('formal:') ? 'Guided analysis' : 'Project run';
  const count = run.result?.total_runs;
  const finished = run.completed_at ? new Date(run.completed_at) : null;
  const time = finished && !Number.isNaN(finished.getTime()) ? finished.toLocaleString() : '';
  return [type, time, count != null ? countLabel(count, 'recording') : '', run.attempt_id].filter(Boolean).join(' · ');
}

export function ExportPackage() {
  const [params] = useSearchParams();
  const projectId = useStore(s => s.project?.id);
  const requestedRun = params.get('run_id') || '';
  return projectId ? (
    <ProjectExport key={`${projectId}/${requestedRun}`} projectId={projectId} requestedRun={requestedRun} />
  ) : null;
}

function ProjectExport({ projectId, requestedRun }: { projectId: string; requestedRun: string }) {
  const loading = useStore(s => s.loading);
  const exportPackage = useStore(s => s.exportPackage);
  const refreshStatus = useStore(s => s.refreshStatus);
  const { compiled } = useStore(useShallow(selectProjectStatus));
  const [selectedRun, setSelectedRun] = useState(requestedRun);
  const [review, setReview] = useState<ExportPreview | null>(null);
  const [receipt, setReceipt] = useState<ConfirmedExport | null>(null);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState('');
  const readOnly = useStore(s => s.importStatus?.read_only ?? false);
  const planLabel = readOnly ? 'Imported package' : 'Current project plan';
  const [reload, setReload] = useState(0);
  const submitting = useRef(false);
  const success = useRef<HTMLHeadingElement>(null);

  useEffect(() => { void refreshStatus(); }, [refreshStatus]);
  const loadRuns = useMemo(() => async () => (
    await listExecutionAttempts(projectId)
  ).filter(run => isSuccessfulRun(run) || hasSavedResults(run)), [projectId, reload]);
  const { data: runs, loading: loadingRuns, error: runsError } = useAsyncResource(loadRuns);
  const selected = runs?.find(run => run.attempt_id === selectedRun);
  const methodsOnly = Boolean(selected && !isSuccessfulRun(selected));
  const validScope = selectedRun ? Boolean(selected) : compiled;
  const loadPreview = useMemo(() => (
    validScope && !methodsOnly && !loadingRuns && (!receipt || receipt.archive_error)
      ? (signal: AbortSignal) => previewExport(projectId, selectedRun, signal)
      : null
  ), [validScope, methodsOnly, loadingRuns, receipt, projectId, selectedRun, reload]);
  const { data: preview, error: previewError, loading: previewing } = useAsyncResource(loadPreview);
  const archive = receipt?.archive ?? selected?.result;
  const busy = loading || exporting;
  const files = preview?.contents ?? receipt?.contents;
  const finished = receipt && !receipt.archive_error;

  const selectScope = (runId: string) => {
    setSelectedRun(runId);
    setReceipt(null);
    setReview(null);
    setError('');
  };

  const confirm = async (signature: string) => {
    if (submitting.current || !review || review !== preview || useStore.getState().project?.id !== projectId) return;
    submitting.current = true;
    setExporting(true);
    setError('');
    try {
      const result = await exportPackage({
        review_id: review.review_id,
        ...(selectedRun && { run_id: selectedRun }),
        ...(review.archive_action === 'archive' && { archived_by: signature.trim() }),
      });
      if (useStore.getState().project?.id !== projectId) return;
      if (result.snapshot_id !== review.snapshot_id || (result.run_id || '') !== selectedRun
          || (selectedRun && !result.verified)) {
        throw new Error('The ZIP could not be verified for this selection.');
      }
      setReceipt(result);
      if (result.archive || result.archive_error) {
        void useStore.getState().refreshExecutionHistory();
        void refreshStatus();
      }
      if (result.archive_error) setReload(n => n + 1);
      requestAnimationFrame(() => success.current?.focus());
    } catch (err) {
      setError(formatApiError(err));
      setReload(n => n + 1);
    } finally {
      submitting.current = false;
      setExporting(false);
      setReview(null);
    }
  };

  return (
    <div className="page export-package work-page">
      <section className="page-header">
        <div>
          <span className="page-kicker">Reproducibility</span>
          <h2>Export package</h2>
          <p>Review the files for your plan or a completed run before creating a ZIP.</p>
        </div>
        <div className="page-actions">
          <button type="button" className="primary-button" aria-haspopup="dialog"
            disabled={!preview || busy || Boolean(finished)}
            onClick={event => { event.currentTarget.focus(); setReview(preview); }}>
            {exporting ? 'Creating ZIP…' : finished ? 'ZIP ready' : 'Create ZIP'}
          </button>
        </div>
      </section>

      <section className="workflow-panel package-panel" aria-labelledby="export-scope-title">
        <h3 id="export-scope-title">What to export</h3>
        {loadingRuns ? <p role="status">Checking available runs…</p> : runs?.length ? (
          <div className="package-run-scope">
            <SelectMenu
              aria-label="Export scope"
              value={selectedRun}
              disabled={busy}
              onChange={selectScope}
              options={[
                { value: '', label: planLabel },
                ...runs.map(run => ({ value: run.attempt_id, label: isSuccessfulRun(run) ? runLabel(run) : runLabel(run) + ' · Methods only' })),
              ]}
            />
          </div>
        ) : !selectedRun && <p className="package-scope-value">{planLabel}</p>}
        {!loadingRuns && selectedRun && !selected && (
          <div className="package-archive">
            <p role="alert">The requested run is unavailable for export.</p>
            <button type="button" className="ghost-button" onClick={() => selectScope('')}>Use current project plan</button>
          </div>
        )}
        {!selectedRun && readOnly && <p>Preview the methods saved with the imported package.</p>}
        {!selectedRun && !readOnly && <p>The plan contains the current configuration. Choose a completed run to include its results.</p>}
        {selected && <p className="package-scope-value">Run ID <code>{selected.attempt_id}</code></p>}
        {selected && !methodsOnly && <p>Includes the execution record, original plan and saved results.</p>}
        {methodsOnly && <p>This run is partial. You can view and download its methods. ZIP export requires a completed run.</p>}
        {preview && <ArchiveNotice preview={preview} />}
        {receipt?.archive && <p role="status">Run archive saved to <code>{receipt.archive.archive_path}</code></p>}
        {archive?.archived_by && archive.archived_at && (
          <p>Archived by {archive.archived_by} · <ExecutionTime createdAt={archive.archived_at} /></p>
        )}
        {runsError && <p role="alert">Could not load completed runs. {runsError}</p>}
      </section>

      {!loadingRuns && validScope && (
        <MethodsPanel key={projectId + '/' + selectedRun} projectId={projectId} runId={selectedRun} />
      )}

      {!loadingRuns && !selectedRun && !compiled && (
        <section className="notice-panel warning">
          <div><strong>Compile required</strong><span>Compile the current flow to export its plan.</span></div>
        </section>
      )}
      {error && <p className="error-message" role="alert">Export failed. {error}</p>}
      {receipt && (
        <section className="workflow-panel package-panel export-success" aria-label="Exported package">
          <div className="export-success-header" role="status">
            <CheckCircle2 size={20} aria-hidden="true" />
            <h3 tabIndex={-1} ref={success}>Package exported.</h3>
          </div>
          {receipt.archive_error && <p className="error-message" role="alert">{receipt.archive_error}</p>}
          <dl className="export-result-details">
            <div className="export-result-path"><dt>Package path on the server</dt><dd>
              <code>{receipt.package_path}</code>
              <CopyPathButton path={receipt.package_path} label="Copy package path" />
            </dd></div>
            <div><dt>Size</dt><dd>{formatBytes(receipt.size_bytes)}</dd></div>
            {receipt.run_id && <div><dt>Execution</dt><dd><code>{receipt.run_id}</code></dd></div>}
          </dl>
          {receipt.download_url && (
            <div>
              <a className="primary-button" href={receipt.download_url} download>
                <Download size={16} aria-hidden="true" /> Download ZIP
              </a>
            </div>
          )}
        </section>
      )}

      <div className="export-content">
        <section className="workflow-panel package-panel" aria-labelledby="package-contents-title">
          <header>
            <h3 id="package-contents-title">{finished ? 'Exported files' : 'Files to export'}</h3>
            {files && <p>{fileCount(files)} · {selectedRun || planLabel}</p>}
          </header>
          {previewing && <p role="status">Reading package contents…</p>}
          {previewError && <p role="alert">{previewError}</p>}
          {(previewError || runsError) && (
            <button type="button" className="ghost-button" onClick={() => setReload(n => n + 1)}>Retry file list</button>
          )}
          {files && <PackageFiles files={files} />}
        </section>
        <section className="workflow-panel package-panel exclusion-notice" aria-labelledby="excluded-files-title">
          <h3 id="excluded-files-title">Excluded files</h3>
          <ul className="text-list">
            <li>Raw data files</li>
            <li>Temporary cache files</li>
          </ul>
          <p>Import the ZIP to view the saved workflow and results. Relink the original recordings to rerun the analysis.</p>
        </section>
      </div>
      {review && (review === preview || exporting) && (
        <ExportReview preview={review} busy={exporting} onCancel={() => setReview(null)} onConfirm={confirm} />
      )}
    </div>
  );
}

function formatBytes(bytes: number): string {
  if (bytes === 0) return '0 B';
  const i = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), 3);
  return `${parseFloat((bytes / 1024 ** i).toFixed(1))} ${['B', 'KB', 'MB', 'GB'][i]}`;
}
