import { useState, type ReactNode } from 'react';
import { CheckCircle2, Loader2 } from 'lucide-react';
import { Link, useParams } from 'react-router-dom';
import * as api from '../api/client';
import { isSuccessfulRun } from '../features/execution/store';
import { GuidedPreviewTimeline } from '../features/execution/GuidedPreviewTimeline';
import { useGuidedTask } from '../features/guided-task/useGuidedTask';
import { SelectMenu } from '../components/SelectMenu';

const GUIDE_STEPS = ['Find recordings', 'Prepare plan', 'Preview one recording', 'Formal analysis'];

export function GuidedTask() {
  const { id = '' } = useParams();
  return <GuidedTaskProject key={id} projectId={id} />;
}

function GuidedTaskProject({ projectId }: { projectId: string }) {
  const {
    task, record, positive, setPositive, negative, setNegative, short, setShort, reason, setReason,
    busy, message, error, loadError, reloadTask, loadRevision, plan, confirmation, job, formal, formalForPreview, retryableFormal, exported,
    discover, inspect, save, confirm, startPreview, cancelPreview, startFormal, cancelFormal, exportFormal,
  } = useGuidedTask(projectId);
  const [approvedBy, setApprovedBy] = useState('');

  const projectUrl = `/projects/${projectId}`;
  const conditionOptions = [
    { value: '', label: 'Select a condition' },
    ...Object.entries(task?.event_counts ?? {}).map(([name, count]) => ({ value: name, label: `${name} (${count} events)` })),
  ];
  const inspected = Boolean(record && task?.record_id === record && !task.diagnostics.length);
  const canSave = inspected && positive && negative && positive !== negative && short
    && (short === 'apply' ? Boolean(task?.short_channels) : Boolean(reason.trim()));
  const choice = task?.selection;
  const savedChoice = choice?.record_id === record && choice.positive === positive
    && choice.negative === negative && choice.short_channel === short && (choice.omission_reason ?? '') === reason;
  const previewBusy = api.isExecutionActive(job);
  const formalBusy = api.isExecutionActive(formal);
  const executionBusy = previewBusy || formalBusy;
  const isConfirmed = confirmation != null && confirmation.plan.plan_id === plan?.plan_id;
  const currentPreview = Boolean(job && savedChoice && isConfirmed && job.confirmation_id === confirmation?.confirmation_id);
  const currentFormal = currentPreview && formalForPreview != null;
  const previewPassed = currentPreview && job?.status === 'completed' && job.result?.successful === 1;
  const formalSucceeded = isSuccessfulRun(formal);
  const canRunFormal = previewPassed && (!formalForPreview || Boolean(retryableFormal));
  const blocked = busy || executionBusy || Boolean(loadError);
  const activePhase = !inspected ? 1 : !savedChoice || !isConfirmed ? 2 : !previewPassed ? 3 : 4;
  const result = job?.result?.runs?.[0];
  const qc = result?.atom_results?.find((item) => item.atom_id === 'qc_metrics')?.output_handles;
  const artifacts = result?.artifacts?.filter((item) =>
    item.relative_path && ['QCReport', 'DesignMatrix', 'ChannelResults'].includes(item.type)) ?? [];
  const qcFile = artifacts.find((item) => item.type === 'QCReport')?.relative_path;
  const hasTimeline = result?.artifacts?.some((item) => item.type === 'PreviewTimeline');
  const failed = result?.atom_results?.find((item) => item.status === 'failed');
  const shortOutcome = result?.atom_results?.find((item) => item.atom_id === 'guided_short_channel');

  return (
    <div className="page work-page guided-task-page">
      <section className="page-header">
        <div>
          <span className="page-kicker">Guided analysis</span>
          <h2>Compare task conditions</h2>
          <p>Prepare a task GLM for standard BIDS-NIRS recordings with an events table.</p>
        </div>
        <Link to={`${projectUrl}/flow`} className="ghost-button">Open expert Flow</Link>
      </section>
      {error && <p role="alert">{error}</p>}
      {(loadError || loadRevision > 0) && (
        <div className="project-guide-status">
          {loadError && <p role="alert">Could not load the guided task. {loadError}</p>}
          <button type="button" className="ghost-button" onClick={reloadTask} disabled={busy || executionBusy}>Retry loading task</button>
        </div>
      )}
      {message && <p role="status">{message}</p>}
      {!task && !loadError && <div className="workflow-panel inline-loading" role="status"><Loader2 size={16} className="spin" aria-hidden="true" /> Loading the guided task…</div>}
      {task && busy && <p className="inline-loading" role="status"><Loader2 size={16} className="spin" aria-hidden="true" />
        {record && !inspected ? 'Checking the selected recording and its event table…' : 'Updating the guided analysis…'}
      </p>}
      {task && !task.active && <p>This project has no guided task. Start one from Projects or open the expert Flow.</p>}
      {task?.active && (
        <>
          <ol className="guided-stages" aria-label="Analysis steps">
            {GUIDE_STEPS.map((label, index) => {
              const done = index + 1 < activePhase || (index === 3 && currentFormal && formalSucceeded);
              return <li key={label}>
                <button type="button" className={done ? 'done' : undefined} aria-current={activePhase === index + 1 ? 'step' : undefined}
                  onClick={() => document.getElementById(`guided-phase-${index + 1}`)?.focus()}>
                  {done && <CheckCircle2 size={14} aria-hidden="true" />}
                  {index + 1}. {label}{done && <span className="visually-hidden">, complete</span>}
                </button>
              </li>;
            })}
          </ol>
          <section className="workflow-panel">
            <h3 id="guided-phase-1" tabIndex={-1}>1. {GUIDE_STEPS[0]}</h3>
            {task.mode === 'example' && <p>Use the extracted <a href="https://doi.org/10.5281/zenodo.5529797">finger-tapping example</a> as the project data folder.</p>}
            <div className="button-group">
              <button className="ghost-button" disabled={blocked} onClick={discover}>Find recordings</button>
              <Link className="ghost-button" to={`${projectUrl}/data`}>Open Data workspace</Link>
            </div>
            {task.records.length === 0 && <p>Choose a BIDS-NIRS folder containing SNIRF files and matching events.tsv tables.</p>}
            {task.records.length > 0 && (
              <p role="status">{task.records.length} recordings found. Choose one recording for the preview.</p>
            )}
            <label>
              Recording to inspect
              <SelectMenu
                aria-label="Recording to inspect"
                value={record}
                disabled={blocked || task.records.length === 0}
                onChange={inspect}
                options={[
                  { value: '', label: 'Select a recording' },
                  ...task.records.map((item) => ({ value: item.record_id, label: item.record_id })),
                ]}
              />
            </label>
            {task.diagnostics.map((item) => <p role="alert" key={item.code}>{item.message}</p>)}
          </section>
          <section className="workflow-panel">
            <h3 id="guided-phase-2" tabIndex={-1}>2. {GUIDE_STEPS[1]}</h3>
            {!inspected ? <p>Find and select a recording above to check its events and choose a contrast.</p> : (
              <>
              <p>The contrast subtracts the comparison condition from the condition of interest.</p>
              <p>Other recorded labels stay in the model with zero weight in this contrast.</p>
              <div className="guided-form-fields">
                <label>
                  Condition of interest
                  <SelectMenu
                    aria-label="Condition of interest"
                    value={positive}
                    disabled={blocked}
                    onChange={setPositive}
                    options={conditionOptions}
                  />
                </label>
                <label>
                  Comparison condition
                  <SelectMenu
                    aria-label="Comparison condition"
                    value={negative}
                    disabled={blocked}
                    onChange={setNegative}
                    options={conditionOptions}
                  />
                </label>
                <label>
                  Short-channel regression
                  <SelectMenu
                    aria-label="Short-channel regression"
                    value={short}
                    disabled={blocked}
                    onChange={(value) => setShort(value === 'apply' || value === 'omit' ? value : '')}
                    options={[
                      { value: '', label: 'Choose how to handle short channels' },
                      { value: 'apply', label: 'Apply short-channel regression', disabled: !task.short_channels },
                      { value: 'omit', label: 'Omit short-channel regression' },
                    ]}
                  />
                  <small>{task.short_channels == null
                    ? 'The recording does not provide enough geometry to confirm short channels.'
                    : `${task.short_channels} wavelength-specific channels below ${task.short_distance_mm} mm.`}</small>
                </label>
                {short === 'omit' && <label>Reason for omission<input value={reason} disabled={blocked} onChange={(event) => setReason(event.target.value)} /></label>}
              </div>
              <button className="primary-button" disabled={blocked || !canSave} onClick={save}>Save and check task</button>
              <p>Saving checks the plan. A separate confirmation is required before running.</p>
              {savedChoice && !plan && <p>Check the saved choices to prepare the current plan for confirmation.</p>}
              {savedChoice && plan && (
                <>
                  <dl>
                    <div><dt>Conditions in model</dt><dd>{plan.conditions.join(', ')}</dd></div>
                    <div><dt>Preview recording</dt><dd>{plan.preview_record_id}</dd></div>
                    <div><dt>Recordings in formal plan</dt><dd>{plan.formal_record_ids.length}</dd></div>
                  </dl>
                  <details className="guided-plan-details">
                    <summary>Review recordings and effective parameters</summary>
                    <ul>{plan.formal_record_ids.map((id) => <li key={id}>{id}</li>)}</ul>
                    <details>
                      <summary>Show effective parameters as JSON</summary>
                      <pre>{JSON.stringify({ contrasts: plan.contrasts, parameters: plan.effective_parameters }, null, 2)}</pre>
                    </details>
                  </details>
                  {isConfirmed ? <p role="status">Confirmed by {confirmation?.approved_by}</p> : (
                    <>
                      <label>Approving researcher<input value={approvedBy} maxLength={200}
                        disabled={blocked} onChange={(event) => setApprovedBy(event.target.value)} /></label>
                      <p>Enter the name of the person who reviewed this plan.</p>
                      <button className="primary-button" disabled={blocked || !approvedBy.trim()}
                        onClick={() => confirm(approvedBy)}>Confirm analysis plan</button>
                    </>
                  )}
                </>
              )}
              </>
            )}
          </section>
          <section className="workflow-panel">
            <h3 id="guided-phase-3" tabIndex={-1}>3. {GUIDE_STEPS[2]}</h3>
            <p>Preview results describe one recording. Use them to review the data and model before a formal run.</p>
            {!isConfirmed || !savedChoice ? <p>Confirm the current plan to unlock the recording preview.</p> : null}
            <div className="button-group">
              <button className="primary-button" disabled={blocked || !isConfirmed || !savedChoice || !canSave}
                onClick={startPreview}>Run recording preview</button>
              {previewBusy && <button className="ghost-button" disabled={busy} onClick={cancelPreview}>Cancel preview</button>}
            </div>
            {job && <RunEvidence current={currentPreview || previewBusy} previousLabel="Previous preview · different plan or selection">
              <>
                <p role="status">Preview {job.status} · {job.record_id}</p>
                <p>Contrast · {job.positive} minus {job.negative}</p>
                {job.error && <p role="alert">{job.error}</p>}
                {failed?.error && <p role="alert">{failed.atom_id}: {failed.error}</p>}
                {job.status === 'completed' && (
                  <>
                    <p>{job.short_channel === 'omit' ? 'Short-channel regression was omitted by choice.'
                      : shortOutcome?.status === 'completed' ? 'Short-channel regression was applied.'
                        : 'Short-channel regression has no completed result.'}</p>
                    {typeof qc?.n_channels === 'number' && typeof qc?.n_bad_channels === 'number' && (
                      <div className="notice-panel guided-qc-summary">
                        <div><strong>Channel quality</strong>
                          <span>Quality check flagged {qc.n_bad_channels} of {qc.n_channels} channels.</span>
                        </div>
                        {qcFile && <a className="ghost-button compact" href={api.taskPreviewArtifactUrl(projectId, job.attempt_id, qcFile)}>Open QC report</a>}
                      </div>
                    )}
                    {hasTimeline ? (
                      <GuidedPreviewTimeline key={job.attempt_id} projectId={projectId} attemptId={job.attempt_id}
                        recordId={job.record_id} />
                    ) : (
                      <p>Run this recording again to generate its timeline.</p>
                    )}
                    {artifacts.length > 0 && (
                      <section aria-label="Preview artifacts">
                      <h4>Preview artifacts</h4>
                      <ul>
                        {artifacts.map((item) => <li key={item.relative_path}>
                          <a href={api.taskPreviewArtifactUrl(projectId, job.attempt_id, item.relative_path ?? '')}>
                            {item.relative_path?.split('/').pop()}
                          </a>
                        </li>)}
                      </ul>
                      </section>
                    )}
                  </>
                )}
              </>
            </RunEvidence>}
          </section>
            <section className="workflow-panel">
              <h3 id="guided-phase-4" tabIndex={-1}>4. {GUIDE_STEPS[3]}</h3>
              {!previewPassed && <p>Complete a preview with the current confirmed plan before running the batch.</p>}
              <div className="button-group">
                <button className="primary-button" disabled={blocked || !canRunFormal}
                  onClick={startFormal}>{retryableFormal ? 'Retry confirmed analysis' : 'Run confirmed analysis'}</button>
                {formalBusy && formal && (
                  <button className="ghost-button" disabled={busy}
                    onClick={cancelFormal}>
                    Cancel formal run
                  </button>
                )}
              </div>
              {formal && <RunEvidence current={currentFormal || formalBusy} previousLabel="Previous formal run · different plan or preview">
                <>
                  <p role="status">Formal run {formal.status} · {formal.attempt_id}</p>
                  {formal.error && <p role="alert">{formal.error}</p>}
                  {formal.error_code === 'PROJECT_BUNDLE_CAPACITY_EXCEEDED'
                    && <Link className="ghost-button" to={`${projectUrl}/package`}>Archive previous run evidence</Link>}
                  {formal.result && <p>{formal.result.successful} of {formal.result.total_runs} recordings completed.</p>}
                  {formalSucceeded && (
                    <div className="page-actions">
                      <Link className="primary-button" to={`${projectUrl}/results?run_id=${encodeURIComponent(formal.attempt_id)}`}>
                        View formal results
                      </Link>
                      <button className="ghost-button" disabled={busy} onClick={exportFormal}>Export formal run package</button>
                    </div>
                  )}
                  {exported && <p role="status">Verified package saved to <code>{exported.package_path}</code></p>}
                </>
              </RunEvidence>}
            </section>
        </>
      )}
    </div>
  );
}

function RunEvidence({ current, previousLabel, children }: {
  current: boolean;
  previousLabel: string;
  children: ReactNode;
}) {
  return current ? <>{children}</> : <PreviousRun label={previousLabel}>{children}</PreviousRun>;
}

function PreviousRun({ label, children }: { label: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <details className="guided-history" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>{label}</summary>
      {open && children}
    </details>
  );
}
