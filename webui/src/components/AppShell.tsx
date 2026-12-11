import { useExecutionProgress } from '../features/execution/useExecutionProgress';
import { useEffect, useCallback, useMemo, useRef, useState } from 'react';
import { Outlet, useLocation, useNavigate, useParams } from 'react-router-dom';
import { useShallow } from 'zustand/react/shallow';
import {
  AlertTriangle,
  Boxes,
  CheckCircle2,
  Circle,
  Database,
  Download,
  FileCheck2,
  FlaskConical,
  FolderKanban,
  Loader2,
  Menu,
  PanelLeftClose,
  Play,
  Save,
  Settings,
  Sparkles,
  X,
} from 'lucide-react';
import { useStore } from '../store';
import { AISettingsDialog } from './AISettingsDialog';
import { getGuidedTask, type Project } from '../api/client';
import { selectProjectStatus } from '../features/project/projectStatus';
import { useAsyncResource } from '../utils/useAsyncResource';

type NavId = 'projects' | 'task' | 'flow' | 'atoms' | 'data' | 'checks' | 'runs' | 'results' | 'compile' | 'package' | 'import' | 'system';

const navItems: Array<{ id: NavId; label: string; icon: typeof FolderKanban }> = [
  { id: 'projects', label: 'Projects', icon: FolderKanban },
  { id: 'task', label: 'Guide', icon: FlaskConical },
  { id: 'flow', label: 'Flow', icon: Boxes },
  { id: 'data', label: 'Data', icon: Database },
  { id: 'checks', label: 'Checks', icon: FileCheck2 },
  { id: 'compile', label: 'Compile', icon: FileCheck2 },
  { id: 'runs', label: 'Runs', icon: Play },
  { id: 'results', label: 'Results', icon: CheckCircle2 },
  { id: 'package', label: 'Export', icon: Download },
  { id: 'atoms', label: 'Atom Library', icon: Boxes },
  { id: 'import', label: 'Import', icon: Download },
  { id: 'system', label: 'System', icon: Settings },
];

