import { useEffect, useState } from 'react';
import { CheckCircle2, Package } from 'lucide-react';
import { useShallow } from 'zustand/react/shallow';
import { useStore } from '../store';
import {
  archiveFormalRun, formatApiError, listExecutionAttempts, listPackageProfiles,
  type ExecutionJob, type PackageProfile, type RunArchiveResult,
} from '../api/client';
import { selectProjectStatus } from '../features/project/projectStatus';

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

export function ExportPackage() {
  const exportResult = useStore((s) => s.exportResult);
  const loading = useStore((s) => s.loading);
  const exportPackage = useStore((s) => s.exportPackage);
  const project = useStore((s) => s.project);
  const refreshStatus = useStore((s) => s.refreshStatus);
  const projectStatus = useStore(useShallow(selectProjectStatus));
  const [exported, setExported] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [lastExportResult, setLastExportResult] = useState<typeof exportResult>(null);
  const [selectedProfile, setSelectedProfile] = useState(REPRODUCIBILITY_PROFILE);
  const [selectedRun, setSelectedRun] = useState('');
  const [completedRuns, setCompletedRuns] = useState<ExecutionJob[]>([]);
  const [profiles, setProfiles] = useState<PackageProfile[]>(FALLBACK_PROFILES);
  const [confirmArchive, setConfirmArchive] = useState(false);
  const [archiving, setArchiving] = useState(false);
  const [archiveReceipt, setArchiveReceipt] = useState<RunArchiveResult | null>(null);
  const [archiveError, setArchiveError] = useState<string | null>(null);

  useEffect(() => {
    listPackageProfiles().then(setProfiles).catch(() => undefined);
  }, []);

  useEffect(() => {
    let current = true;
    setExported(false);
    setLastExportResult(null);
    setSelectedRun('');
    setCompletedRuns([]);
    setConfirmArchive(false);
    setArchiveReceipt(null);
    setArchiveError(null);
    if (project) {
      void refreshStatus();
      listExecutionAttempts(project.id).then((attempts) => {
        if (!current) return;
        setCompletedRuns(attempts.filter(({ status, result }) => status === 'completed'
          && result && result.total_runs > 0 && result.successful === result.total_runs && result.failed === 0));
      }).catch(() => undefined);
    }
    return () => { current = false; };
  }, [project?.id, refreshStatus]);

  const profileId = selectedRun ? REPRODUCIBILITY_PROFILE : selectedProfile;
  const currentProfile = profiles.find((p) => p.profile_id === profileId);
  const candidateResult = lastExportResult || exportResult;
  const visibleExportResult = candidateResult?.profile === profileId
    && (candidateResult.run_id || '') === selectedRun ? candidateResult : null;
  const visibleArchiveReceipt = archiveReceipt?.run_id === selectedRun ? archiveReceipt : null;
  const selectedArchiveDigest = completedRuns.find((run) => run.attempt_id === selectedRun)?.result?.run_archive_sha256;
  const canExport = Boolean(selectedRun || projectStatus.compiled) && !loading && !archiving && !exported;

  const selectScope = (runId: string) => {
    setSelectedRun(runId);
    setExported(false);
    setLastExportResult(null);
    setError(null);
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
        </div>
        <div className="page-actions">
          <button className="primary-button" onClick={handleExport} disabled={!canExport}>
            {loading ? 'Exporting...' : exported ? 'Exported' : 'Export Package'}
          </button>
        </div>
      </section>

      {completedRuns.length > 0 && (
        <section className="workflow-panel">
          <label>
            Export scope
            <select value={selectedRun} disabled={loading || archiving} onChange={(event) => selectScope(event.target.value)}>
              <option value="">Current project plan</option>
              {completedRuns.map((run) => <option key={run.attempt_id} value={run.attempt_id}>{run.attempt_id}</option>)}
            </select>
          </label>
          {selectedRun && (visibleArchiveReceipt ? (
            <p role="status">Run archive saved to <code>{visibleArchiveReceipt.archive_path}</code></p>
          ) : selectedArchiveDigest ? (
            <p>Run archive <code>{selectedArchiveDigest}.fnirsflow</code></p>
          ) : confirmArchive ? (
            <div>
              <p>Move this run's evidence to a separate local archive. Keep that file with the project to export the run later.</p>
              <button className="secondary-button" disabled={archiving || loading} onClick={handleArchive}>
                {archiving ? 'Archiving...' : 'Confirm run archive'}
              </button>
              <button className="ghost-button" disabled={archiving} onClick={() => setConfirmArchive(false)}>Cancel</button>
            </div>
          ) : (
            <button className="secondary-button" disabled={loading} onClick={() => setConfirmArchive(true)}>
              Archive run evidence
            </button>
          ))}
          {archiveError && <p role="alert">{archiveError}</p>}
        </section>
      )}

      {!selectedRun && !projectStatus.compiled && (
        <section className="notice-panel warning">
          <div>
            <strong>Compile required</strong>
            <span>Export is enabled after the current flow has a compiled plan.</span>
          </div>
        </section>
      )}

      {exported && (
        <div className="export-success" role="status" aria-live="polite">
          <div className="export-success-header">
            <CheckCircle2 size={20} />
            <p>Package exported successfully!</p>
          </div>
          {visibleExportResult && (
            <div className="export-result-details">
              <dl>
                <div><dt>Package Path</dt><dd><code>{visibleExportResult.package_path}</code></dd></div>
                <div><dt>Size</dt><dd>{formatBytes(visibleExportResult.size_bytes)}</dd></div>
                <div><dt>Profile</dt><dd>{currentProfile?.name || profileId}</dd></div>
                {visibleExportResult.run_id && <div><dt>Formal run</dt><dd>{visibleExportResult.run_id}</dd></div>}
              </dl>
            </div>
          )}
        </div>
      )}

      <div className="export-content">
        {!selectedRun && <section className="profile-selector">
          <h3>Export Profile</h3>
          <div className="profile-cards">
            {profiles.map((profile) => (
              <div
                key={profile.profile_id}
                role="button"
                tabIndex={0}
                className={`profile-card ${selectedProfile === profile.profile_id ? 'selected' : ''}`}
                onClick={() => selectProfile(profile.profile_id)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    selectProfile(profile.profile_id);
                  }
                }}
              >
                <div className="profile-card-header">
                  <Package size={18} />
                  <h4>{profile.name}</h4>
                </div>
                <p>{profile.description}</p>
              </div>
            ))}
          </div>
        </section>}

        {currentProfile && (
          <section className="package-contents">
            <h3>{visibleExportResult ? 'Exported Package Contents' : `Expected Package Contents: ${currentProfile.name}`}</h3>
            <ul>
              {(visibleExportResult?.contents || currentProfile.include_patterns).map((item) => (
                <li key={item}>
                  <CheckCircle2 size={14} />
                  <code>{item}</code>
                </li>
              ))}
            </ul>
          </section>
        )}

        <section className="exclusion-notice">
          <h3>What's NOT Included</h3>
          <ul>
            <li>Raw data files</li>
            <li>Large intermediate files</li>
            <li>Temporary cache files</li>
          </ul>
        </section>
      </div>

      {error && (
        <div className="error-message">
          <p>Export failed: {error}</p>
        </div>
      )}

      {exported && (
        <div className="export-success">
          <div className="export-instructions">
            <h4>Reproducibility Instructions</h4>
            <ol>
              <li>Import the package on another fnirs-flow instance</li>
              <li>Relink data to your local data directory</li>
              <li>Run the analysis</li>
            </ol>
          </div>
        </div>
      )}
    </div>
  );
}

function formatBytes(bytes: number): string {
  if (bytes === 0) return '0 B';
  const k = 1024;
  const sizes = ['B', 'KB', 'MB', 'GB'];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  return `${parseFloat((bytes / Math.pow(k, i)).toFixed(1))} ${sizes[i]}`;
}
