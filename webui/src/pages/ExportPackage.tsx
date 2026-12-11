import { useEffect, useRef, useState } from 'react';
import { CheckCircle2, Download, FileText, Package } from 'lucide-react';
import { useSearchParams } from 'react-router-dom';
import { useShallow } from 'zustand/react/shallow';
import { useStore } from '../store';
import {
  archiveFormalRun, formatApiError, listExecutionAttempts, listPackageProfiles,
  type ExecutionJob, type PackageProfile, type RunArchiveResult,
} from '../api/client';
import { selectProjectStatus } from '../features/project/projectStatus';
import { isSuccessfulRun } from '../features/execution/store';
import { SelectMenu } from '../components/SelectMenu';
import { CopyPathButton } from '../components/CopyPathButton';
import '../styles/packages.css';

const FALLBACK_PROFILES: PackageProfile[] = [
  {
    profile_id: 'reproducibility_package',
    name: 'Reproducibility Package',
    description: 'Full package for reproducing analysis results',
    include_patterns: ['plan.json', 'execution_dag.json', 'adapter_manifest.json', 'risk_register.json', 'artifact_manifest.json', 'reproducibility_manifest.json', 'data_manifest.json'],
  },
  {
    profile_id: 'submission_package',
    name: 'Submission Package',
    description: 'Package for journal submission',
    include_patterns: ['plan.json', 'risk_register.json', 'validation_report.md'],
  },
  {
    profile_id: 'reviewer_package',
    name: 'Reviewer Package',
    description: 'Package for peer review with provenance',
    include_patterns: ['plan.json', 'execution_dag.json', 'provenance_log.json', 'reports'],
  },
];
const REPRODUCIBILITY_PROFILE = 'reproducibility_package';
const VISIBLE_FILE_COUNT = 8;
const PROFILE_DESCRIPTIONS: Record<string, string> = {
  reproducibility_package: 'Keep the workflow, plan, and records needed to reproduce the analysis.',
  submission_package: 'Share the analysis plan, methods, and validation reports with a journal.',
  reviewer_package: 'Share detailed methods, run reports, and provenance for peer review.',
};

