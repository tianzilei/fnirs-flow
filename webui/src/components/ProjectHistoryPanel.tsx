import { type ReactNode, useId, useRef, useState } from 'react';
import { Archive, ChevronRight, GitBranch, type LucideIcon } from 'lucide-react';
import { formatApiError, getProject, type Project } from '../api/client';
import { BundleRecoveryPanel } from './BundleRecoveryPanel';
import { DesignHistoryPanel } from './DesignHistoryPanel';

export interface HistoryControls {
  projectId: string;
  refreshKey: number;
  busy: boolean;
  setNotice: (message: string) => void;
  runChange: (change: () => Promise<Project | void>, updateProject?: boolean) => Promise<void>;
}

interface ProjectHistoryPanelProps {
  projectId: string;
  projectName: string;
  onProjectChanged: (project: Project) => Promise<void>;
}

export function ProjectHistoryPanel({ projectId, projectName, onProjectChanged }: ProjectHistoryPanelProps) {
  const [refreshKey, setRefreshKey] = useState(0);
  const [busy, setBusy] = useState(false);
  const [updateError, setUpdateError] = useState('');
  const [notice, setNotice] = useState('');
  const changing = useRef(false);

  function refresh() {
    setUpdateError('');
    setRefreshKey((key) => key + 1);
  }

  async function runChange(change: () => Promise<Project | void>, updateProject = true) {
    if (changing.current) return;
    changing.current = true;
    setBusy(true);
    setUpdateError('');
    try {
      const project = await change();
      refresh();
      if (updateProject) {
        try {
          await onProjectChanged(project ?? await getProject(projectId));
        } catch (error) {
          setUpdateError(`History updated. Could not refresh the project details. ${formatApiError(error)}`);
        }
      }
    } finally {
      changing.current = false;
      setBusy(false);
    }
  }

  const controls = { projectId, refreshKey, busy, runChange, setNotice };
  return (
    <section className="project-history">
      <header className="project-history-header">
        <h3>Project History</h3>
        <button type="button" className="ghost-button compact" onClick={refresh} disabled={busy}>
          Refresh
        </button>
      </header>
      {updateError && <p className="history-error" role="alert">{updateError}</p>}
      {notice && <p className="history-success" role="status">{notice}</p>}
      <ul className="project-history-groups" aria-label="Project history categories">
        <HistoryGroup name="Design History" icon={GitBranch}>
          <DesignHistoryPanel {...controls} projectName={projectName} />
        </HistoryGroup>
        <HistoryGroup name="Restore a project revision" icon={Archive}>
          <BundleRecoveryPanel {...controls} />
        </HistoryGroup>
      </ul>
    </section>
  );
}

function HistoryGroup({ name, icon: Icon, children }: { name: string; icon: LucideIcon; children: ReactNode }) {
  const [open, setOpen] = useState(true);
  const contentId = useId();
  return (
    <li className="history-group">
      <h4>
        <button
          type="button"
          className="history-disclosure history-group-toggle"
          aria-expanded={open}
          aria-controls={contentId}
          onClick={() => setOpen(!open)}
        >
          <ChevronRight size={15} aria-hidden="true" />
          <Icon size={16} aria-hidden="true" />
          {name}
        </button>
      </h4>
      <div id={contentId} hidden={!open} className="history-group-content">{children}</div>
    </li>
  );
}
