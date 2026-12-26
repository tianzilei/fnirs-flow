import axios from 'axios';
import { normalizeFlowPayload, normalizeValidation } from '../features/flow/normalization';
import type * as Generated from './generated';

export { createGeneratedApiClient } from './generated';

const API_BASE = '/api';

const api = axios.create({
  baseURL: API_BASE,
  headers: { 'Content-Type': 'application/json' },
  timeout: 30000,
});

export function formatApiError(error: unknown): string {
  if (axios.isAxiosError(error)) {
    const detail = error.response?.data?.detail ?? error.response?.data;
    if (detail && typeof detail === 'object') {
      if (detail.code === 'DATA_ROOT_NOT_AUTHORIZED') {
        return 'Choose a folder under Available roots, or ask the server administrator to allow this folder. ' +
          '(DATA_ROOT_NOT_AUTHORIZED · FNIRS_ALLOWED_PATH_ROOTS)';
      }
      const code = typeof detail.code === 'string' ? `${detail.code}: ` : '';
      const message = typeof detail.message === 'string' ? detail.message : error.message;
      const action = typeof detail.suggested_action === 'string'
        ? ` Suggested action: ${detail.suggested_action}`
        : '';
      return `${code}${message}${action}`;
    }
    if (typeof detail === 'string') return detail;
  }
  return error instanceof Error ? error.message : String(error);
}

export function isStaleTaskPlan(error: unknown): boolean {
  if (!axios.isAxiosError(error) || error.response?.status !== 409) return false;
  const data = error.response.data;
  return (data?.detail?.code ?? data?.code) === 'TASK_CONFIRMATION_STALE';
}

export function isFlowVersionConflict(error: unknown): boolean {
  return axios.isAxiosError(error) && error.response?.status === 409
    && error.response?.data?.code === 'FLOW_VERSION_CONFLICT';
}

export type Project = Omit<Generated.ProjectRead, 'flow_id' | 'package_path' | 'storage_format' | 'revision' | 'integrity_status' | 'integrity_error'> & {
  flow_id: string;
  package_path: string;
  storage_format: string;
  revision: number;
  integrity_status: string;
  integrity_error?: string | null;
};
export type ProjectStatus = Generated.ProjectStatus & {
  flow_saved: boolean; validated: boolean; compiled: boolean; data_discovered: boolean; executed: boolean;
  flow_revision: number; compiled_revision: number; last_attempt_id: string; last_execution_status: string;
};

export async function getProjectStatus(projectId: string): Promise<ProjectStatus> {
  const { data } = await api.get(`/projects/${projectId}/status`);
  return data;
}

export type ValidationResult = Generated.ValidationResult & {
  errors: string[];
  warnings: string[];
  risks: Array<Record<string, unknown>>;
};
export type CompileResult = Omit<Generated.CompileResult, 'dag_layers'> & {
  dag_layers?: Array<Array<{ id: string; atom_type?: string; operation?: string }>>;
};
export type DiscoverResult = Generated.DiscoverResult & {
  source_url: string; metadata_tables: number; processed_hb?: Record<string, unknown>;
};

export async function listRawRecordings(projectId: string, signal: AbortSignal): Promise<string[]> {
  const { data } = await api.get<string[]>(`/projects/${projectId}/raw-recordings`, { signal });
  return data;
}

export async function getRecordingTimeline(projectId: string, recording: string, params: {
  channel: number; start_s?: number; end_s?: number; smoothing_s?: number;
}, signal: AbortSignal): Promise<Generated.RecordingTimeline> {
  const { data } = await api.get<Generated.RecordingTimeline>(`/projects/${projectId}/raw-recordings/timeline`, {
    params: { recording, ...params }, signal,
  });
  return data;
}

export async function listRecordingAnnotations(
  projectId: string, recording: string, signal: AbortSignal,
): Promise<Generated.RecordingAnnotation[]> {
  const { data } = await api.get<Generated.RecordingAnnotation[]>(`/projects/${projectId}/raw-recordings/annotations`, {
    params: { recording }, signal,
  });
  return data;
}

export async function clusterRecordingChannels(projectId: string, recording: string, window: {
  start_s: number; end_s: number; k?: number;
}, signal: AbortSignal): Promise<Generated.RecordingChannelClusters> {
  const { data } = await api.get<Generated.RecordingChannelClusters>(`/projects/${projectId}/raw-recordings/clusters`, {
    params: { recording, ...window }, signal,
  });
  return data;
}

export async function saveRecordingAnnotation(
  projectId: string, recording: string, id: string, annotation: Generated.RecordingAnnotationWrite,
): Promise<Generated.RecordingAnnotation> {
  const { data } = await api.put<Generated.RecordingAnnotation>(
    `/projects/${projectId}/raw-recordings/annotations/${id}`, annotation, { params: { recording } },
  );
  return data;
}

