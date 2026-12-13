import React, { useEffect, useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import { Boxes, ChevronLeft, ChevronRight, Database, Download, FolderOpen, Loader2, Play, ShieldCheck, X } from 'lucide-react';
import { CopyPathButton } from '../components/CopyPathButton';
import { useStore } from '../store';
import { selectProject as selectActiveProject, selectProjects } from '../features/project/store';
import {
  checkLocalFolder, formatApiError, getGuidedTask, guidedTaskEnabled, listLocalFolders, startGuidedTask,
  type GuidedTaskMode, type LocalFolder, type Project,
} from '../api/client';
import { ProjectHistoryPanel } from '../components/ProjectHistoryPanel';
import { useAsyncResource } from '../utils/useAsyncResource';

export function ProjectWorkspace() {
  const navigate = useNavigate();
  const projects = useStore(selectProjects);
  const project = useStore(selectActiveProject);
  const loading = useStore((s) => s.loading);
  const loadProjects = useStore((s) => s.loadProjects);
  const createProject = useStore((s) => s.createProject);
  const selectProject = useStore((s) => s.selectProject);

  const [newName, setNewName] = React.useState('');
  const [newDesc, setNewDesc] = React.useState('');
  const [newDataRoot, setNewDataRoot] = React.useState('');
  const [folderPickerOpen, setFolderPickerOpen] = React.useState(false);
  const folderPickerTitle = React.useRef<HTMLHeadingElement>(null);
  const folderPickerTrigger = React.useRef<HTMLButtonElement>(null);
  const [localFolderCurrent, setLocalFolderCurrent] = React.useState('');
  const [localFolderParent, setLocalFolderParent] = React.useState('');
  const [localFolders, setLocalFolders] = React.useState<LocalFolder[]>([]);
  const [localFolderLoading, setLocalFolderLoading] = React.useState(false);
  const [localFolderError, setLocalFolderError] = React.useState('');
  const [showCreate, setShowCreate] = React.useState(false);
  const [guided, setGuided] = React.useState(false);
  const [guidedMode, setGuidedMode] = React.useState<GuidedTaskMode | null>(null);
  const [setupError, setSetupError] = React.useState('');
  const [detailProjectId, setDetailProjectId] = React.useState('');
  const [retryGuide, setRetryGuide] = React.useState(0);
  const detailProject = projects.find((item) => item.id === detailProjectId)
    ?? projects.find((item) => item.id === project?.id)
    ?? projects[0];
  const detailsId = detailProject?.id;
  const guideStatusRequest = useMemo(() => {
    if (!guided || !detailsId) return null;
    return { load: (signal: AbortSignal) => getGuidedTask(detailsId, '', signal) };
  }, [guided, detailsId, retryGuide]);
  const guideStatus = useAsyncResource(guideStatusRequest?.load ?? null);

  const folderPath = showCreate ? newDataRoot.trim() : '';
  const checkFolder = useMemo(() => folderPath ? async (signal: AbortSignal) => {
    await new Promise((resolve) => window.setTimeout(resolve, 250));
    signal.throwIfAborted();
    return checkLocalFolder(folderPath, signal);
  } : null, [folderPath]);
  const { data: verifiedFolder, loading: checkingFolder, error: folderError } = useAsyncResource(checkFolder);
  const folderReady = Boolean(verifiedFolder?.current && folderPath);
  const nameReady = newName.trim().length > 0;

  useEffect(() => {
    loadProjects();
  }, [loadProjects]);

  useEffect(() => {
    let current = true;
    guidedTaskEnabled().then((enabled) => { if (current) setGuided(enabled); }).catch(() => undefined);
    return () => { current = false; };
  }, []);

  const handleCreate = async () => {
    if (nameReady && folderReady && !loading) {
      try {
        const proj = await createProject(newName.trim(), newDesc.trim(), newDataRoot.trim());
        if (guidedMode) {
          try {
            await startGuidedTask(proj.id, guidedMode, proj.revision);
            await selectProject(proj);
          } catch (failure) {
            setSetupError(`Project created, but guided setup needs attention. ${formatApiError(failure)}`);
            setShowCreate(false);
            return;
          }
        }
        setNewName('');
        setNewDesc('');
        setNewDataRoot('');
        setFolderPickerOpen(false);
        setShowCreate(false);
        navigate(`/projects/${proj.id}/${guidedMode ? "task" : "flow"}`);
      } catch {
        // error handled in store
      }
    }
  };

  const handleOpen = (proj: Project, destination: 'flow' | 'task' | 'data' | 'runs' | 'package' = 'flow') => {
    if (useStore.getState().project?.id !== proj.id) void selectProject(proj);
    navigate(`/projects/${proj.id}/${destination}`);
  };

  const handleHistoryChanged = async (updated: Project) => {
    if (useStore.getState().project?.id === updated.id) {
      await selectProject(updated);
    }
    await loadProjects();
  };

  const beginGuidedProject = (mode: GuidedTaskMode) => {
    setGuidedMode(mode);
    setNewName(mode === 'example' ? 'Finger-tapping example' : '');
    setSetupError('');
    setShowCreate(true);
  };

  const browseLocalFolder = async (path = '') => {
    setLocalFolderLoading(true);
    setLocalFolderError('');
    try {
      const result = await listLocalFolders(path);
      setLocalFolderCurrent(result.current);
      setLocalFolderParent(result.parent);
      setLocalFolders(result.folders);
    } catch (err) {
      setLocalFolderError(formatApiError(err));
      setLocalFolders([]);
    } finally {
      setLocalFolderLoading(false);
    }
  };

  const openFolderPicker = async () => {
    setFolderPickerOpen(true);
    await browseLocalFolder(verifiedFolder?.current || '');
  };

  useEffect(() => {
    if (folderPickerOpen) folderPickerTitle.current?.focus();
  }, [folderPickerOpen]);

  const closeFolderPicker = () => {
    setFolderPickerOpen(false);
    folderPickerTrigger.current?.focus();
  };

  const useSelectedFolder = () => {
    if (!localFolderCurrent) return;
    setNewDataRoot(localFolderCurrent);
    closeFolderPicker();
  };

  const guidedActions = (
    <>
      <button className="ghost-button" onClick={() => beginGuidedProject('example')}>Set up the example</button>
      <button className="ghost-button" onClick={() => beginGuidedProject('own')}>Analyze my data</button>
    </>
  );

  return (
    <div className="page project-workspace work-page">
      <section className="page-header">
        <div>
          <span className="page-kicker">Workspace</span>
          <h2>Projects</h2>
        </div>
        <div className="project-actions">
          {guided && !showCreate && detailProject && guidedActions}
          <button
            className={showCreate ? 'ghost-button' : 'primary-button'}
            onClick={() => { setGuidedMode(null); setSetupError(''); setShowCreate(!showCreate); }}
          >
            {showCreate ? 'Cancel' : '+ New project'}
          </button>
        </div>
      </section>

      {setupError && <p role="alert">{setupError}</p>}
      {guided && !showCreate && !detailProject && (
        <section className="workflow-panel project-intro">
          <h3>Get started with a task analysis</h3>
          <p>Work from BIDS-NIRS recordings to a task contrast, with checks as you go.</p>
          <div className="project-actions">{guidedActions}</div>
        </section>
      )}
      {showCreate && guidedMode === 'example' && (
        <p>Download and extract the <a href="https://doi.org/10.5281/zenodo.5529797">finger-tapping data</a>,
          then select the extracted BIDS-NIRS folder below.</p>
      )}

      {showCreate && (
        <form className="create-project" onSubmit={(event) => { event.preventDefault(); void handleCreate(); }}>
          <div className="create-project-fields">
            <section className={`create-step-card ${nameReady ? 'complete' : 'active'}`}>
              <div className="create-step-index">1</div>
              <div className="create-step-body">
                <div className="create-step-heading">
                  <h3>Project name</h3>
                  <span>{nameReady ? 'Ready' : 'Required'}</span>
                </div>
                <input
                  type="text"
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                  placeholder="Project name"
                  aria-label="Project name"
                  autoFocus
                />
              </div>
            </section>

            <section className={`create-step-card ${folderReady ? 'complete' : 'active'}`}>
              <div className="create-step-index">2</div>
              <div className="create-step-body">
                <div className="create-step-heading">
                  <h3>Project data folder</h3>
                  <span>{folderReady ? 'Available' : folderError ? 'Unavailable' : checkingFolder ? 'Checking' : 'Required'}</span>
                </div>
                <div className={`folder-select-card ${folderReady ? 'resolved' : folderError ? 'unavailable' : 'empty'}`}>
                  <div className="folder-select-main">
                    <span className="folder-select-label">
                      {folderReady ? 'Data folder ready' : 'Project data folder'}
                    </span>
                    {folderReady && <code>{verifiedFolder?.current}</code>}
                    <span className="folder-select-message" role="status">
                      {checkingFolder ? 'Checking whether the server can read this folder…' : folderReady ? 'The server can read this folder.' : 'Choose a folder the server can read, or enter its full path on the server.'}
                    </span>
                  </div>
                  <button
                    ref={folderPickerTrigger}
                    type="button"
                    className="ghost-button compact"
                    onClick={openFolderPicker}
                    aria-label={folderReady ? 'Change data folder' : 'Choose data folder'}
                  >
                    <FolderOpen size={14} /> {folderReady ? 'Change' : 'Choose'}
                  </button>
                </div>
                <label className="create-path-input">
                  <span>Data folder path</span>
                  <input
                    type="text"
                    value={newDataRoot}
                    onChange={(e) => setNewDataRoot(e.target.value)}
                    aria-invalid={Boolean(folderError)}
                    aria-describedby={folderError ? 'new-project-folder-error' : undefined}
                  />
                </label>
                {folderError && <p id="new-project-folder-error" className="folder-error" role="alert">{folderError}</p>}
                <p className="folder-upload-note">
                  Choose a folder under Available roots. Processing runs on the server.
                </p>
                {folderPickerOpen && (
                  <section className="local-folder-picker" aria-labelledby="local-folder-picker-title"
                    onKeyDown={(event) => { if (event.key === 'Escape') closeFolderPicker(); }}>
                    <header className="local-folder-picker-title">
                      <h4 id="local-folder-picker-title" ref={folderPickerTitle} tabIndex={-1}>Browse data folders</h4>
                      <button type="button" className="icon-button compact" onClick={closeFolderPicker}
                        aria-label="Close folder browser" title="Close folder browser"><X size={16} aria-hidden="true" /></button>
                    </header>
                    <div className="folder-browser-header">
                      <button
                        type="button"
                        className="ghost-button compact"
                        onClick={() => browseLocalFolder(localFolderParent)}
                        disabled={!localFolderCurrent || localFolderLoading}
                        aria-label="Up one folder"
                        title={localFolderCurrent ? 'Up one folder' : 'Choose an available root first'}
                      >
                        <ChevronLeft size={14} aria-hidden="true" /> Up
                      </button>
                      <div className="local-folder-location"><span>Current location</span>
                        <code>{localFolderCurrent || 'Available roots'}</code></div>
                    </div>
                    {localFolderError && <div className="error-message" role="alert">{localFolderError}</div>}
                    {localFolderLoading && <div className="inline-loading" role="status"><Loader2 size={16} className="spin" aria-hidden="true" /> Loading folders…</div>}
                    {!localFolderError && !localFolderLoading && localFolders.length === 0 && <div className="panel-state">No subfolders here.</div>}
                    <div className="folder-list local-folder-list">
                      {localFolders.map((folder) => (
                        <button
                          type="button"
                          key={folder.path}
                          className="folder-list-item"
                          disabled={localFolderLoading}
                          onClick={() => browseLocalFolder(folder.path)}
                        >
                          <FolderOpen size={14} />
                          <span>{folder.name}</span>
                          <small>{folder.path}</small>
                        </button>
                      ))}
                    </div>
                    <button
                      type="button"
                      className="primary-button"
                      onClick={useSelectedFolder}
                      disabled={!localFolderCurrent || localFolderLoading || Boolean(localFolderError)}
                    >
                      Use this folder
                    </button>
                  </section>
                )}
              </div>
            </section>

            <section className="create-step-card">
              <div className="create-step-index">3</div>
              <div className="create-step-body">
                <div className="create-step-heading">
                  <h3>Description</h3>
                  <span>Optional</span>
                </div>
                <input
                  type="text"
                  value={newDesc}
                  onChange={(e) => setNewDesc(e.target.value)}
                  placeholder="Description"
                  aria-label="Description"
                />
              </div>
            </section>
          </div>
          <button
            className="primary-button"
            type="submit"
            disabled={!nameReady || !folderReady || loading}
            title={!nameReady ? 'Enter a project name first' : !folderReady ? 'Choose an available data folder before creating the project' : undefined}
          >
            {loading ? 'Creating…' : 'Create'}
          </button>
        </form>
      )}

      {loading && projects.length === 0 && (
        <div className="loading-state">Loading projects…</div>
      )}

      {detailProject ? (
        <div className="project-browser">
          <ul className="project-list" aria-label="Project list">
            {projects.map((item) => (
              <li key={item.id}>
                <button
                  type="button"
                  className="project-card"
                  aria-pressed={detailProject.id === item.id}
                  aria-controls="project-detail"
                  onClick={() => setDetailProjectId(item.id)}
                >
                  <span className="project-card-info">
                    <strong>{item.name}</strong>
                    <small><code>{item.id.slice(0, 8)}</code> · Revision {item.revision}</small>
                  </span>
                  <ChevronRight size={16} aria-hidden="true" />
                </button>
              </li>
            ))}
          </ul>

          <section id="project-detail" className="project-detail" aria-labelledby="project-detail-title">
            <div className="project-overview">
              <header className="project-overview-heading">
                <h3 id="project-detail-title">{detailProject.name}</h3>
                <button className="primary-button" onClick={() => handleOpen(detailProject, guideStatus.data?.active ? 'task' : 'flow')}>
                  <Boxes size={16} aria-hidden="true" /> {guideStatus.data?.active ? 'Continue guided analysis' : 'Open project'}
                </button>
              </header>
              {detailProject.description && <p className="project-description">{detailProject.description}</p>}

              <div className="project-actions" role="group" aria-label="Project shortcuts">
                {guideStatus.data?.active && (
                  <button className="ghost-button" onClick={() => handleOpen(detailProject)}>Open expert Flow</button>
                )}
                <button className="ghost-button" onClick={() => handleOpen(detailProject, 'data')}>
                  <Database size={14} aria-hidden="true" /> Data
                </button>
                <button className="ghost-button" onClick={() => handleOpen(detailProject, 'runs')}>
                  <Play size={14} aria-hidden="true" /> Runs
                </button>
                <button className="ghost-button" onClick={() => handleOpen(detailProject, 'package')}>
                  <Download size={14} aria-hidden="true" /> Export
                </button>
              </div>
              {guideStatus.loading && <p className="inline-loading" role="status"><Loader2 size={16} className="spin" aria-hidden="true" /> Checking guided analysis…</p>}
              {guideStatus.error && (
                <div className="project-guide-status">
                  <p role="alert">Could not load guided analysis. You can still open the expert Flow.</p>
                  <button type="button" className="ghost-button compact" onClick={() => setRetryGuide((count) => count + 1)}>Retry guided analysis</button>
                </div>
              )}

              <dl className="project-facts">
                <div>
                  <dt>Full ID</dt>
                  <dd><code>{detailProject.id}</code></dd>
                </div>
                {detailProject.flow_id && (
                  <div>
                    <dt>Flow ID</dt>
                    <dd><code>{detailProject.flow_id}</code></dd>
                  </div>
                )}
                <div>
                  <dt>Storage</dt>
                  <dd className="project-storage-value" data-integrity={detailProject.integrity_status}>
                    <ShieldCheck size={15} aria-hidden="true" />
                    <span>{detailProject.integrity_status === 'verified' ? 'Verified' : detailProject.integrity_status === 'failed' ? 'Integrity failed' : 'Not yet verified'} .fnirsflow bundle · revision {detailProject.revision}</span>
                  </dd>
                </div>
              </dl>

              <dl className="project-facts project-paths">
                {detailProject.data_root && (
                  <div>
                    <dt>Data folder</dt>
                    <dd><code>{detailProject.data_root}</code></dd>
                  </div>
                )}
                <div>
                  <dt>Project file</dt>
                  <dd className="project-package-path">
                    <code>{detailProject.package_path}</code>
                    <CopyPathButton path={detailProject.package_path} label="Copy project package path" />
                  </dd>
                </div>
              </dl>

              {detailProject.integrity_error && (
                <div className="project-integrity-error" role="alert">{detailProject.integrity_error}</div>
              )}
            </div>

            <ProjectHistoryPanel
              key={detailProject.id}
              projectId={detailProject.id}
              projectName={detailProject.name}
              onProjectChanged={handleHistoryChanged}
            />
          </section>
        </div>
      ) : !loading && !showCreate && !guided && (
        <div className="empty-state project-empty-state">
          <div>
            <h3>No projects yet</h3>
            <p>Create a project to start building a workflow.</p>
          </div>
        </div>
      )}
    </div>
  );
}
