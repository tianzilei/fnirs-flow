import { ConfirmButton } from '../components/ConfirmButton';
import { TrustAtomButton } from '../components/TrustAtomButton';
import { useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import {
  AlertTriangle, CheckCircle2, GitFork,
  Package, Upload
} from 'lucide-react';
import { useStore } from '../store';
import '../styles/packages.css';

export function ImportPackage() {
  const { id } = useParams();
  return <ProjectImport key={id} projectId={id} />;
}

function ProjectImport({ projectId }: { projectId?: string }) {
  const navigate = useNavigate();
  const importStatus = useStore((s) => s.importStatus);
  const loading = useStore((s) => s.loading);
  const project = useStore((s) => s.project);
  const importPackage = useStore((s) => s.importPackage);
  const fork = useStore((s) => s.fork);
  const relinkData = useStore((s) => s.relinkData);

  const [packagePath, setPackagePath] = useState('');
  const [importing, setImporting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [importSuccess, setImportSuccess] = useState(false);
  const [dataRoot, setDataRoot] = useState('');

  const handleFork = async () => {
    const newProject = await fork();
    if (newProject) navigate(`/projects/${newProject.id}/flow`);
  };

  const handleImport = async () => {
    const current = useStore.getState();
    if (!packagePath.trim() || !project || current.loading || current.importStatus?.imported ||
        current.project?.id !== projectId || project.id !== projectId) return;
    setImporting(true);
    setError(null);
    try {
      await importPackage(project.id, packagePath.trim());
      setImportSuccess(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Import failed');
    } finally {
      setImporting(false);
    }
  };

  return (
    <div className="page import-package work-page">
      <section className="page-header">
        <div>
          <h2>Import Package</h2>
          <p>Importing a package replaces the Flow and compiled files in this project. You can then relink the data.</p>
        </div>
      </section>

      <div className="import-content">
        <section className="import-form workflow-panel package-panel" aria-labelledby="import-file-title">
          <header>
            <h3 id="import-file-title">Package file</h3>
            <p>Enter the path to a <code>.fnirsflow.zip</code> file on the computer running fnirs-flow.</p>
          </header>
          <div className="form-group">
            <label htmlFor="package-path">Package path</label>
            <div className="input-with-button">
              <input
                id="package-path"
                type="text"
                value={packagePath}
                onChange={(e) => setPackagePath(e.target.value)}
                placeholder="/path/to/package.fnirsflow.zip"
                disabled={importing || importStatus?.imported}
              />
              <ConfirmButton
                className="primary-button"
                disabled={!packagePath.trim() || importing || loading || importStatus?.imported || project?.id !== projectId}
                question={`Replace the Flow and compiled files in “${project?.name}”?`}
                detail={<>Importing <code>{packagePath.trim()}</code> replaces the current Flow and compiled files
                  in project <code>{projectId}</code>. Save a copy first if you need to keep them.</>}
                action="Replace and import"
                onConfirm={handleImport}
              >
                <Upload size={16} aria-hidden="true" />
                {importing ? 'Importing…' : 'Import…'}
              </ConfirmButton>
            </div>
          </div>
          {error && (
            <div className="error-message package-error" role="alert">
              <AlertTriangle size={16} aria-hidden="true" />
              <span>{error}</span>
            </div>
          )}
        </section>

        {importStatus?.imported && (
          <>
            <section className="import-status workflow-panel package-panel">
              <div className={`status-banner ${importStatus.read_only ? 'read-only' : 'editable'}`}>
                {importStatus.read_only ? (
                  <>
                    <AlertTriangle size={18} aria-hidden="true" />
                    <div>
                      <strong>Read-only package</strong>
                      <p>Create an editable copy if you want to change the workflow.</p>
                    </div>
                  </>
                ) : (
                  <>
                    <CheckCircle2 size={18} aria-hidden="true" />
                    <div>
                      <strong>Editable package</strong>
                      <p>You can edit the workflow in this project.</p>
                    </div>
                  </>
                )}
              </div>

              {project && importStatus.read_only && (
                <div className="imported-package-links">
                  {importStatus.execution && <p>Imported execution · <code>{importStatus.execution.run_id}</code></p>}
                  <p>The package is unpacked locally. You can inspect its contents without the original recordings.</p>
                  <div className="page-actions">
                    {importStatus.has_results && (
                      <Link className="primary-button" to={`/projects/${project.id}/results`}>View imported results</Link>
                    )}
                    <Link className="ghost-button" to={`/projects/${project.id}/flow`}>View imported workflow</Link>
                  </div>
                </div>
              )}
              {importStatus.read_only && (
                <div className="fork-action">
                  <button className="ghost-button" onClick={handleFork} disabled={loading}>
                    <GitFork size={16} aria-hidden="true" />
                    <span>Create editable copy</span>
                  </button>
                </div>
              )}
            </section>

            <section className="import-form workflow-panel package-panel" aria-labelledby="relink-data-title">
              <header>
                <h3 id="relink-data-title">Relink data</h3>
                <p>Enter the full path to the folder containing the recordings on the server.</p>
              </header>
              <div className="form-group">
                <label htmlFor="data-root">Data folder on the server</label>
                <div className="input-with-button">
                  <input
                    id="data-root"
                    type="text"
                    value={dataRoot}
                    onChange={(event) => setDataRoot(event.target.value)}
                    placeholder="/server/path/to/dataset"
                    disabled={loading}
                  />
                  <button
                    className="primary-button"
                    onClick={() => void relinkData(dataRoot.trim()).catch(() => { /* Shown by the store. */ })}
                    disabled={!dataRoot.trim() || loading}
                  >
                    Relink data
                  </button>
                </div>
                {importStatus.relinked && (
                  <p className="help-text" role="status">{importStatus.data_root ? `Data linked to ${importStatus.data_root}` : 'Data linked.'}</p>
                )}
              </div>
            </section>

            {importStatus.quarantined_atoms.length > 0 && (
              <section className="quarantine-section workflow-panel package-panel" aria-labelledby="quarantined-atoms-title">
                <header>
                  <h3 id="quarantined-atoms-title">Quarantined Atoms</h3>
                  <p>Review each custom or untrusted atom before allowing it to run.</p>
                </header>
                <div className="quarantine-list">
                  {importStatus.quarantined_atoms.map((atomId) => (
                    <div key={atomId} className="quarantine-item">
                      <div className="quarantine-info">
                        <Package size={16} aria-hidden="true" />
                        <code>{atomId}</code>
                      </div>
                      <TrustAtomButton atomId={atomId} />
                    </div>
                  ))}
                </div>
              </section>
            )}
          </>
        )}

        {!importStatus?.imported && !importSuccess && (
          <section className="import-help workflow-panel package-panel" aria-labelledby="import-help-title">
            <h3 id="import-help-title">How to import</h3>
            <ol className="text-list package-steps">
              <li><strong>Load the package</strong><p>Enter its full path, select Import and review the replacement before confirming.</p></li>
              <li><strong>Inspect the package</strong><p>Open the imported workflow and results. Relink recordings only if you need to rerun the analysis.</p></li>
              <li><strong>Review before running</strong><p>Check any quarantined atoms. Create an editable copy to change a read-only package.</p></li>
            </ol>
          </section>
        )}
      </div>
    </div>
  );
}