export async function deleteRecordingAnnotation(
  projectId: string, recording: string, annotation: Generated.RecordingAnnotation,
): Promise<void> {
  await api.delete(`/projects/${projectId}/raw-recordings/annotations/${annotation.id}`, {
    params: { recording, version: annotation.version },
  });
}

export type ProjectDataFolder = Generated.FolderEntry;
export type ProjectDataFolderList = Generated.ProjectDataFolderList & {
  parent: string;
  folders: ProjectDataFolder[];
};
export type LocalFolder = Generated.FolderEntry;
export type LocalFolderList = Generated.LocalFolderList & {
  current: string;
  parent: string;
  folders: LocalFolder[];
};
export type DatasetEntry = Required<Generated.DatasetRead>;

export async function listDatasets(signal?: AbortSignal): Promise<DatasetEntry[]> {
  const { data } = await api.get('/datasets', { signal });
  return data;
}

export async function listProjects(): Promise<Project[]> {
  const { data } = await api.get('/projects');
  return data;
}

export async function getProject(projectId: string): Promise<Project> {
  const { data } = await api.get(`/projects/${projectId}`);
  return data;
}

export async function createProject(name: string, description = '', dataRoot = ''): Promise<Project> {
  const { data } = await api.post('/projects', { name, description, data_root: dataRoot });
  return data;
}

export async function listLocalFolders(path = ''): Promise<LocalFolderList> {
  const { data } = await api.get('/local-folders', {
    params: path ? { path } : {},
  });
  return data;
}

export async function checkLocalFolder(path: string, signal: AbortSignal): Promise<LocalFolderList> {
  const { data } = await api.get<LocalFolderList>('/local-folders', {
    params: { path, check_only: true }, signal,
  });
  return data;
}

export async function getFlow(projectId: string): Promise<Record<string, unknown>> {
  const { data } = await api.get(`/projects/${projectId}/flow`);
  return data;
}

export async function getFlowState(projectId: string): Promise<{ flow: Record<string, unknown>; version: string }> {
  const { data, headers } = await api.get(`/projects/${projectId}/flow`);
  const tag = headers['etag'];
  if (typeof tag !== 'string' || !/^"[^"\\]+"$/.test(tag)) throw new Error('The server did not return a Flow version');
  return { flow: data, version: tag.slice(1, -1) };
}

export async function updateFlow(
  projectId: string, flow: Record<string, unknown>, version: string, updateValidation = false,
): Promise<Omit<Generated.FlowWriteResult, 'validation'> & { validation?: ValidationResult | null }> {
  const { data } = await api.put(`/projects/${projectId}/flow`, { flow, update_validation: updateValidation },
    { headers: { 'If-Match': `"${version}"` } });
  return data.validation == null ? data : { ...data, validation: normalizeValidation(data.validation) };
}

export async function validateFlow(projectId: string): Promise<ValidationResult> {
  const { data } = await api.post(`/projects/${projectId}/validate`);
  return normalizeValidation(data);
}

export async function previewFlowValidation(
  projectId: string, flow: Record<string, unknown>, signal: AbortSignal,
): Promise<ValidationResult> {
  const { data } = await api.post(`/projects/${projectId}/validate-preview`, { flow }, { signal });
  return normalizeValidation(data);
}

export async function getSavedFlowValidation(projectId: string): Promise<
  Omit<Generated.SavedFlowValidation, 'result'> & { result: ValidationResult | null }
> {
  const { data } = await api.get(`/projects/${projectId}/validate`);
  return data.result == null ? data : { ...data, result: normalizeValidation(data.result) };
}

export async function compileFlow(projectId: string): Promise<CompileResult> {
  const { data } = await api.post(`/projects/${projectId}/compile`);
  return data;
}

export async function getCompileResult(projectId: string): Promise<CompileResult> {
  const { data } = await api.get(`/projects/${projectId}/compile`);
  return data;
}

export async function listProjectDataFolders(
  projectId: string, parent = '', signal?: AbortSignal,
): Promise<ProjectDataFolderList> {
  const { data } = await api.get(`/projects/${projectId}/data-folders`, {
    params: parent ? { parent } : {}, signal,
  });
  return data;
}

export async function discoverData(projectId: string, datasetId: string, dataPath?: string): Promise<DiscoverResult> {
  const { data } = await api.post(`/projects/${projectId}/discover-data`, null, {
    params: { dataset_id: datasetId, ...(dataPath ? { data_path: dataPath } : {}) },
    timeout: 120000,
  });
  return data;
}

export async function getDiscoverResult(projectId: string): Promise<DiscoverResult> {
  const { data } = await api.get(`/projects/${projectId}/discover-data`);
  return data;
}

export type ExampleFlowSummary = Generated.ExampleFlowSummary;

export async function listExampleFlows(): Promise<ExampleFlowSummary[]> {
  const { data } = await api.get('/example-flows');
  return data;
}

