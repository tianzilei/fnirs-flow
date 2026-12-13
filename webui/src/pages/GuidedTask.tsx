import { countLabel } from '../utils/wording';
import { excludedConditions } from '../features/guided-task/plan';
import { useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { CheckCircle2, Loader2 } from 'lucide-react';
import { Link, useParams } from 'react-router-dom';
import * as api from '../api/client';
import { ExportReview } from '../features/packages/ExportReview';
import { isSuccessfulRun } from '../features/execution/store';
import { GuidedPreviewTimeline } from '../features/execution/GuidedPreviewTimeline';
import { useGuidedTask } from '../features/guided-task/useGuidedTask';
import { OperatorSignatureField } from '../components/OperatorSignatureField';
import { ExecutionTime } from '../features/execution/ExecutionTime';
import { SelectMenu } from '../components/SelectMenu';

const GUIDE_STEPS = ['Find recordings', 'Prepare plan', 'Preview one recording', 'Full analysis'];

export function GuidedTask() {
  const { id = '' } = useParams();
  return <GuidedTaskProject key={id} projectId={id} />;
}

function GuidedTaskProject({ projectId }: { projectId: string }) {
  const {
    task, record, positive, setPositive, negative, setNegative, short, setShort, reason, setReason,
    busy, message, error, loadError, reloadTask, plan, confirmation, job, formal, formalForPreview, retryableFormal, exported,
    exportReview, confirmExport, cancelExport,
    discover, inspect, save, confirm, startPreview, cancelPreview, startFormal, cancelFormal, exportFormal,
  } = useGuidedTask(projectId);
  const duplicateCondition = Boolean(positive && positive === negative);
  const conditionFeedback = {
    'aria-invalid': duplicateCondition || undefined,
    'aria-describedby': duplicateCondition ? 'guided-contrast-error' : undefined,
  };
  const [approvedBy, setApprovedBy] = useState('');
  const [retrying, setRetrying] = useState(false);
  const [loadStatus, setLoadStatus] = useState('');
  const [confirming, setConfirming] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const retryButton = useRef<HTMLButtonElement>(null);
  const approveButton = useRef<HTMLButtonElement>(null);
  const signatureInput = useRef<HTMLInputElement>(null);
  const previewHeading = useRef<HTMLHeadingElement>(null);

  const projectUrl = `/projects/${projectId}`;
  const conditionOptions = [
    { value: '', label: 'Select a condition' },
    ...Object.entries(task?.event_counts ?? {}).map(([name, count]) => ({ value: name, label: `${name} (${countLabel(Number(count), 'event')})` })),
  ];
  const inspected = Boolean(record && task?.record_id === record && !task.diagnostics.length);
  const canSave = inspected && positive && negative && positive !== negative && short
    && (short === 'apply' ? Boolean(task?.short_channels) : Boolean(reason.trim()));
  const choice = task?.selection;
  const savedChoice = choice?.record_id === record && choice.positive === positive
    && choice.negative === negative && choice.short_channel === short && (choice.omission_reason ?? '') === reason;
  const excluded = savedChoice && plan ? excludedConditions(plan) : Object.keys(task?.excluded_conditions ?? {});
  const previewBusy = api.isExecutionActive(job);
  const formalBusy = api.isExecutionActive(formal);
  const executionBusy = previewBusy || formalBusy;
  const isConfirmed = confirmation != null && confirmation.plan.plan_id === plan?.plan_id;
  const canPreview = Boolean(isConfirmed && savedChoice && canSave);
  const currentPreview = Boolean(job && savedChoice && isConfirmed && job.confirmation_id === confirmation?.confirmation_id);
  const currentFormal = currentPreview && formalForPreview != null;
  const previewPassed = currentPreview && job?.status === 'completed' && job.result?.successful === 1;
  const showPreviewStatus = currentPreview || previewBusy;
  const showFormalStatus = currentFormal || formalBusy;
  const previewStatus = job ? `Preview ${job.status} · ${job.record_id}` : '';
  const formalStatus = formal ? `Full analysis ${formal.status} · ${formal.attempt_id}` : '';
  const formalCount = formal?.result ? `${formal.result.successful} of ${countLabel(formal.result.total_runs, 'recording')} completed.` : '';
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

  useLayoutEffect(() => {
    if (!retrying || busy) return;
    if (!loadError && document.activeElement === retryButton.current) heading.current?.focus();
    setRetrying(false);
    setLoadStatus(loadError ? '' : task?.selection
      ? 'Guided analysis loaded. Continue from your saved task.'
      : 'Guided analysis loaded.');
  }, [busy, loadError, retrying, task]);

  useLayoutEffect(() => {
    setApprovedBy('');
  }, [plan?.plan_id, savedChoice]);

  useLayoutEffect(() => {
    if (!confirming || busy) return;
    if (document.activeElement === approveButton.current) {
      if (isConfirmed) previewHeading.current?.focus();
      else signatureInput.current?.focus();
    }
    setConfirming(false);
  }, [busy, confirming, isConfirmed]);

  return (
    <div className="page work-page guided-task-page">
      <section className="page-header">
        <div>
          <span className="page-kicker">Guided analysis</span>
          <h2 ref={heading} tabIndex={-1}>Compare task conditions</h2>
          <p>Prepare a task general linear model (GLM) for standard BIDS-NIRS recordings with an events table.</p>
        </div>
        <Link to={`${projectUrl}/flow`} className="ghost-button">Open expert Flow</Link>
      </section>
      <p className={error || loadError ? undefined : 'visually-hidden'} role="alert">
        {loadError ? `Could not load the guided task. ${loadError}` : error}
      </p>
      <p className="visually-hidden" role="status">{loadStatus}</p>
      {(loadError || retrying) && (
        <div className="project-guide-status">
          <button type="button" ref={retryButton} className="ghost-button" aria-disabled={retrying || executionBusy}
            onClick={() => {
              if (retrying || executionBusy) return;
              setRetrying(true);
              setLoadStatus('Retrying the guided task.');
              reloadTask();
            }}>Retry loading task</button>
        </div>
      )}
      {message && <p role="status">{message}</p>}
      {!task && !loadError && !retrying && <div className="workflow-panel inline-loading" role="status"><Loader2 size={16} className="spin" aria-hidden="true" /> Loading the guided task…</div>}
      {task && busy && !retrying && <p className="inline-loading" role="status"><Loader2 size={16} className="spin" aria-hidden="true" />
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
              <button type="button" className="ghost-button" aria-disabled={blocked}
                onClick={() => { if (!blocked) void discover(); }}>Find recordings</button>
              <Link className="ghost-button" to={`${projectUrl}/data`}>Open Data workspace</Link>
            </div>
            {task.records.length === 0 && <p>Choose a BIDS-NIRS folder containing SNIRF files and matching events.tsv tables.</p>}
            {task.records.length > 0 && (
              <p role="status">{countLabel(task.records.length, 'recording')} found. Choose one recording for the preview.</p>
            )}
            <label>
              Recording to inspect
              <SelectMenu
                aria-label="Recording to inspect"
                value={record}
                disabled={task.records.length === 0}
                aria-disabled={blocked}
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
              <p>Other conditions included in the model have zero weight in this contrast.</p>
              {excluded.length > 0 && <p>Excluded conditions: {excluded.join(', ')}</p>}
              <div className="guided-form-fields">
                <label>
                  Condition of interest
                  <SelectMenu
                    aria-label="Condition of interest"
                    {...conditionFeedback}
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
                    {...conditionFeedback}
                    value={negative}
                    disabled={blocked}
                    onChange={setNegative}
                    options={conditionOptions}
                  />
                </label>
                {duplicateCondition && (
                  <p id="guided-contrast-error" role="alert">Choose two different conditions for the contrast.</p>
                )}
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
                    : `${countLabel(task.short_channels, 'wavelength-specific channel')}${task.short_distance_mm == null ? '' : ` below ${task.short_distance_mm} mm`}.`}</small>
                </label>
                {short === 'omit' && <label>Reason for omission<input value={reason} disabled={blocked} onChange={(event) => setReason(event.target.value)} /></label>}
              </div>
              <button type="button" className="primary-button" disabled={!canSave} aria-disabled={blocked}
                onClick={() => { if (!blocked) void save(); }}>Save and check task</button>
              <p>Saving checks the plan. A separate confirmation is required before running.</p>
              {savedChoice && !plan && <p>Check the saved choices to prepare the current plan for confirmation.</p>}
              {savedChoice && plan && (
                <>
                  <dl>
                    <div><dt>Contrast</dt><dd>{positive} minus {negative}</dd></div>
                    <div><dt>Conditions in model</dt><dd>{plan.conditions.join(', ')}</dd></div>
                    <div><dt>Preview recording</dt><dd>{plan.preview_record_id}</dd></div>
                    <div><dt>Recordings in full analysis plan</dt><dd>{plan.formal_record_ids.length}</dd></div>
                  </dl>
                  <details className="guided-plan-details">
                    <summary>Review recordings and effective parameters</summary>
                    <ul>{plan.formal_record_ids.map((id) => <li key={id}>{id}</li>)}</ul>
                    <details>
                      <summary>Show effective parameters as JSON</summary>
                      <pre>{JSON.stringify({ contrasts: plan.contrasts, parameters: plan.effective_parameters }, null, 2)}</pre>
                    </details>
                  </details>
                  <p className={isConfirmed ? undefined : 'visually-hidden'} role="status">
                    {isConfirmed && confirmation && <>Confirmed by {confirmation.approved_by} · <ExecutionTime createdAt={confirmation.approved_at} /></>}
                  </p>
                  {(!isConfirmed || confirming) && (
                    <>
                      <p>Approval covers this contrast, the preview recording, and all recordings in the full analysis plan.</p>
                      <OperatorSignatureField purpose="approval" inputRef={signatureInput} value={approvedBy}
                        disabled={blocked} onChange={setApprovedBy} />
                      <button type="button" ref={approveButton} className="primary-button"
                        disabled={!approvedBy.trim() && !confirming} aria-disabled={blocked}
                        onClick={() => {
                          if (blocked) return;
                          setConfirming(true);
                          void confirm(approvedBy);
                          setApprovedBy('');
                        }}>Sign &amp; Confirm</button>
                    </>
                  )}
                </>
              )}
              </>
            )}
          </section>
          <section className="workflow-panel">
            <h3 ref={previewHeading} id="guided-phase-3" tabIndex={-1}>3. {GUIDE_STEPS[2]}</h3>
            <p>Preview results describe one recording. Use them to review the data and model before the full analysis.</p>
            {!isConfirmed || !savedChoice ? <p>Confirm the current plan to unlock the recording preview.</p> : null}
            <div className="button-group">
              <button type="button" className="primary-button" disabled={!canPreview} aria-disabled={blocked}
                onClick={() => { if (!blocked) void startPreview(); }}>Run recording preview</button>
              {previewBusy && <button className="ghost-button" disabled={busy} onClick={cancelPreview}>Cancel preview</button>}
            </div>
            <p id="guided-preview-status" className={showPreviewStatus ? undefined : 'visually-hidden'} role="status">
              {showPreviewStatus ? previewStatus : ''}
            </p>
            {job && <RunEvidence current={showPreviewStatus} previousLabel="Previous preview · different plan or selection">
              <>
                {!showPreviewStatus && <p>{previewStatus}</p>}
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
                          <span>Quality check flagged {qc.n_bad_channels} of {countLabel(qc.n_channels, 'channel')}.</span>
                        </div>
                        {qcFile && <a className="ghost-button compact" href={api.taskPreviewArtifactUrl(projectId, job.attempt_id, qcFile)}>Open quality control (QC) report</a>}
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
              {!previewPassed && <p>Complete a preview with the current confirmed plan before running the full analysis.</p>}
              {savedChoice && plan && <p>Full analysis includes {countLabel(plan.formal_record_ids.length, 'recording')}.</p>}
              <div className="button-group">
                <button type="button" className="primary-button" disabled={!previewPassed}
                  aria-disabled={blocked || !canRunFormal} onClick={() => {
                    if (!blocked && canRunFormal) void startFormal();
                  }}>{retryableFormal ? 'Retry full analysis' : 'Run full analysis'}</button>
                {formalBusy && formal && (
                  <button className="ghost-button" disabled={busy}
                    onClick={cancelFormal}>
                    Cancel full analysis
                  </button>
                )}
              </div>
              <p id="guided-formal-status" className={showFormalStatus ? undefined : 'visually-hidden'} role="status">
                {showFormalStatus && formalStatus}
                {showFormalStatus && formalCount && <span className="visually-hidden">. {formalCount}</span>}
              </p>
              <p className="visually-hidden" role="status">
                {showFormalStatus && exported ? 'Run package verified. Download ZIP is available.' : ''}
              </p>
              {formal && <RunEvidence current={showFormalStatus} previousLabel="Previous full analysis · different plan or preview">
                <>
                  {!showFormalStatus && <p>{formalStatus}</p>}
                  {formal.error && <p role="alert">{formal.error}</p>}
                  {formal.error_code === 'PROJECT_BUNDLE_CAPACITY_EXCEEDED'
                    && <Link className="ghost-button" to={`${projectUrl}/package`}>Open Export to archive a previous run</Link>}
                  {formalCount && <p>{formalCount}</p>}
                  {formalSucceeded && (
                    <div className="page-actions">
                      <Link className="primary-button" to={`${projectUrl}/results?run_id=${encodeURIComponent(formal.attempt_id)}`}>
                        View full results
                      </Link>
                      <button type="button" className="ghost-button" aria-disabled={busy}
                        aria-haspopup="dialog" onClick={event => { event.currentTarget.focus(); if (!busy) void exportFormal(); }}>Export full analysis package</button>
                    </div>
                  )}
                  {exportReview && (
                    <ExportReview preview={exportReview} busy={busy} onCancel={cancelExport} onConfirm={confirmExport} />
                  )}
                  {exported && (
                    <>
                      {exported.archive_error && <p role="alert">{exported.archive_error}</p>}
                      {exported.archive && <p>Run archive saved to <code>{exported.archive.archive_path}</code></p>}
                      <p>Verified package saved to <code>{exported.package_path}</code></p>
                      {exported.download_url && <a className="primary-button" href={exported.download_url} download>Download ZIP</a>}
                    </>
                  )}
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
