import { countLabel } from '../utils/wording';
import { useEffect, useState } from 'react';
import { CheckCircle2, ChevronLeft, FolderOpen } from 'lucide-react';
import type { AIAcceptedAdvice, DiscoverResult, Project } from '../api/client';
import { useStore } from '../store';
import { selectDiscoverResult, selectParticipantTableResult } from '../features/data/store';
import { useDataCommands, useDatasetCatalog, useProjectFolders } from '../features/data/useDataWorkspace';
import { RawRecordingPanel } from '../features/data/RawRecordingPanel';
import { selectProject } from '../features/project/store';
import { resultRows, useProjectResults } from '../features/results/useProjectResults';
import { SelectMenu } from '../components/SelectMenu';
import { ParticipantMappingAssistant } from '../features/ai/ParticipantMappingAssistant';
import { useAISettings } from '../features/ai/settings';

const PREVIEW_COLUMN_LIMIT = 12;
const PREVIEW_ROW_LIMIT = 10;
const JOIN_LIST_LIMIT = 12;

const DATA_STEPS = [
  { id: 'dataset', label: 'Dataset' },
  { id: 'participants', label: 'Participants' },
  { id: 'raw', label: 'Raw Recordings' },
  { id: 'join', label: 'Participant matching' },
  { id: 'ready', label: 'Ready' },
] as const;

type DataStep = typeof DATA_STEPS[number]['id'];

interface ProcessedHbRecordPreview {
  fnirs_record_id?: string;
  record_pair_id?: string;
  discovery_status?: string;
  reason_code?: string;
  eligible?: boolean;
  declared_channel_count?: number | null;
  expected_series_fits?: number | null;
}

interface ProcessedHbPreview {
  counts?: { total?: number; eligible?: number; missing?: number };
  records?: ProcessedHbRecordPreview[];
  estimands?: Record<string, { eligible_record_pairs?: number }>;
}

interface ProcessedHbDecisionRow {
  fnirs_record_id?: string;
  stage?: string;
  scope_type?: string;
  scope_id?: string;
  status?: string;
  reason_code?: string;
  observed_value?: string;
  threshold?: string;
  policy_id?: string;
}

function parentFolder(path: string): string {
  const parts = path.split('/').filter(Boolean);
  parts.pop();
  return parts.join('/');
}

function formatMetadataValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return 'blank';
  if (Array.isArray(value)) return value.length ? value.map(formatMetadataValue).join(', ') : 'none';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

export function DataWorkspace() {
  const project = useStore(selectProject);
  return <DataWorkspaceProject key={project?.id} project={project} />;
}