export async function getExampleFlow(exampleId: string): Promise<Record<string, unknown>> {
  const { data } = await api.get(`/example-flows/${exampleId}`);
  return data;
}

export type ParticipantTableImportResult = Omit<Generated.ParticipantTableImportResult, 'columns' | 'validation_report'> & {
  columns: Array<{ name: string; inferred_type: string; missing_count: number; unique_count: number; possible_sensitive: boolean }>;
  manifest: Record<string, unknown>;
  column_role_map: Record<string, unknown>;
  validation_report: {
    is_valid: boolean;
    errors: string[];
    warnings: string[];
    join_preview: {
      matched_subjects: string[];
      unmatched_results: string[];
      metadata_without_data: string[];
      duplicate_ids: string[];
      excluded_subjects: string[];
      join_policy: string;
    };
  };
  preview_rows: Array<Record<string, unknown>>;
};

export async function getDataWorkspace(projectId: string): Promise<{
  discovery: DiscoverResult | null;
  participant_table: ParticipantTableImportResult | null;
}> {
  const { data } = await api.get(`/projects/${projectId}/data-workspace`);
  return data;
}

export async function importParticipantTable(
  projectId: string,
  payload: {
    path: string;
    table_kind?: 'participant' | 'observation';
    id_column?: string;
    include_column?: string;
    group_column?: string;
    label_column?: string;
    site_column?: string;
    scanner_column?: string;
    covariate_columns?: string[];
    session_column?: string;
    timepoint_column?: string;
    pair_id_column?: string;
    dyad_id_column?: string;
    participant_role_column?: string;
    delimiter?: string;
    encoding?: string;
    ai_assistance?: Generated.AIAcceptedAdvice;
  },
): Promise<ParticipantTableImportResult> {
  const { data } = await api.post(`/projects/${projectId}/participant-table`, payload);
  return data;
}

export type DryRunResult = Generated.DryRunResult & {
  planned_runs: Array<{ run_id: string; status: string; subject: string; session: string; run: string; started_at: string; completed_at: string }>;
  summary: Record<string, unknown>;
};

export async function dryRun(projectId: string): Promise<DryRunResult> {
  const { data } = await api.post(`/projects/${projectId}/dry-run`);
  return data;
}

export type ExecuteResult = Generated.ExecuteResult & {
  attempt_id: string;
  runs: Array<{
    run_id: string;
    status: string;
    subject: string;
    session: string;
    run: string;
    started_at: string;
    completed_at: string;
    atom_results: AtomExecutionSummary[];
    artifacts: ArtifactSummary[];
  }>;
  failure_ids: string[];
};

export type ArtifactSummary = Omit<Generated.ArtifactSummary, 'artifact_id'> & {
  artifact_id: string;
  uri: string;
  path: string;
  resolved_path: string;
  relative_path: string;
  checksum: string;
  exists: boolean;
  atom_id: string;
  step_id: string;
};

export type AtomExecutionSummary = Omit<Generated.AtomResultSummary, 'artifacts' | 'error'> & {
  output_handles: Record<string, unknown>;
  artifacts: ArtifactSummary[];
  warnings: string[];
  error?: string;
};

export type ExecutionJobStatus = 'queued' | 'running' | 'cancelling' | 'completed' | 'partial' | 'failed' | 'cancelled';

export function isExecutionActive(job: { status: string } | null): boolean {
  return job !== null && ['queued', 'running', 'cancelling'].includes(job.status);
}

export type ExecutionJob = Omit<Generated.ExecutionJobRead, 'status' | 'result' | 'error'> & {
  status: ExecutionJobStatus;
  started_at: string;
  completed_at: string;
  result?: ExecuteResult;
  error?: string;
};

export async function executeProject(projectId: string): Promise<ExecutionJob> {
  const { data } = await api.post(`/projects/${projectId}/execute`);
  return data;
}

export async function getExecutionAttempt(projectId: string, attemptId: string, signal?: AbortSignal): Promise<ExecutionJob> {
  const { data } = await api.get(`/projects/${projectId}/attempts/${encodeURIComponent(attemptId)}`, { signal });
  return data;
}

export async function getGuidedExecutionAttempt(projectId: string, attemptId: string, signal?: AbortSignal): Promise<ExecutionJob> {
  const { data } = await api.get(`/projects/${projectId}/guided-task/attempts/${encodeURIComponent(attemptId)}`, { signal });
  return data;
}

export async function listExecutionAttempts(projectId: string): Promise<ExecutionJob[]> {
  const { data } = await api.get(`/projects/${projectId}/attempts`);
  return data;
}

export async function cancelExecutionAttempt(projectId: string, attemptId: string): Promise<ExecutionJob> {
  const { data } = await api.post(`/projects/${projectId}/attempts/${attemptId}/cancel`);
  return data;
}

