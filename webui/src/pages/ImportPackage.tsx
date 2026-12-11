import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  AlertTriangle, CheckCircle2, GitFork,
  Package, ShieldCheck, Upload
} from 'lucide-react';
import { useStore } from '../store';
import '../styles/packages.css';

export function ImportPackage() {
  const navigate = useNavigate();
  const importStatus = useStore((s) => s.importStatus);
  const loading = useStore((s) => s.loading);
  const project = useStore((s) => s.project);
  const importPackage = useStore((s) => s.importPackage);
  const fork = useStore((s) => s.fork);
  const trustAtom = useStore((s) => s.trustAtom);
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
    if (!packagePath.trim() || !project) return;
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
          <p>Open an exported project and reconnect it to your local dataset.</p>
        </div>
      </section>

      <div className="import-content">
        <section className="import-form workflow-panel package-panel" aria-labelledby="import-file-title">
          <header>
            <h3 id="import-file-title">Package file</h3>
            <p>Enter the path to a <code>.fnirsflow.zip</code> file on the computer running fnirs-flow.</p>
          </header>
          <div className="form-group">
            <label htmlFor="package-path">Package Path</label>
            <div className="input-with-button">
              <input
                id="package-path"
                type="text"
                value={packagePath}
                onChange={(e) => setPackagePath(e.target.value)}
                placeholder="/path/to/package.fnirsflow.zip"
                disabled={importing || importStatus?.imported}
              />
              <button
                className="primary-button"
                onClick={handleImport}
                disabled={!packagePath.trim() || importing || importStatus?.imported}
              >
                {importing ? (
                  <>Importing...</>
                ) : (
                  <>
                    <Upload size={16} aria-hidden="true" />
                    Import
                  </>
                )}
              </button>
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
                      <strong>Read-Only Package</strong>
                      <p>Create an editable copy if you want to change the workflow.</p>
                    </div>
                  </>
                ) : (
                  <>
                    <CheckCircle2 size={18} aria-hidden="true" />
                    <div>
                      <strong>Editable Package</strong>
                      <p>You can edit the workflow in this project.</p>
                    </div>
                  </>
                )}
              </div>

              {importStatus.read_only && (
                <div className="fork-action">
                  <button className="ghost-button" onClick={handleFork} disabled={loading}>
                    <GitFork size={16} aria-hidden="true" />
                    <span>Fork to Editable Copy</span>
                  </button>
                </div>
              )}
            </section>

            <section className="import-form workflow-panel package-panel" aria-labelledby="relink-data-title">
              <header>
                <h3 id="relink-data-title">Relink local data</h3>
                <p>Choose the folder that contains the recordings for this project.</p>
              </header>
              <div className="form-group">
                <label htmlFor="data-root">Data Root</label>
                <div className="input-with-button">
                  <input
                    id="data-root"
                    type="text"
                    value={dataRoot}
                    onChange={(event) => setDataRoot(event.target.value)}
                    placeholder="/path/to/local/dataset"
                    disabled={loading}
                  />
                  <button
                    className="primary-button"
                    onClick={() => relinkData(dataRoot.trim())}
                    disabled={!dataRoot.trim() || loading}
                  >
                    Relink
                  </button>
                </div>
                {importStatus.relinked && (
                  <p className="help-text" role="status">Linked to {importStatus.data_root || dataRoot.trim()}</p>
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
                      <button
                        className="ghost-button compact"
                        onClick={() => trustAtom(atomId)}
                        disabled={loading}
                      >
                        <ShieldCheck size={14} aria-hidden="true" />
                        Trust
                      </button>
                    </div>
                  ))}
                </div>
              </section>
            )}
          </>
        )}

        {!importStatus?.imported && !importSuccess && (
          <section className="import-help workflow-panel package-panel" aria-labelledby="import-help-title">
            <h3 id="import-help-title">How to Import</h3>
            <ol className="text-list package-steps">
              <li><strong>Load the package</strong><p>Paste its full path into Package Path and select Import.</p></li>
              <li><strong>Reconnect your data</strong><p>Use Relink local data to select the folder with your recordings.</p></li>
              <li><strong>Review before running</strong><p>Check any quarantined atoms. Fork the project if you need to edit a read-only package.</p></li>
            </ol>
          </section>
        )}
      </div>
    </div>
  );
}