function DataWorkspaceProject({ project }: { project: Project | null }) {
  const aiSettings = useAISettings((state) => state.settings);
  const openingProject = useStore((state) => state.loading);
  const discoverResult = useStore(selectDiscoverResult);
  const participantTableResult = useStore(selectParticipantTableResult);
  const [activeStep, setActiveStep] = useState<DataStep>('dataset');
  const [selectedDataset, setSelectedDataset] = useState('');
  const [datasetPath, setDatasetPath] = useState('');
  const [folderPickerOpen, setFolderPickerOpen] = useState(false);
  const [folderParent, setFolderParent] = useState('');
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [participantPathInput, setParticipantPathInput] = useState<string | null>(null);
  const [idColumn, setIdColumn] = useState('participant_id');
  const [includeColumn, setIncludeColumn] = useState('');
  const [groupColumn, setGroupColumn] = useState('group');
  const [labelColumn, setLabelColumn] = useState('group');
  const [siteColumn, setSiteColumn] = useState('site');
  const [scannerColumn, setScannerColumn] = useState('scanner_id');
  const [covariateColumns, setCovariateColumns] = useState('');
  const [sessionColumn, setSessionColumn] = useState('session');
  const [timepointColumn, setTimepointColumn] = useState('timepoint');
  const [pairIdColumn, setPairIdColumn] = useState('pair_id');
  const [dyadIdColumn, setDyadIdColumn] = useState('dyad_id');
  const [participantRoleColumn, setParticipantRoleColumn] = useState('participant_role');
  const [acceptedMapping, setAcceptedMapping] = useState<{
    projectId: string; path: string; id: string; group: string; label: string; record: AIAcceptedAdvice;
  } | null>(null);
  const [processedRecordFilter, setProcessedRecordFilter] = useState<'all' | 'eligible' | 'missing' | 'excluded'>('all');
  const [processedDecisionFilter, setProcessedDecisionFilter] = useState<'all' | 'pass' | 'warn' | 'fail'>('all');
  const dataRoot = project?.data_root || '';
  const participantTablePaths = discoverResult?.participant_table_paths ?? [];
  const participantPath = participantPathInput ?? participantTablePaths[0] ?? (dataRoot ? 'participants.tsv' : '');
  const { datasets, loading: datasetsLoading, error: catalogError } = useDatasetCatalog(dataRoot);
  const { data: folders, loading: folderLoading, error: folderError } = useProjectFolders(
    project?.id, dataRoot, folderParent, folderPickerOpen,
  );
  const folderEntries = folders?.folders ?? [];
  const { discoverDataset, importParticipants, loading, metadataLoading, error: commandError } = useDataCommands(dataRoot);
  const error = commandError || catalogError;
  const previewColumns = participantTableResult
    ? participantTableResult.columns.slice(0, PREVIEW_COLUMN_LIMIT).map((column) => column.name)
    : [];
  const previewRows = participantTableResult?.preview_rows.slice(0, PREVIEW_ROW_LIMIT) || [];
  const roleEntries = Object.entries(participantTableResult?.column_role_map || {}).filter(([, value]) => {
    if (Array.isArray(value)) return value.length > 0;
    return value !== null && value !== undefined && value !== '';
  });
  const joinPreview = participantTableResult?.validation_report.join_preview;
  const matched = joinPreview?.matched_subjects.length ?? 0;
  const hasErrors = Boolean(participantTableResult?.validation_report.errors.length);
  const ready = matched > 0 && !hasErrors;
  const awaitingRecords = !matched && !discoverResult?.runs && !joinPreview?.unmatched_results.length;
  const nextStep = !participantTableResult
    ? ['Import participant metadata', 'Choose the participant table and check how its IDs match the data.', 'participants'] as const
    : hasErrors
      ? ['Participant table needs attention', 'Review the import errors and correct the table before continuing.', 'join'] as const
      : ready
        ? ['Participant matching complete', `${countLabel(matched, 'participant')} matched. Review the matches before compiling.`, 'join'] as const
        : awaitingRecords
          ? ['No recordings to compare', 'Find recordings in Dataset, then import the participant table again.', 'dataset'] as const
          : ['No participants matched', 'Check the ID column and compare the IDs in Participant matching.', 'join'] as const;
  const flow = useStore((state) => state.flow);
  const processedHb = (((flow.data_semantics as Record<string, unknown>) || {}).branch === 'vendor_processed_hb');
  const processedPreview = (discoverResult as unknown as { processed_hb?: ProcessedHbPreview } | null)?.processed_hb;
  const processedRecords = (processedPreview?.records || []).filter((record) => {
    if (processedRecordFilter === 'eligible') return record.eligible === true;
    if (processedRecordFilter === 'missing') return record.discovery_status === 'missing';
    if (processedRecordFilter === 'excluded') return record.eligible !== true && record.discovery_status !== 'missing';
    return true;
  });
  const { data: qcResults } = useProjectResults(
    processedHb ? project?.id : undefined, 'qc', discoverResult,
  );
  const processedDecisions = resultRows<ProcessedHbDecisionRow>(qcResults, 'exclusion_manifest.csv');
  const displayedDecisions = processedDecisions.filter((row) => (
    processedDecisionFilter === 'all' || row.status === processedDecisionFilter
  ));

  useEffect(() => {
    if (participantTableResult) setActiveStep('join');
    else if (discoverResult) setActiveStep('participants');
    else setActiveStep('dataset');
  }, [discoverResult, participantTableResult]);

  useEffect(() => {
    setDatasetPath(discoverResult?.dataset_path ?? '');
    if (discoverResult?.dataset_id) setSelectedDataset(discoverResult.dataset_id);
  }, [discoverResult]);

  useEffect(() => {
    const roles = participantTableResult?.column_role_map;
    const role = (key: string, fallback: string) =>
      typeof roles?.[key] === 'string' ? roles[key] as string : fallback;
    setParticipantPathInput(participantTableResult?.table_path || null);
    setIdColumn(role('id_column', 'participant_id'));
    setIncludeColumn(role('include_column', ''));
    setGroupColumn(role('group_column', 'group'));
    setLabelColumn(role('label_column', 'group'));
    setSiteColumn(role('site_column', 'site'));
    setScannerColumn(role('scanner_column', 'scanner_id'));
    setCovariateColumns(Array.isArray(roles?.covariate_columns) ? roles.covariate_columns.join(', ') : '');
    setSessionColumn(role('session_column', 'session'));
    setTimepointColumn(role('timepoint_column', 'timepoint'));
    setPairIdColumn(role('pair_id_column', 'pair_id'));
    setDyadIdColumn(role('dyad_id_column', 'dyad_id'));
    setParticipantRoleColumn(role('participant_role_column', 'participant_role'));
  }, [participantTableResult]);

  useEffect(() => {
    setSelectedDataset((current) => (
      datasets.some((dataset) => dataset.id === current)
        ? current
        : datasetsLoading && !dataRoot ? '' : datasets[0]?.id ?? ''
    ));
  }, [dataRoot, datasets, datasetsLoading]);

  const handleDiscover = () => discoverDataset(selectedDataset, datasetPath);
  const handleImportParticipantTable = () => importParticipants(
    participantPath, idColumn.trim() || 'participant_id', includeColumn.trim(), {
      group_column: groupColumn.trim(),
      label_column: labelColumn.trim(),
      ai_assistance: acceptedMapping?.projectId === project?.id && acceptedMapping
        && acceptedMapping.path === participantPath.trim() && acceptedMapping.id === idColumn.trim()
        && acceptedMapping.group === groupColumn.trim() && acceptedMapping.label === labelColumn.trim()
        ? acceptedMapping.record : undefined,
      site_column: siteColumn.trim(),
      scanner_column: scannerColumn.trim(),
      covariate_columns: covariateColumns
        .split(',')
        .map((column) => column.trim())
        .filter(Boolean),
      session_column: sessionColumn.trim(),
      timepoint_column: timepointColumn.trim(),
      pair_id_column: pairIdColumn.trim(),
      dyad_id_column: dyadIdColumn.trim(),
      participant_role_column: participantRoleColumn.trim(),
    },
  );

  if (openingProject && !discoverResult && !participantTableResult) {
    return <div className="page data-import work-page"><p role="status">Loading saved data workspace…</p></div>;
  }

  return (
    <div className="page data-import work-page">
      <section className="page-header">
        <div>
          <span className="page-kicker">Dataset</span>
          <h2>Data workspace</h2>
        </div>
      </section>

      <div className="workflow-stepper data-stepper">
        {DATA_STEPS.map((step, index) => {
          const done = (
            (step.id === 'dataset' && !!discoverResult)
            || (step.id === 'participants' && !!participantTableResult)
            || (step.id === 'join' && !!participantTableResult)
            || (step.id === 'ready' && ready)
          );
          return (
            <button
              key={step.id}
              className={`${activeStep === step.id ? 'active' : ''} ${done ? 'done' : ''}`}
              aria-current={activeStep === step.id ? 'step' : undefined}
              onClick={() => setActiveStep(step.id)}
            >
              {done ? <CheckCircle2 size={14} /> : <span>{index + 1}</span>}
              {step.label}
            </button>
          );
        })}
      </div>

      {error && <div className="error-message">{error}</div>}

      {processedHb && (
        <section className="notice-panel warning processed-hb-preview">
          <div>
            <strong>Vendor-processed Hb manifest join</strong>
            <span>Identity comes only from frozen fnirs_record_id joins. Decisions remain row-specific; there is no allow-all action.</span>
            {processedPreview && (
              <div className="processed-hb-details">
                <div className="metrics-grid compact-metrics">
                  <ProcessedMetric label="Frozen total" value={processedPreview.counts?.total} />
                  <ProcessedMetric label="Eligible" value={processedPreview.counts?.eligible} />
                  <ProcessedMetric label="Missing" value={processedPreview.counts?.missing} />
                  <ProcessedMetric
                    label="Frozen excluded"
                    value={(processedPreview.counts?.total || 0) - (processedPreview.counts?.eligible || 0) - (processedPreview.counts?.missing || 0)}
                  />
                </div>
                <div className="metadata-table-scroll">
                  <table className="artifacts-table">
                    <thead><tr><th>Estimand</th><th>Eligible record pairs</th></tr></thead>
                    <tbody>{Object.entries(processedPreview.estimands || {}).map(([model, count]) => (
                      <tr key={model}><td>{model}</td><td>{count.eligible_record_pairs ?? 0}</td></tr>
                    ))}</tbody>
                  </table>
                </div>
                <div className="processed-hb-filter-row">
                  <label htmlFor="processed-record-filter">Record status</label>
                  <SelectMenu
                    id="processed-record-filter"
                    aria-label="Record status"
                    value={processedRecordFilter}
                    onChange={(value) => setProcessedRecordFilter(value as typeof processedRecordFilter)}
                    options={[
                      { value: 'all', label: 'All' }, { value: 'eligible', label: 'Eligible' },
                      { value: 'missing', label: 'Missing' }, { value: 'excluded', label: 'Frozen excluded' },
                    ]}
                  />
                </div>
                <div className="metadata-table-scroll">
                  <table className="artifacts-table">
                    <thead><tr><th>Record</th><th>Pair</th><th>Discovery</th><th>Eligible</th><th>Reason</th><th>Channels</th><th>Expected fits</th></tr></thead>
                    <tbody>{processedRecords.map((record) => (
                      <tr key={record.fnirs_record_id}>
                        <td>{record.fnirs_record_id || '-'}</td><td>{record.record_pair_id || '-'}</td>
                        <td>{record.discovery_status || '-'}</td><td>{record.eligible ? 'yes' : 'no'}</td>
                        <td>{record.reason_code || '-'}</td><td>{record.declared_channel_count ?? '-'}</td>
                        <td>{record.expected_series_fits ?? '-'}</td>
                      </tr>
                    ))}</tbody>
                  </table>
                </div>
                {processedDecisions.length > 0 && (
                  <>
                    <div className="processed-hb-filter-row">
                      <label htmlFor="processed-decision-filter">Header / QC decisions</label>
                      <SelectMenu
                        id="processed-decision-filter"
                        aria-label="Header / QC decisions"
                        value={processedDecisionFilter}
                        onChange={(value) => setProcessedDecisionFilter(value as typeof processedDecisionFilter)}
                        options={[
                          { value: 'all', label: 'All' }, { value: 'pass', label: 'Pass' },
                          { value: 'warn', label: 'Warn' }, { value: 'fail', label: 'Fail' },
                        ]}
                      />
                    </div>
                    <div className="metadata-table-scroll">
                      <table className="artifacts-table">
                        <thead><tr><th>Record</th><th>Stage / scope</th><th>Status</th><th>Reason</th><th>Observed / threshold</th><th>Policy</th></tr></thead>
                        <tbody>{displayedDecisions.map((row, index) => (
                          <tr key={`${row.fnirs_record_id}-${row.stage}-${row.scope_id}-${row.reason_code}-${index}`}>
                            <td>{row.fnirs_record_id || '-'}</td><td>{[row.stage, row.scope_type, row.scope_id].filter(Boolean).join(' / ')}</td>
                            <td>{row.status || '-'}</td><td>{row.reason_code || '-'}</td>
                            <td>{row.observed_value || '-'} / {row.threshold || '-'}</td><td>{row.policy_id || '-'}</td>
                          </tr>
                        ))}</tbody>
                      </table>
                    </div>
                  </>
                )}
              </div>
            )}
          </div>
        </section>
      )}

      {activeStep === 'dataset' && (
        <section className="workflow-panel">
          <div className="section-heading">
            <div>
              <h3>Find recordings</h3>
              <p className="muted">Choose a dataset source, then discover files from the project data folder.</p>
            </div>
            <button className="primary-button" onClick={handleDiscover} disabled={!selectedDataset || loading}>
              {loading ? 'Discovering…' : 'Find recordings'}
            </button>
          </div>
          {datasetsLoading && <div className="panel-state">Loading registered datasets…</div>}
          <div className="dataset-list">
            {datasets.map((ds) => (
              <div
                key={ds.id}
                role="button"
                tabIndex={0}
                className={`dataset-card ${selectedDataset === ds.id ? 'selected' : ''}`}
                onClick={() => setSelectedDataset(ds.id)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    setSelectedDataset(ds.id);
                  }
                }}
              >
                <h4>{ds.name}</h4>
                <p>{ds.description}</p>
              </div>
            ))}
          </div>
          <div className="metadata-grid dataset-root-grid">
            <label>
              Dataset folder
              <input
                value={datasetPath}
                onChange={(event) => setDatasetPath(event.target.value.replace(/\\/g, '/'))}
                placeholder="Relative to the project data folder. Leave blank to use that folder."
              />
            </label>
          </div>
          <div className="project-folder-browser">
            <div className="folder-browser-toolbar">
              <button
                className="ghost-button compact"
                onClick={() => setFolderPickerOpen((open) => !open)}
                disabled={!project?.data_root}
              >
                <FolderOpen size={14} /> {folderPickerOpen ? 'Hide folders' : 'Browse project folders'}
              </button>
              {datasetPath && <span className="field-hint">Using <code>{datasetPath}</code> under the project data folder.</span>}
            </div>
            {folderPickerOpen && (
              <div className="folder-browser-panel">
                <div className="folder-browser-header">
                  <button
                    className="icon-button"
                    onClick={() => setFolderParent((current) => parentFolder(current))}
                    disabled={!folderParent}
                    title="Up one folder"
                  >
                    <ChevronLeft size={15} />
                  </button>
                  <code>{folderParent || '/'}</code>
                </div>
                {folderLoading && <div className="panel-state">Loading folders…</div>}
                {folderError && <div className="error-message">{folderError}</div>}
                {!folderLoading && folderEntries.length === 0 && <div className="panel-state">No child folders.</div>}
                <div className="folder-list">
                  {folderEntries.map((folder) => (
                    <button
                      key={folder.path}
                      className="folder-list-item"
                      onClick={() => setFolderParent(folder.path)}
                      onDoubleClick={() => {
                        setDatasetPath(folder.path);
                        setFolderPickerOpen(false);
                      }}
                    >
                      <FolderOpen size={14} />
                      <span>{folder.name}</span>
                      <small>{folder.path}</small>
                    </button>
                  ))}
                </div>
                <button
                  className="ghost-button compact"
                  onClick={() => {
                    setDatasetPath(folderParent);
                    setFolderPickerOpen(false);
                  }}
                >
                  Use this folder
                </button>
              </div>
            )}
          </div>
          {discoverResult && <DiscoverySummary result={discoverResult} />}
        </section>
      )}

      {activeStep === 'participants' && (
      <section className="metadata-import workflow-panel">
        <div className="section-heading">
          <div>
            <h3>Import participant metadata</h3>
            <p className="muted">Enter the project-relative path to a CSV or TSV participant table.</p>
          </div>
          <button className="primary-button" onClick={handleImportParticipantTable} disabled={!participantPath.trim() || metadataLoading}>
            {metadataLoading ? 'Importing…' : 'Import table'}
          </button>
        </div>
        <div className="metadata-grid">
          <label>
            Table path
            <input
              value={participantPath}
              onChange={(event) => setParticipantPathInput(event.target.value.replace(/\\/g, '/'))}
              placeholder="participants.csv or participants.tsv"
              list={participantTablePaths.length ? 'discovered-participant-tables' : undefined}
            />
            {participantTablePaths.length > 0 && (
              <datalist id="discovered-participant-tables">
                {participantTablePaths.map((path) => <option key={path} value={path} />)}
              </datalist>
            )}
          </label>
          <label>
            ID column
            <input value={idColumn} onChange={(event) => setIdColumn(event.target.value)} />
          </label>
          <label>
            Include column
            <input
              value={includeColumn}
              onChange={(event) => setIncludeColumn(event.target.value)}
              placeholder="optional"
            />
          </label>
          <label>
            Group column
            <input value={groupColumn} onChange={(event) => setGroupColumn(event.target.value)} />
          </label>
        </div>
        {project && dataRoot && aiSettings.mode === 'openai-compatible' && (
          <ParticipantMappingAssistant key={JSON.stringify([participantPath.trim(), aiSettings])}
            projectId={project.id} path={participantPath.trim()}
            onApply={({ id, group, label }, record) => {
              setIdColumn(id);
              setGroupColumn(group);
              setLabelColumn(label);
              setAcceptedMapping(record ? { projectId: project.id, path: participantPath.trim(), id, group, label, record }
                : null);
              setAdvancedOpen(true);
            }} />
        )}
        <div className="metadata-advanced-toggle">
          <button type="button" className="ghost-button compact" aria-expanded={advancedOpen}
            aria-controls={advancedOpen ? 'participant-advanced-roles' : undefined}
            onClick={() => setAdvancedOpen((open) => !open)}>
            {advancedOpen ? 'Hide advanced column roles' : 'Show advanced column roles'}
          </button>
        </div>
        {advancedOpen && (
        <div className="metadata-grid advanced" id="participant-advanced-roles">
          <label>
            Label column
            <input value={labelColumn} onChange={(event) => setLabelColumn(event.target.value)} />
          </label>
          <label>
            Site column
            <input value={siteColumn} onChange={(event) => setSiteColumn(event.target.value)} />
          </label>
          <label>
            Scanner column
            <input value={scannerColumn} onChange={(event) => setScannerColumn(event.target.value)} />
          </label>
          <label>
            Covariate columns
            <input value={covariateColumns} onChange={(event) => setCovariateColumns(event.target.value)} placeholder="age, sex" />
          </label>
          <label>
            Session column
            <input value={sessionColumn} onChange={(event) => setSessionColumn(event.target.value)} />
          </label>
          <label>
            Timepoint column
            <input value={timepointColumn} onChange={(event) => setTimepointColumn(event.target.value)} />
          </label>
          <label>
            Pair ID column
            <input value={pairIdColumn} onChange={(event) => setPairIdColumn(event.target.value)} />
          </label>
          <label>
            Dyad ID column
            <input value={dyadIdColumn} onChange={(event) => setDyadIdColumn(event.target.value)} />
          </label>
          <label>
            Participant role column
            <input value={participantRoleColumn} onChange={(event) => setParticipantRoleColumn(event.target.value)} />
          </label>
        </div>
        )}
      </section>
      )}

      {activeStep === 'raw' && project && <RawRecordingPanel projectId={project.id} />}

      {activeStep === 'join' && discoverResult && <DiscoverySummary result={discoverResult} />}

      {activeStep === 'join' && participantTableResult && (
        <div className="discovery-result">
          <h3>Participant table</h3>
          <dl>
            <dt>Rows</dt>
            <dd>{participantTableResult.preview_only ? 'At least ' : ''}{participantTableResult.rows}</dd>
            <dt>Columns</dt>
            <dd>{participantTableResult.columns.length}</dd>
            <dt>Matched participants</dt>
            <dd>{participantTableResult.validation_report.join_preview.matched_subjects.length}</dd>
            <dt>Excluded participants</dt>
            <dd>{participantTableResult.validation_report.join_preview.excluded_subjects.length}</dd>
            <dt>File size</dt>
            <dd>{countLabel(Number(participantTableResult.manifest.size_bytes || 0), 'byte')}</dd>
          </dl>
          {participantTableResult.validation_report.errors.length > 0 && (
            <div className="error-message">{participantTableResult.validation_report.errors.join('; ')}</div>
          )}
          {participantTableResult.validation_report.warnings.length > 0 && (
            <div className="warning">{participantTableResult.validation_report.warnings.join('; ')}</div>
          )}

          <div className="metadata-result-block">
            <section className="metadata-subsection">
              <div className="metadata-subsection-heading">
                <h4>Column roles</h4>
                <span>{roleEntries.length} mapped</span>
              </div>
              {roleEntries.length > 0 ? (
                <dl className="role-map-list">
                  {roleEntries.map(([role, value]) => (
                    <div key={role}>
                      <dt>{role}</dt>
                      <dd>{formatMetadataValue(value)}</dd>
                    </div>
                  ))}
                </dl>
              ) : (
                <p className="metadata-empty">No roles returned by the import.</p>
              )}
            </section>

            {joinPreview && (
              <section className="metadata-subsection">
                <div className="metadata-subsection-heading">
                  <h4>Participant matching</h4>
                  <div className="button-group">
                    <span>{joinPreview.join_policy}</span>
                    <button type="button" className="ghost-button compact" onClick={() => {
                      setActiveStep('raw');
                      requestAnimationFrame(() => document.getElementById('raw-recordings-title')?.focus());
                    }}>
                      Inspect raw recordings
                    </button>
                  </div>
                </div>
                <div className="join-preview-grid">
                  {[
                    ['Matched', joinPreview.matched_subjects],
                    ['Results without participant metadata', joinPreview.unmatched_results],
                    ['Participants without data', joinPreview.metadata_without_data],
                    ['Duplicate IDs', joinPreview.duplicate_ids],
                    ['Excluded', joinPreview.excluded_subjects],
                  ].map(([label, values]) => {
                    const items = values as string[];
                    return (
                      <div className="join-preview-group" key={label as string}>
                        <strong>{label as string}</strong>
                        <span>{items.length}</span>
                        {items.length > 0 && (
                          <ul>
                            {items.slice(0, JOIN_LIST_LIMIT).map((item) => (
                              <li key={item}>{item}</li>
                            ))}
                            {items.length > JOIN_LIST_LIMIT && <li>{items.length - JOIN_LIST_LIMIT} more</li>}
                          </ul>
                        )}
                      </div>
                    );
                  })}
                </div>
              </section>
            )}

            <section className="metadata-subsection">
              <div className="metadata-subsection-heading">
                <h4>Columns</h4>
                <span>{participantTableResult.columns.length} total</span>
              </div>
              <div className="metadata-table-scroll">
                <table className="artifacts-table metadata-audit-table">
                  <thead>
                    <tr>
                      <th>Name</th>
                      <th>Type</th>
                      <th>Missing</th>
                      <th>Unique</th>
                      <th>Sensitive</th>
                    </tr>
                  </thead>
                  <tbody>
                    {participantTableResult.columns.map((column) => (
                      <tr key={column.name}>
                        <td>{column.name}</td>
                        <td>{column.inferred_type}</td>
                        <td>{column.missing_count}</td>
                        <td>{column.unique_count}</td>
                        <td>{column.possible_sensitive ? 'yes' : 'no'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>

            {previewColumns.length > 0 && (
              <section className="metadata-subsection">
                <div className="metadata-subsection-heading">
                  <h4>Preview rows</h4>
                  <span>
                    {countLabel(previewRows.length, 'row')}, {previewColumns.length} of {countLabel(participantTableResult.columns.length, 'column')}
                  </span>
                </div>
                <div className="metadata-table-scroll">
                  <table className="artifacts-table metadata-preview-table">
                    <thead>
                      <tr>
                        {previewColumns.map((column) => (
                          <th key={column}>{column}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {previewRows.map((row, index) => (
                        <tr key={`${String(row[previewColumns[0]])}-${index}`}>
                          {previewColumns.map((column) => (
                            <td key={column}>{formatMetadataValue(row[column])}</td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            )}
          </div>
        </div>
      )}

      {activeStep === 'ready' && (
        <section className="workflow-panel ready-panel">
          {ready && <CheckCircle2 size={24} aria-hidden="true" />}
          <div>
            <h3>{nextStep[0]}</h3>
            <p className="muted">{nextStep[1]}</p>
          </div>
          <button className="ghost-button" onClick={() => setActiveStep(nextStep[2])}>
            {nextStep[2] === 'dataset' ? 'Open Dataset' : nextStep[2] === 'participants' ? 'Open Participants' : 'Review matches'}
          </button>
        </section>
      )}
    </div>
  );
}

function ProcessedMetric({ label, value }: { label: string; value?: number }) {
  return (
    <div className="metric">
      <span className="metric-value">{value ?? 0}</span>
      <span className="metric-label">{label}</span>
    </div>
  );
}

function DiscoverySummary({ result }: { result: DiscoverResult }) {
  return (
    <div className="discovery-result">
      <h3>Discovery results</h3>
      <dl>
        <dt>Dataset ID</dt>
        <dd>{result.dataset_id}</dd>
        <dt>Files found</dt>
        <dd>{result.files}</dd>
        <dt>Runs found</dt>
        <dd>{result.runs}</dd>
        <dt>Metadata tables</dt>
        <dd>{result.metadata_tables}</dd>
        <dt>Local folder</dt>
        <dd>{result.local_root}</dd>
        {result.source_url && (
          <>
            <dt>Source URL</dt>
            <dd><a href={result.source_url} target="_blank" rel="noopener noreferrer">{result.source_url}</a></dd>
          </>
        )}
      </dl>

      {result.files === 0 && (
        <div className="warning">
          No files found on the server. Check the dataset folder or download the data from the source URL.
        </div>
      )}
    </div>
  );
}