export type ImportStatus = Generated.ImportStatus & { quarantined_atoms: string[] };

export async function getImportStatus(projectId: string): Promise<ImportStatus> {
  const { data } = await api.get(`/projects/${projectId}/import-status`);
  return data;
}

export async function importPackage(projectId: string, packagePath: string): Promise<Record<string, unknown>> {
  const { data } = await api.post(`/projects/${projectId}/import-package`, null, {
    params: { package_path: packagePath },
  });
  return data;
}

export async function forkProject(projectId: string, forkName: string): Promise<Record<string, unknown>> {
  const { data } = await api.post(`/projects/${projectId}/fork`, null, {
    params: { fork_name: forkName },
  });
  return data;
}

export async function trustAtom(projectId: string, atomId: string): Promise<Record<string, unknown>> {
  const { data } = await api.post(`/projects/${projectId}/trust-atom/${atomId}`);
  return data;
}

export async function relinkData(projectId: string, dataRoot: string): Promise<Record<string, unknown>> {
  const { data } = await api.post(`/projects/${projectId}/relink-data`, null, {
    params: { data_root: dataRoot },
  });
  return data;
}

export type ProjectResults = Generated.ProjectResults & { files: Generated.ResultFile[] };

export async function getProjectResults(
  projectId: string,
  kind: ProjectResults['kind'],
  signal?: AbortSignal,
  runId?: string,
): Promise<ProjectResults> {
  const { data } = await api.get(`/projects/${projectId}/results/${kind}`, {
    signal, params: runId ? { run_id: runId } : undefined,
  });
  return data;
}

export interface ProgressEvent {
  type: string;
  project_id: string;
  [key: string]: unknown;
}

export function subscribeProgress(
  projectId: string,
  onEvent: (event: ProgressEvent) => void,
): () => void {
  const eventSource = new EventSource(`${API_BASE}/projects/${projectId}/progress`);
  eventSource.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data) as ProgressEvent;
      onEvent(data);
    } catch {
      // ignore parse errors
    }
  };
  eventSource.onerror = () => {
    // reconnect will happen automatically
  };
  return () => eventSource.close();
}

export type ExportResult = Generated.ExportResult & {
  profile: string;
  contents: string[];
};

export type ExportPreview = Generated.ExportPreview;
export type ExportOptions = Generated.ExportConfirmation;
export type ConfirmedExport = ExportResult & Pick<Generated.ConfirmedExportResult, 'archive' | 'archive_error'>;

function packageEndpoint(projectId: string, guided: boolean) {
  return `/projects/${projectId}${guided ? '/guided-task' : ''}/export-package`;
}

export async function previewExport(projectId: string, runId: string, signal: AbortSignal, guided = false): Promise<ExportPreview> {
  const scope: Generated.ExportPreviewRequest = runId ? { run_id: runId } : {};
  const { data } = await api.post<ExportPreview>(`${packageEndpoint(projectId, guided)}/preview`, scope, { signal });
  if (data.project_id !== projectId || (data.run_id ?? '') !== runId || !data.review_id || !data.contents?.length) {
    throw new Error('Could not verify the list of files for this selection.');
  }
  return data;
}

export async function exportPackage(projectId: string, options: ExportOptions, guided = false): Promise<ConfirmedExport> {
  const { data } = await api.post<ConfirmedExport>(`${packageEndpoint(projectId, guided)}/confirm`, options);
  return data;
}

export type AtomTemplate = Omit<Generated.AtomTemplate, 'variants'> & {
  input_ports: Generated.PortDescription[];
  output_ports: Generated.PortDescription[];
  evidence_refs: string[];
  parameter_options?: Record<string, unknown[]>;
  parameter_specs?: Record<string, Record<string, unknown>>;
  ports?: Array<Generated.PortDescription & { direction: 'in' | 'out' }>;
  origin?: string;
  reference?: string;
  tags?: string[];
  flow_atom_blueprint?: Record<string, unknown>;
  variants?: AtomTemplate[];
};

export type AtomImportItem = Generated.AtomImportItem;

export type AtomSource = Generated.AtomSource;
export type AtomTestResult = Generated.AtomTestResult;

export async function getLocalAtomTemplate(templateId: string, signal?: AbortSignal) {
  const { data, headers } = await api.get<Record<string, unknown>>('/atom-templates/local', {
    params: { template_id: templateId }, signal,
  });
  const version = headers.etag;
  if (typeof version !== 'string' || !/^"[0-9a-f]{64}"$/.test(version)) {
    throw new Error('The server did not return a template version.');
  }
  return { declaration: data, version };
}

export async function updateLocalAtomTemplate(templateId: string, declaration: unknown, version: string) {
  await api.put('/atom-templates/local', declaration, {
    params: { template_id: templateId }, headers: { 'If-Match': version },
  });
}