export function AppShell() {
  const location = useLocation();
  const navigate = useNavigate();
  const { id: projectId } = useParams();
  const [aiSettingsOpen, setAISettingsOpen] = useState(false);
  const [railExpanded, setRailExpanded] = useState(true);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [wideViewport, setWideViewport] = useState(() => window.matchMedia('(min-width: 1200px)').matches);
  const railToggleRef = useRef<HTMLButtonElement>(null);
  const aiSettingsTriggerRef = useRef<HTMLButtonElement>(null);
  const railLabelsVisible = wideViewport ? railExpanded : drawerOpen;

  const project = useStore((s) => s.project);
  const loading = useStore((s) => s.loading);
  const error = useStore((s) => s.error);
  const clearError = useStore((s) => s.clearError);
  const status = useStore(useShallow(selectProjectStatus));
  const saveFlow = useStore((s) => s.saveFlow);
  const validate = useStore((s) => s.validate);
  const compile = useStore((s) => s.compile);
  const execute = useStore((s) => s.execute);
  useExecutionProgress();
  const readOnly = useStore((s) => s.importStatus?.read_only ?? false);
  const loadGuide = useMemo(() => projectId ? (signal: AbortSignal) => getGuidedTask(projectId, '', signal) : null, [projectId]);
  const { data: guide } = useAsyncResource(loadGuide);

  // Auto-load project when URL has :id
  const selectProject = useStore((s) => s.selectProject);
  const projects = useStore((s) => s.projects);

  useEffect(() => {
    if (projectId && (!project || project.id !== projectId)) {
      const found = projects.find((p: Project) => p.id === projectId);
      if (found) {
        selectProject(found);
      }
    }
  }, [projectId, project, projects, selectProject]);

  useEffect(() => {
    const query = window.matchMedia('(min-width: 1200px)');
    const handleChange = () => {
      setWideViewport(query.matches);
      setDrawerOpen(false);
    };
    query.addEventListener('change', handleChange);
    return () => query.removeEventListener('change', handleChange);
  }, []);

  const getActiveNav = useCallback((): NavId => {
    const path = location.pathname;
    if (path === '/' || path.startsWith('/projects') && !projectId) return 'projects';
    if (path.endsWith('/task')) return 'task';
    if (path.endsWith('/flow')) return 'flow';
    if (path.endsWith('/atoms')) return 'atoms';
    if (path.endsWith('/data')) return 'data';
    if (path.endsWith('/checks')) return 'checks';
    if (path.endsWith('/runs')) return 'runs';
    if (path.endsWith('/results')) return 'results';
    if (path.endsWith('/compile')) return 'compile';
    if (path.endsWith('/package')) return 'package';
    if (path.endsWith('/import')) return 'import';
    if (path.startsWith('/system')) return 'system';
    return 'projects';
  }, [location.pathname, projectId]);

  const activeNav = getActiveNav();
  const inGuide = activeNav === 'task';
  const showExpertControls = Boolean(project && !inGuide && activeNav !== 'projects');
  const aiProjectId = projectId || project?.id;
  const aiFlowPath = aiProjectId ? `/projects/${aiProjectId}/flow` : '';
  const aiAssistOpen = location.pathname === aiFlowPath && new URLSearchParams(location.search).get('ai') === '1';
  const isSuccessNotice = error
    ? [
        'Fork created',
        'Flow saved',
        'AI draft applied',
        'Execution cancelled',
        'Validation passed',
        'Validation completed',
        'Compile complete',
        'Dataset discovered',
        'Example flow loaded',
      ].includes(error.message)
    : false;

  const handleNavClick = (navId: NavId) => {
    if (drawerOpen) closeDrawer();
    if (navId === 'projects') {
      navigate('/projects');
    } else if (navId === 'system') {
      navigate('/system');
    } else {
      const targetProjectId = projectId || project?.id;
      if (targetProjectId) navigate(`/projects/${targetProjectId}/${navId}`);
    }
  };

  const canOpen = (navId: NavId): boolean => {
    if (navId === 'projects' || navId === 'system') return true;
    if (!status.selected) return false;
    return true;
  };

  const toggleAIAssist = () => {
    const params = new URLSearchParams(location.pathname === aiFlowPath ? location.search : '');
    if (aiAssistOpen) params.delete('ai');
    else params.set('ai', '1');
    navigate({ pathname: aiFlowPath, search: params.toString() }, { replace: location.pathname === aiFlowPath });
  };

  const runAndMonitor = () => {
    if (!project) return;
    void execute();
    navigate(`/projects/${project.id}/runs`);
  };

  const closeDrawer = useCallback(() => {
    setDrawerOpen(false);
    railToggleRef.current?.focus();
  }, []);

  const closeAISettings = () => {
    setAISettingsOpen(false);
    requestAnimationFrame(() => aiSettingsTriggerRef.current?.focus());
  };

  useEffect(() => {
    if (!drawerOpen) return;
    const handleEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') closeDrawer();
    };
    window.addEventListener('keydown', handleEscape);
    return () => window.removeEventListener('keydown', handleEscape);
  }, [drawerOpen, closeDrawer]);

  return (
    <div className={`app shell${railLabelsVisible ? ' rail-labeled' : ''}${drawerOpen ? ' rail-drawer-open' : ''}`}>
      <main className="viewport-notice" aria-labelledby="viewport-notice-title">
        <section className="workflow-panel">
          <h1 id="viewport-notice-title">Use a wider browser window</h1>
          <p>fnirs-flow needs a window at least 900 pixels wide. Enlarge this window or open the app on a larger screen.</p>
        </section>
      </main>
      {drawerOpen && <button type="button" className="rail-scrim" onClick={closeDrawer} aria-label="Close navigation menu" tabIndex={-1} />}
      <aside className="app-rail">
        <div className="rail-heading">
          <button className="brand-mark" onClick={() => handleNavClick('projects')} title="Projects" aria-label="Projects">
            <FlaskConical size={20} aria-hidden="true" />
          </button>
          <span className="rail-name">fnirs-flow</span>
          <button
            type="button"
            ref={railToggleRef}
            className="rail-toggle"
            onClick={() => {
              if (wideViewport) setRailExpanded((open) => !open);
              else {
                setDrawerOpen((open) => !open);
                railToggleRef.current?.focus();
              }
            }}
            title={railLabelsVisible ? 'Collapse navigation' : 'Expand navigation'}
            aria-label={railLabelsVisible ? 'Collapse navigation' : 'Expand navigation'}
            aria-expanded={railLabelsVisible}
            aria-controls="app-primary-navigation"
          >
            {railLabelsVisible ? <PanelLeftClose size={18} aria-hidden="true" /> : <Menu size={18} aria-hidden="true" />}
          </button>
        </div>
        <nav id="app-primary-navigation" className="rail-nav" aria-label="Main navigation" tabIndex={-1}>
          {navItems.filter(({ id }) => id !== 'task' || guide?.active || inGuide).map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              type="button"
              className={activeNav === id ? 'active' : ''}
              onClick={() => handleNavClick(id)}
              disabled={!canOpen(id)}
              title={label}
              aria-label={`Navigate to ${label}`}
              aria-current={activeNav === id ? 'page' : undefined}
            >
              <Icon size={18} aria-hidden="true" />
              <span className="rail-label">{label}</span>
            </button>
          ))}
        </nav>
      </aside>

      <section className="app-workbench">
        <header className="flow-toolbar">
          <div className="flow-title-block">
            <span className="toolbar-kicker">fnirs-flow</span>
            <h1>{project ? project.name : 'Project Workspace'}</h1>
          </div>
          {showExpertControls && (
            <div className="toolbar-status-row">
              <div className="workflow-steps" role="group" aria-label="Workflow status">
                <Step label="Flow" done={status.flowSaved} />
                <Step label="Validated" done={status.validated} />
                <Step label="Compiled" done={status.compiled} />
                <Step label="Data" done={status.dataDiscovered} />
                <Step label="Saved results" done={status.executed} />
              </div>
              <div className="toolbar-feedback">
                <div className="toolbar-notice" aria-live="polite" aria-atomic="true">
                  {isSuccessNotice && error && (
                    <>
                      <CheckCircle2 size={17} aria-hidden="true" />
                      <strong title={error.detail}>{error.message}</strong>
                      {error.detail && <span className="visually-hidden">{error.detail}</span>}
                    </>
                  )}
                </div>
                {isSuccessNotice && (
                  <button type="button" className="icon-button compact" onClick={clearError} aria-label="Dismiss" title="Dismiss">
                    <X size={16} aria-hidden="true" />
                  </button>
                )}
              </div>
            </div>
          )}
          <div className="toolbar-actions">
            {showExpertControls && (
              <>
                <button className="ghost-button" onClick={saveFlow} disabled={loading || readOnly} title={readOnly ? 'Fork the imported package before editing' : 'Save flow'}>
                  <Save size={16} aria-hidden="true" /> Save
                </button>
                <button className="ghost-button" onClick={validate} disabled={loading} title="Validate flow" aria-label="Validate flow">
                  {loading ? <Loader2 size={16} className="spin" aria-hidden="true" /> : <FileCheck2 size={16} aria-hidden="true" />}
                  Validate
                </button>
                <button className="ghost-button" onClick={compile} disabled={loading || readOnly} title={readOnly ? 'Fork the imported package before compiling' : 'Compile flow'} aria-label="Compile flow">
                  <Save size={16} aria-hidden="true" /> Compile
                </button>
                <button
                  className="primary-button"
                  onClick={runAndMonitor}
                  disabled={loading || !status.compiled || !status.dataDiscovered || status.hasFatalRisk}
                  title={status.hasFatalRisk ? 'Cannot execute: fatal validation risks detected' : 'Run analysis and open Run Monitor'}
                >
                  <Play size={16} aria-hidden="true" /> Run
                </button>
              </>
            )}
            <div className="toolbar-ai-actions" role="group" aria-label="AI controls">
              <button
                type="button"
                className="ghost-button ai-assist-button"
                aria-expanded={aiAssistOpen}
                onClick={toggleAIAssist}
                disabled={!aiProjectId}
                title={aiProjectId ? 'AI Assist' : 'Open a project to use AI Assist'}
              >
                <Sparkles size={16} aria-hidden="true" /> AI Assist
              </button>
              <button
                ref={aiSettingsTriggerRef}
                type="button"
                className="icon-button"
                onClick={() => { setDrawerOpen(false); setAISettingsOpen(true); }}
                title="AI Settings"
                aria-label="AI Settings"
                aria-haspopup="dialog"
              >
                <Settings size={16} aria-hidden="true" />
              </button>
            </div>
          </div>
        </header>

        {error && (!isSuccessNotice || !showExpertControls) && (
          <div className={`toast-banner ${isSuccessNotice ? 'success' : 'error'}`} role={isSuccessNotice ? 'status' : 'alert'}>
            {isSuccessNotice ? <CheckCircle2 size={17} /> : <AlertTriangle size={17} />}
            <div>
              <strong>{error.message}</strong>
              {error.detail && <span>{error.detail}</span>}
            </div>
            <button type="button" className="icon-button compact" onClick={clearError} aria-label="Dismiss" title="Dismiss">
              <X size={16} aria-hidden="true" />
            </button>
          </div>
        )}

        <main className="app-main">
          <Outlet />
        </main>
      </section>
      {aiSettingsOpen && <AISettingsDialog onClose={closeAISettings} />}
    </div>
  );
}

function Step({ label, done }: { label: string; done: boolean }) {
  return (
    <span className={`workflow-step ${done ? 'done' : ''}`}>
      {done ? <CheckCircle2 size={13} /> : <Circle size={13} />}
      {label}
    </span>
  );
}

// Project loader for /projects/:id routes
export function ProjectLoader() {
  const { id } = useParams();
  const project = useStore((s) => s.project);
  const projects = useStore((s) => s.projects);
  const selectProject = useStore((s) => s.selectProject);
  const loadProjects = useStore((s) => s.loadProjects);

  useEffect(() => {
    if (!id) return;
    if (project && project.id === id) return;

    if (projects.length === 0) {
      loadProjects().then(() => {
        const found = useStore.getState().projects.find((p: Project) => p.id === id);
        if (found) selectProject(found);
      });
    } else {
      const found = projects.find((p: Project) => p.id === id);
      if (found) selectProject(found);
    }
  }, [id, project, projects, selectProject, loadProjects]);

  return <Outlet />;
}