export function ExportPackage() {
  const [params] = useSearchParams();
  const requestedRun = params.get('run_id');
  const exportResult = useStore((s) => s.exportResult);
  const loading = useStore((s) => s.loading);
  const exportPackage = useStore((s) => s.exportPackage);
  const project = useStore((s) => s.project);
  const refreshStatus = useStore((s) => s.refreshStatus);
  const projectStatus = useStore(useShallow(selectProjectStatus));
  const [exported, setExported] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [lastExportResult, setLastExportResult] = useState<typeof exportResult>(null);
  const [selectedProfile, setSelectedProfile] = useState(REPRODUCIBILITY_PROFILE);
  const [selectedRun, setSelectedRun] = useState('');
  const [completedRuns, setCompletedRuns] = useState<ExecutionJob[]>([]);
  const [loadingRuns, setLoadingRuns] = useState(true);
  const [scopeError, setScopeError] = useState('');
  const [profiles, setProfiles] = useState<PackageProfile[]>(FALLBACK_PROFILES);
  const [confirmArchive, setConfirmArchive] = useState(false);
  const archiveTriggerRef = useRef<HTMLButtonElement>(null);
  const archiveCancelRef = useRef<HTMLButtonElement>(null);
  const [archiving, setArchiving] = useState(false);
  const [archiveReceipt, setArchiveReceipt] = useState<RunArchiveResult | null>(null);
  const [archiveError, setArchiveError] = useState<string | null>(null);

  useEffect(() => {
    listPackageProfiles().then(setProfiles).catch(() => undefined);
  }, []);

  useEffect(() => {
    if (confirmArchive) archiveCancelRef.current?.focus();
  }, [confirmArchive]);

  useEffect(() => {
    let current = true;
    setExported(false);
    setLastExportResult(null);
    setSelectedRun('');
    setCompletedRuns([]);
    setLoadingRuns(Boolean(project));
    setScopeError('');
    setConfirmArchive(false);
    setArchiveReceipt(null);
    setArchiveError(null);
    if (project) {
      void refreshStatus();
      listExecutionAttempts(project.id).then((attempts) => {
        if (!current) return;
        const completed = attempts.filter(isSuccessfulRun);
        setCompletedRuns(completed);
        if (requestedRun) {
          if (completed.some((attempt) => attempt.attempt_id === requestedRun)) setSelectedRun(requestedRun);
          else setScopeError('The requested run is unavailable for export. Choose an export scope.');
        }
      }).catch(() => {
        if (current && requestedRun) setScopeError('Could not load the requested run. Choose an export scope or reload this page.');
      }).finally(() => { if (current) setLoadingRuns(false); });
    }
    return () => { current = false; };
  }, [project?.id, requestedRun, refreshStatus]);

  const profileId = selectedRun ? REPRODUCIBILITY_PROFILE : selectedProfile;
  const currentProfile = profiles.find((p) => p.profile_id === profileId);
  const candidateResult = lastExportResult || exportResult;
  const visibleExportResult = !loadingRuns && candidateResult?.profile === profileId
    && (candidateResult.run_id || '') === selectedRun ? candidateResult : null;
  const packageFiles = visibleExportResult?.contents ?? currentProfile?.include_patterns ?? [];
  const additionalFileCount = packageFiles.length - VISIBLE_FILE_COUNT;
  const visibleArchiveReceipt = archiveReceipt?.run_id === selectedRun ? archiveReceipt : null;
  const selectedArchiveDigest = completedRuns.find((run) => run.attempt_id === selectedRun)?.result?.run_archive_sha256;
  const canExport = Boolean(selectedRun || projectStatus.compiled) && !loading && !archiving && !exported && !exporting
    && !loadingRuns && !scopeError;

  const selectScope = (runId: string) => {
    setSelectedRun(runId);
    setExported(false);
    setLastExportResult(null);
    setError(null);
    setScopeError('');
    setConfirmArchive(false);
    setArchiveError(null);
  };

  const selectProfile = (profile: string) => {
    if (loading) return;
    setSelectedProfile(profile);
    selectScope('');
  };

  const handleExport = async () => {
    if (!canExport) return;
    setExporting(true);
    setError(null);
    try {
      const result = await exportPackage({ profile: profileId, run_id: selectedRun || undefined });
      if (selectedRun && (!result.verified || result.run_id !== selectedRun)) {
        throw new Error('The exported package did not verify for the selected run.');
      }
      setLastExportResult(result);
      setExported(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Export failed');
    } finally {
      setExporting(false);
    }
  };

  const handleArchive = async () => {
    if (!project || !selectedRun || archiving || loading) return;
    const projectId = project.id;
    setArchiving(true);
    setArchiveError(null);
    try {
      const receipt = await archiveFormalRun(projectId, selectedRun);
      if (useStore.getState().project?.id !== projectId) return;
      setArchiveReceipt(receipt);
      setConfirmArchive(false);
      setLastExportResult(null);
      setExported(false);
    } catch (err) {
      if (useStore.getState().project?.id === projectId) {
        setArchiveError(formatApiError(err));
      }
    } finally {
      setArchiving(false);
    }
  };

  return (
    <div className="page export-package work-page">
      <section className="page-header">
        <div>
          <span className="page-kicker">Reproducibility</span>
          <h2>Export Package</h2>
          <p>Save the current project plan or package a completed run with its results.</p>
        </div>
        <div className="page-actions">
          <button type="button" className="primary-button" onClick={handleExport} disabled={!canExport}>
            {exporting ? 'Creating ZIP…' : exported ? 'ZIP ready' : 'Create ZIP'}
          </button>
        </div>
      </section>

      <section className="workflow-panel package-panel" aria-labelledby="export-scope-title">
        <h3 id="export-scope-title">What to export</h3>
        {loadingRuns ? <p role="status">Checking available runs…</p> : (completedRuns.length > 0 || selectedRun) ? (
          <div className="package-run-scope">
            <SelectMenu
              aria-label="Export scope"
              value={selectedRun}
              disabled={loading || archiving}
              onChange={selectScope}
              options={[
                { value: '', label: 'Current project plan' },
                ...completedRuns.map((run) => ({ value: run.attempt_id, label: run.attempt_id })),
              ]}
            />
          </div>
        ) : <p className="package-scope-value">Current project plan</p>}
        <p>{selectedRun ? 'Includes the selected run’s analysis results and original plan.'
          : 'Includes the current configuration. Completed runs can be exported separately with their results.'}</p>
        {scopeError && (
          <div className="package-archive">
            <p role="alert">{scopeError}</p>
            <button type="button" className="ghost-button" onClick={() => selectScope('')}>Use current project plan</button>
          </div>
        )}
        {selectedRun && (
          <div className="package-archive">
            {visibleArchiveReceipt ? (
              <p role="status">Run archive saved to <code>{visibleArchiveReceipt.archive_path}</code></p>
            ) : selectedArchiveDigest ? (
              <p>Run archive <code>{selectedArchiveDigest}.fnirsflow</code></p>
            ) : confirmArchive ? (
              <div aria-labelledby="archive-confirm-title" role="group">
                <h4 id="archive-confirm-title">Archive run evidence</h4>
                <p>The run stays in project history. Its files move to a separate local archive that you need to keep with the project for later exports.</p>
                <div className="page-actions">
                  <button className="ghost-button danger" type="button" disabled={archiving || loading} onClick={handleArchive}>
                    {archiving ? 'Archiving…' : 'Confirm run archive'}
                  </button>
                  <button className="ghost-button" type="button" ref={archiveCancelRef} disabled={archiving} onClick={() => {
                    setConfirmArchive(false);
                    requestAnimationFrame(() => archiveTriggerRef.current?.focus());
                  }}>Cancel</button>
                </div>
              </div>
            ) : (
              <button className="ghost-button" type="button" ref={archiveTriggerRef} disabled={loading} onClick={() => setConfirmArchive(true)}>
                Archive run evidence
              </button>
            )}
            {archiveError && <p role="alert">{archiveError}</p>}
          </div>
        )}
      </section>

      {!loadingRuns && !selectedRun && !projectStatus.compiled && (
        <section className="notice-panel warning">
          <div>
            <strong>Compile required</strong>
            <span>Compile the current flow to export its plan.</span>
          </div>
        </section>
      )}

      {visibleExportResult && (
        <section className="workflow-panel package-panel export-success" aria-label="Exported package">
          <div className="export-success-header" role="status">
            <CheckCircle2 size={20} aria-hidden="true" />
            <p>Package exported successfully!</p>
          </div>
          {visibleExportResult && (
            <dl className="export-result-details">
              <div className="export-result-path"><dt>Package path on the server</dt><dd>
                <code>{visibleExportResult.package_path}</code>
                <CopyPathButton path={visibleExportResult.package_path} label="Copy package path" />
              </dd></div>
              <div><dt>Size</dt><dd>{formatBytes(visibleExportResult.size_bytes)}</dd></div>
              <div><dt>Profile</dt><dd>{currentProfile?.name || profileId}</dd></div>
              {visibleExportResult.run_id && <div><dt>Formal run</dt><dd><code>{visibleExportResult.run_id}</code></dd></div>}
            </dl>
          )}
          {visibleExportResult?.download_url && (
            <div>
              <a className="primary-button" href={visibleExportResult.download_url} download>
                <Download size={16} aria-hidden="true" /> Download ZIP
              </a>
            </div>
          )}
        </section>
      )}

      {error && <p className="error-message" role="alert">Export failed. {error}</p>}

      {!selectedRun && (
        <section className="workflow-panel package-panel" aria-labelledby="export-profile-title">
          <h3 id="export-profile-title">Export profile</h3>
          <div className="profile-cards">
            {profiles.map((profile) => (
              <button
                key={profile.profile_id}
                type="button"
                aria-label={profile.name}
                aria-pressed={selectedProfile === profile.profile_id}
                aria-describedby={`profile-${profile.profile_id}`}
                className="profile-card"
                disabled={loading || archiving}
                onClick={() => selectProfile(profile.profile_id)}
              >
                <span className="profile-card-header">
                  <Package size={17} aria-hidden="true" />
                  <strong>{profile.name}</strong>
                  {selectedProfile === profile.profile_id && <CheckCircle2 size={16} aria-hidden="true" />}
                </span>
                <span id={`profile-${profile.profile_id}`} className="profile-description">
                  {PROFILE_DESCRIPTIONS[profile.profile_id] || profile.description}
                </span>
              </button>
            ))}
          </div>
        </section>
      )}

      <div className="export-content">
        {currentProfile && (
          <section className="workflow-panel package-panel" aria-labelledby="package-contents-title">
            <header>
              <h3 id="package-contents-title">{visibleExportResult ? 'Exported files' : 'File patterns'}</h3>
              <p>{visibleExportResult ? `${packageFiles.length} ${packageFiles.length === 1 ? 'file' : 'files'} in the exported package.`
                : `${packageFiles.length} inclusion patterns for the ${currentProfile.name}. The exact file list appears after export.`}</p>
            </header>
            {packageFiles.length > 0 && <PackageFiles files={packageFiles.slice(0, VISIBLE_FILE_COUNT)} />}
            {additionalFileCount > 0 && (
              <details className="package-more-files">
                <summary>Show {additionalFileCount} more {visibleExportResult
                  ? additionalFileCount === 1 ? 'file' : 'files'
                  : additionalFileCount === 1 ? 'pattern' : 'patterns'}</summary>
                <PackageFiles files={packageFiles.slice(VISIBLE_FILE_COUNT)} />
              </details>
            )}
          </section>
        )}

        <section className="workflow-panel package-panel exclusion-notice" aria-labelledby="excluded-files-title">
          <h3 id="excluded-files-title">Excluded files</h3>
          <ul className="text-list">
            <li>Raw data files</li>
            <li>Large intermediate files</li>
            <li>Temporary cache files</li>
          </ul>
        </section>
      </div>

      {exported && (
        <section className="workflow-panel package-panel" aria-labelledby="reproduce-run-title">
          <h3 id="reproduce-run-title">Reproduce the analysis</h3>
          <ol className="text-list package-steps">
            <li>Import the saved package in fnirs-flow.</li>
            <li>Relink it to the original dataset on that computer.</li>
            <li>Review the plan and run the analysis.</li>
          </ol>
        </section>
      )}
    </div>
  );
}

function PackageFiles({ files }: { files: string[] }) {
  return (
    <ul className="package-file-list" role="list">
      {files.map((file) => (
        <li key={file}>
          <FileText size={16} aria-hidden="true" />
          <code>{file}</code>
        </li>
      ))}
    </ul>
  );
}

function formatBytes(bytes: number): string {
  if (bytes === 0) return '0 B';
  const k = 1024;
  const sizes = ['B', 'KB', 'MB', 'GB'];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  return `${parseFloat((bytes / Math.pow(k, i)).toFixed(1))} ${sizes[i]}`;
}