export async function deleteLocalAtomTemplate(templateId: string, version: string) {
  await api.delete('/atom-templates/local', {
    params: { template_id: templateId }, headers: { 'If-Match': version },
  });
}

export async function exportAtom(templateId: string): Promise<AtomSource> {
  const { data } = await api.get<AtomSource>('/atom-templates/export', { params: { template_id: templateId } });
  return data;
}

export async function testPythonAtom(projectId: string, content: string, recording: string): Promise<AtomTestResult> {
  const request: Generated.AtomTestRequest = { content, recording: recording || null };
  const { data } = await api.post<AtomTestResult>(`/projects/${projectId}/atom-templates/test`, request, { timeout: 50000 });
  return data;
}

export async function importAtomFile(
  filename: string, content: string, preview: boolean,
  python?: { editing_id?: string; previous_sha256?: string },
): Promise<AtomImportItem[]> {
  const request: Generated.AtomImportRequest = { filename, content, preview, python_source: !!python, ...python };
  const { data } = await api.post<AtomImportItem[]>('/atom-templates/import', request);
  return data;
}

export async function listAtomTemplates(includeLegacy = false): Promise<AtomTemplate[]> {
  const { data } = await api.get('/atom-templates', {
    params: includeLegacy ? { include_legacy: true } : undefined,
  });
  return data;
}

export type EmptyMarkerSpec = Generated.EmptyMarkerSpec;

export async function listEmptyMarkerSpecs(): Promise<EmptyMarkerSpec[]> {
  const { data } = await api.get('/empty-marker-specs');
  return data;
}

export type FlowChecklistSummary = Generated.FlowChecklistSummary;
export type FlowChecklistStep = Required<Generated.FlowChecklistStep>;
export type FlowChecklist = Omit<Generated.FlowChecklist, 'steps'> & { steps: FlowChecklistStep[] };

export async function listFlowChecklists(): Promise<FlowChecklistSummary[]> {
  const { data } = await api.get('/flow-checklists');
  return data;
}

export async function getFlowChecklist(scenarioId: string): Promise<FlowChecklist> {
  const { data } = await api.get(`/flow-checklists/${scenarioId}`);
  return data;
}

export type HealthStatus = Generated.HealthStatus;

export async function getHealth(): Promise<HealthStatus> {
  const { data } = await api.get('/health');
  return data;
}

export type BackendDescription = Omit<Generated.BackendDescription, 'description' | 'dependency_profile_id'> & {
  description: string;
  dependency_profile_id?: string;
};

export async function getBackends(): Promise<BackendDescription[]> {
  const { data } = await api.get('/backends');
  return data;
}

export type SnapshotResult = Generated.ProjectSnapshot;

export type RecommendationDecision = Record<string, unknown> & {
  decision_id: string;
  source_mode: string;
  decision_status: string;
  execution_status: string;
  tier?: string | null;
  reasons?: string[];
};

export async function getProjectRecommendation(projectId: string): Promise<RecommendationDecision> {
  const { data } = await api.get(`/projects/${projectId}/recommendations`);
  return data;
}

export async function confirmProjectRecommendation(
  projectId: string,
  decisionId: string,
  confirmedBy: string,
): Promise<{ decision: RecommendationDecision; supersedes_decision_id: string }> {
  const { data } = await api.post(`/projects/${projectId}/recommendations/${decisionId}/confirm`, { confirmed_by: confirmedBy });
  return data;
}

export async function createProjectRecommendation(
  projectId: string,
  request: Generated.StaticRecommendationRequest,
): Promise<RecommendationDecision> {
  const { data } = await api.post(`/projects/${projectId}/recommendations/static`, request);
  return data;
}

export async function reevaluateProjectRecommendation(
  projectId: string,
  decisionId: string,
): Promise<{ decision: RecommendationDecision; diff: Record<string, unknown> }> {
  const { data } = await api.post(`/projects/${projectId}/recommendations/${decisionId}/reevaluate`);
  return data;
}

export async function createSnapshot(projectId: string): Promise<SnapshotResult> {
  const { data } = await api.post(`/projects/${projectId}/snapshots`);
  return data;
}

export type VersionHistoryEntry = Generated.VersionHistoryEntry;

export async function getVersionHistory(projectId: string, signal?: AbortSignal): Promise<VersionHistoryEntry[]> {
  const { data } = await api.get(`/projects/${projectId}/version-history`, { signal });
  return data;
}

export async function setBundleRevisionLabel(projectId: string, revision: number, label: string | null) {
  await api.put(`/projects/${projectId}/version-history/${revision}/label`, { label });
}

export async function restoreProjectRevision(projectId: string, revision: number, baseRevision: number): Promise<Project> {
  const { data } = await api.post(`/projects/${projectId}/bundle/restore/${revision}`, null, {
    params: { base_revision: baseRevision },
  });
  return data;
}

// --- Design History (FlowVCS) ---

export type AuthorInfo = Required<Generated.AuthorInfo>;
export type DesignCommitLogEntry = Omit<Generated.CommitLogEntry, 'parents' | 'author'> & {
  parents: string[];
  author: AuthorInfo;
  semantic_flow_hash: string;
  message: string;
  created_at: string;
  reason: string;
};
export type BranchInfo = Generated.BranchInfo & { is_current: boolean };

export type DesignHistoryStatus = Omit<Generated.DesignHistoryStatus, 'head' | 'branches'> & {
  head: DesignCommitLogEntry | null;
  branches: BranchInfo[];
  dirty: boolean;
};

export type DiffChange = Omit<Generated.DiffChange, 'node_id' | 'edge_id' | 'path'> & {
  node_id?: string;
  edge_id?: string;
  path?: string;
};
export type DiffResult = Omit<Generated.DiffResult, 'changes'> & { changes: DiffChange[] };

export async function initializeDesignHistory(projectId: string): Promise<{ commit_id: string }> {
  const { data } = await api.post(`/projects/${projectId}/history/initialize`);
  return data;
}

export async function getDesignHistory(projectId: string, signal?: AbortSignal): Promise<DesignHistoryStatus> {
  const { data } = await api.get(`/projects/${projectId}/history`, { signal });
  return data;
}

export async function listDesignCommits(
  projectId: string,
  branch?: string,
  limit = 50,
  offset = 0,
  signal?: AbortSignal,
): Promise<DesignCommitLogEntry[]> {
  const { data } = await api.get(`/projects/${projectId}/history/commits`, {
    params: { branch, limit, offset },
    signal,
  });
  return data;
}

export async function createDesignCommit(
  projectId: string,
  message: string,
  reason = 'manual_design_commit',
): Promise<{ commit_id: string }> {
  const { data } = await api.post(`/projects/${projectId}/history/commits`, { message, reason });
  return data;
}

export async function getDesignDiff(
  projectId: string,
  fromCommit: string,
  toCommit: string,
): Promise<DiffResult> {
  const { data } = await api.get(`/projects/${projectId}/history/diff`, {
    params: { from_commit: fromCommit, to_commit: toCommit },
  });
  return data;
}

export async function createDesignBranch(
  projectId: string,
  name: string,
  fromCommitId?: string,
): Promise<BranchInfo> {
  const { data } = await api.post(`/projects/${projectId}/history/branches`, {
    name,
    from_commit_id: fromCommitId,
  });
  return data;
}

export async function deleteDesignBranch(projectId: string, name: string): Promise<void> {
  await api.delete(`/projects/${projectId}/history/branches/${encodeURIComponent(name)}`);
}

export async function renameDesignBranch(projectId: string, name: string, newName: string): Promise<void> {
  await api.patch(`/projects/${projectId}/history/branches`, { name, new_name: newName });
}

export async function checkoutDesignBranch(
  projectId: string,
  target: string,
): Promise<{ flow: Record<string, unknown>; target: string }> {
  const { data } = await api.post(`/projects/${projectId}/history/checkout`, { target });
  return data;
}

export type MigrationReport = Required<Generated.HistoryMigrationReport>;

export async function migrateDesignHistory(projectId: string): Promise<MigrationReport> {
  const { data } = await api.post(`/projects/${projectId}/history/migrate`);
  return data;
}

// --- AI Draft Review ---

export type AIDraftScenario =
  | 'task'
  | 'resting_state'
  | 'machine_learning'
  | 'real_world'
  | 'hyperscanning'
  | 'multi_site';

export interface AIGenerationMetadata {
  generated_by: string;
  model: string;
  created_at: string;
  input_summary: string;
  assumptions: string[];
  requires_user_confirmation: string[];
  confirmed_parameters: string[];
  confirmed_by: string;
  confirmed_at: string;
  base_flow_version?: string | null;
  confirmed_flow_sha256?: string | null;
  not_used_for_execution: boolean;
  settings?: {
    provider_id?: string;
    provider?: string;
    base_url?: string;
    model?: string;
    organization?: string;
    project?: string;
    temperature?: number;
    max_tokens?: number;
    timeout_seconds?: number;
    api_key_present?: boolean;
    mode?: string;
    endpoint?: string;
    provider_status?: string;
    generation_source?: string;
  };
}

export type AIDraftFlow = Generated.AIDraftFlow & Record<string, unknown> & {
  description: string;
  flow_atoms: Array<Record<string, unknown>>;
  edges: Array<Record<string, unknown>>;
  metadata: { ai_generation: AIGenerationMetadata; [key: string]: unknown };
};
export type GenerateAIDraftRequest = Omit<Generated.GenerateAIDraftRequest, 'scenario' | 'ai_settings'> & {
  scenario: AIDraftScenario;
  ai_settings?: Generated.AIDraftSettings & { mode: 'template' | 'openai-compatible' };
};

export interface DraftReadiness {
  status: 'Ready' | 'Needs Attention' | 'Blocked';
  checks: Array<{ name: string; status: 'pass' | 'warn' | 'fail' | 'skip'; message: string }>;
}

export type AIDraftValidation = Omit<Generated.AIDraftValidation, 'status' | 'errors' | 'warnings' | 'risks' | 'readiness'> & {
  status: 'draft_validated'; errors: string[]; warnings: string[];
  risks: Array<{
    risk_id: string;
    code: string;
    severity: string;
    domain: string;
    message: string;
    suggested_action: string;
  }>;
  readiness: DraftReadiness;
};

export type AIProviderCatalog = Generated.AIProviderCatalog;
export type AIEndpointTestResult = Generated.AIEndpointTestResult;

export async function getAITaskEvents(projectId: string, signal?: AbortSignal): Promise<Generated.AITaskEventCoverage> {
  const { data } = await api.get(`/projects/${projectId}/ai/task-events`, { signal });
  return data;
}

export async function getProjectTaskEvents(projectId: string, signal: AbortSignal): Promise<Generated.AITaskEventCoverage> {
  const { data } = await api.get(`/projects/${projectId}/task-events`, { signal });
  return data;
}

export async function getAIProviderCatalog(signal?: AbortSignal): Promise<AIProviderCatalog> {
  const { data } = await api.get('/ai/provider', { signal });
  return data;
}

export async function importAIProviderFile(file: File, signal?: AbortSignal, preview = false): Promise<AIProviderCatalog> {
  const content = await file.text();
  const { data } = await api.post(preview ? '/ai/provider/preview' : '/ai/provider', content, {
    transformRequest: [(body: string) => body], signal,
  });
  return data;
}

export async function testAIEndpoint(
  request: Generated.AIEndpointTestRequest,
  signal?: AbortSignal,
): Promise<AIEndpointTestResult> {
  const { data } = await api.post('/ai/test-endpoint', request, { signal, timeout: 135000 });
  return data;
}

export async function generateProjectAIDraft(
  projectId: string,
  request: GenerateAIDraftRequest,
): Promise<AIDraftFlow> {
  const timeout = request.ai_settings?.mode === 'openai-compatible' ? 135000 : 30000;
  const { data } = await api.post(`/projects/${projectId}/ai/draft-flow`, request, { timeout });
  return readSavedCandidate(projectId, data.flow_id);
}

export async function reviewSavedAIFlow(projectId: string, version: string): Promise<AIDraftFlow> {
  const { data } = await api.post(`/projects/${projectId}/ai/review-saved-flow`, null, {
    headers: { 'If-Match': `"${version}"` },
  });
  return readSavedCandidate(projectId, data.flow_id);
}

async function readSavedCandidate(projectId: string, draftId: string): Promise<AIDraftFlow> {
  const draft = await getProjectAIDraft(projectId);
  if (!draft || draft.flow_id !== draftId) throw new Error('The pending draft changed. Reopen AI Assist to review it.');
  return draft;
}

export async function getProjectAIDraft(projectId: string): Promise<AIDraftFlow | null> {
  try {
    const { data } = await api.get(`/projects/${projectId}/ai/draft`);
    return normalizeFlowPayload(data.draft) as AIDraftFlow;
  } catch (error) {
    if (axios.isAxiosError(error) && error.response?.status === 404) return null;
    throw error;
  }
}

export async function validateProjectAIDraft(projectId: string): Promise<AIDraftValidation> {
  const { data } = await api.post(`/projects/${projectId}/ai/validate-draft`);
  return data;
}

export async function confirmProjectAIDraft(
  projectId: string,
  confirmedParameters: string[],
  confirmedBy: string,
  draftId: string,
): Promise<Partial<Generated.AIDraftConfirmed>> {
  const { data } = await api.post(`/projects/${projectId}/ai/confirm-draft`, {
    draft_id: draftId,
    confirmed_parameters: confirmedParameters,
    confirmed_by: confirmedBy,
  });
  return data;
}

export async function discardProjectAIDraft(projectId: string, draftId: string): Promise<void> {
  await api.delete(`/projects/${projectId}/ai/draft`, { params: { draft_id: draftId } });
}

export type AIParticipantAdvice = Generated.AIParticipantAdvice;
export type AIAtomParameterAdvice = Generated.AIAtomParameterAdvice;
export type AIAcceptedAdvice = Generated.AIAcceptedAdvice;

export async function suggestParticipantMapping(
  projectId: string,
  request: Generated.AIParticipantMappingRequest,
  signal: AbortSignal,
): Promise<AIParticipantAdvice> {
  const { data } = await api.post(`/projects/${projectId}/ai/participant-mapping`, request, { signal, timeout: 135000 });
  return data;
}

export async function suggestAtomParameters(
  projectId: string,
  request: Generated.AIAtomParameterRequest,
  signal: AbortSignal,
): Promise<AIAtomParameterAdvice> {
  const { data } = await api.post(`/projects/${projectId}/ai/atom-parameters`, request, { signal, timeout: 135000 });
  return data;
}

export type GuidedTaskMode = Generated.GuidedTaskStart['mode'];
export type GuidedTaskStatus = Required<Generated.GuidedTaskStatus>;
export type GuidedTaskChoice = Generated.GuidedTaskChoice;
export type TaskPlan = Generated.TaskPlan;
export type TaskConfirmation = Generated.TaskConfirmation;

export async function guidedTaskEnabled(): Promise<boolean> {
  const { data } = await api.get('/guided-task');
  return data.enabled === true;
}

export async function startGuidedTask(projectId: string, mode: GuidedTaskMode, revision: number): Promise<GuidedTaskStatus> {
  const { data } = await api.post(`/projects/${projectId}/guided-task`, { mode, revision });
  return data;
}

export async function getGuidedTask(projectId: string, recordId = '', signal?: AbortSignal): Promise<GuidedTaskStatus> {
  const { data } = await api.get(`/projects/${projectId}/guided-task`, {
    params: { record_id: recordId }, timeout: 90000, signal,
  });
  return data;
}

export async function bindGuidedTask(projectId: string, revision: number): Promise<GuidedTaskStatus> {
  const { data } = await api.post(`/projects/${projectId}/guided-task/bind`, { revision }, { timeout: 90000 });
  return data;
}

export async function prepareGuidedTask(
  projectId: string, choice: Generated.GuidedPrepareRequest,
): Promise<Generated.GuidedPlanReceipt> {
  const { data } = await api.post(`/projects/${projectId}/guided-task/prepare`, choice, { timeout: 90000 });
  return data;
}

export async function getGuidedPlan(projectId: string, signal?: AbortSignal): Promise<Generated.GuidedPlanReceipt> {
  const { data } = await api.get(`/projects/${projectId}/guided-task/plan`, { timeout: 90000, signal });
  return data;
}

export async function getGuidedConfirmation(
  projectId: string, signal?: AbortSignal,
): Promise<Generated.GuidedConfirmationRead> {
  const { data } = await api.get(`/projects/${projectId}/guided-task/confirmation`, { timeout: 90000, signal });
  return data;
}

export async function confirmGuidedPlan(
  projectId: string, plan: TaskPlan, approvedBy: string,
): Promise<Generated.GuidedConfirmationReceipt> {
  const approval: Generated.TaskApprovalRequest = {
    plan_id: plan.plan_id, preview_record_id: plan.preview_record_id,
    formal_record_ids: plan.formal_record_ids, approved_by: approvedBy,
  };
  const { data } = await api.post(`/projects/${projectId}/guided-task/confirmation`, approval, {
    timeout: 90000,
  });
  return data;
}

export type TaskPreview = Generated.TaskPreviewRead;

export async function listTaskPreviews(projectId: string): Promise<TaskPreview[]> {
  const { data } = await api.get(`/projects/${projectId}/guided-task/previews`);
  return data;
}

export async function startTaskPreview(
  projectId: string, recordId: string, confirmationId: string, idempotencyKey: string,
): Promise<TaskPreview> {
  const { data } = await api.post(`/projects/${projectId}/guided-task/previews`, {
    record_id: recordId, confirmation_id: confirmationId, idempotency_key: idempotencyKey,
  }, { timeout: 90000 });
  return data;
}

export async function startGuidedRun(projectId: string, request: Generated.GuidedRunRequest): Promise<ExecutionJob> {
  const { data } = await api.post(`/projects/${projectId}/guided-task/runs`, request, { timeout: 90000 });
  return data;
}

export async function getTaskPreview(projectId: string, attemptId: string, signal?: AbortSignal): Promise<TaskPreview> {
  const { data } = await api.get(`/projects/${projectId}/guided-task/previews/${attemptId}`, { signal });
  return data;
}

export async function cancelTaskPreview(projectId: string, attemptId: string): Promise<TaskPreview> {
  const { data } = await api.post(`/projects/${projectId}/guided-task/previews/${attemptId}/cancel`);
  return data;
}

export function taskPreviewArtifactUrl(projectId: string, attemptId: string, relativePath: string): string {
  return `/api/projects/${projectId}/guided-task/previews/${attemptId}/artifact?path=${encodeURIComponent(relativePath)}`;
}

export async function getTaskPreviewTimeline(
  projectId: string, attemptId: string, window: { start_s: number; end_s?: number; offset: number }, signal: AbortSignal,
): Promise<Generated.PreviewTimelinePage> {
  const { data } = await api.get(`/projects/${projectId}/guided-task/previews/${attemptId}/timeline`, {
    params: window, signal,
  });
  return data;
}
