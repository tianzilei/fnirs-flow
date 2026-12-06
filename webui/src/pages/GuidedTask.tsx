import { useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import * as api from '../api/client';
import { GuidedPreviewTimeline } from '../features/execution/GuidedPreviewTimeline';
import { useGuidedTask } from '../features/guided-task/useGuidedTask';

export function GuidedTask() {
  const { id = '' } = useParams();
  return <GuidedTaskProject key={id} projectId={id} />;
}

function GuidedTaskProject({ projectId }: { projectId: string }) {
  const {
    task, record, positive, setPositive, negative, setNegative, short, setShort, reason, setReason,
    busy, message, error, plan, confirmation, job, formal, formalForPreview, retryableFormal, exported,
    discover, inspect, save, confirm, startPreview, cancelPreview, startFormal, cancelFormal, exportFormal,
  } = useGuidedTask(projectId);
  const [approvedBy, setApprovedBy] = useState('');

  const projectUrl = `/projects/${projectId}`;
  const conditions = Object.entries(task?.event_counts ?? {});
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
  const canRunFormal = savedChoice && isConfirmed && job?.status === 'completed' && job.result?.successful === 1
    && job.confirmation_id === confirmation?.confirmation_id && (!formalForPreview || Boolean(retryableFormal));
  const result = job?.result?.runs?.[0];
  const qc = result?.atom_results?.find((item) => item.atom_id === 'qc_metrics')?.output_handles;
  const artifacts = result?.artifacts?.filter((item) =>
    item.relative_path && ['QCReport', 'DesignMatrix', 'ChannelResults'].includes(item.type)) ?? [];
  const hasTimeline = result?.artifacts?.some((item) => item.type === 'PreviewTimeline');
  const failed = result?.atom_results?.find((item) => item.status === 'failed');
  const shortOutcome = result?.atom_results?.find((item) => item.atom_id === 'guided_short_channel');

  return (
    <div className="page work-page">
      <section className="page-header">
        <div>
          <span className="page-kicker">Guided analysis</span>
          <h2>Compare task conditions</h2>
          <p>Prepare a task GLM for standard BIDS-NIRS recordings with an events table.</p>
        </div>
        <Link to={`${projectUrl}/flow`} className="ghost-button">Open expert Flow</Link>
      </section>
      {error && <p role="alert">{error}</p>}
      {message && <p role="status">{message}</p>}
      {busy && <p role="status">Checking the task…</p>}
      {task && !task.active && <p>This project has no guided task. Start one from Projects or open the expert Flow.</p>}
      {task?.active && (
        <>
          <section className="workflow-panel">
            <h3>1. Find recordings</h3>
            {task.mode === 'example' && <p>Use the extracted <a href="https://doi.org/10.5281/zenodo.5529797">finger-tapping example</a> as the project data folder.</p>}
            <button className="ghost-button" disabled={busy || executionBusy} onClick={discover}>Find recordings</button>
            <Link className="ghost-button" to={`${projectUrl}/data`}>Open Data workspace</Link>
            {task.records.length === 0 && <p>Choose a BIDS-NIRS folder containing SNIRF files and matching events.tsv tables.</p>}
            <label>
              Recording to inspect
              <select value={record} disabled={busy || executionBusy || task.records.length === 0} onChange={(event) => inspect(event.target.value)}>
                <option value="">Select a recording</option>
                {task.records.map((item) => <option key={item.record_id} value={item.record_id}>{item.record_id}</option>)}
              </select>
            </label>
            {task.diagnostics.map((item) => <p role="alert" key={item.code}>{item.message}</p>)}
          </section>
          {inspected && (
            <section className="workflow-panel">
              <h3>2. Prepare and confirm the analysis</h3>
              <p>The contrast subtracts the comparison condition from the condition of interest.</p>
              <label>
                Condition of interest
                <select value={positive} disabled={busy || executionBusy} onChange={(event) => setPositive(event.target.value)}>
                  <option value="">Select a condition</option>
                  {conditions.map(([name, count]) => <option key={name} value={name}>{name} ({String(count)} events)</option>)}
                </select>
              </label>
              <label>
                Comparison condition
                <select value={negative} disabled={busy || executionBusy} onChange={(event) => setNegative(event.target.value)}>
                  <option value="">Select a condition</option>
                  {conditions.map(([name, count]) => <option key={name} value={name}>{name} ({String(count)} events)</option>)}
                </select>
              </label>
              <p>{task.short_channels == null
                ? 'The recording does not provide enough geometry to confirm short channels.'
                : `${task.short_channels} wavelength-specific channels below ${task.short_distance_mm} mm.`}</p>
              <label>
                Short-channel regression
                <select value={short} disabled={busy || executionBusy} onChange={(event) => {
                  const value = event.target.value;
                  setShort(value === 'apply' || value === 'omit' ? value : '');
                }}>
                  <option value="">Choose how to handle short channels</option>
                  <option value="apply" disabled={!task.short_channels}>Apply short-channel regression</option>
                  <option value="omit">Omit short-channel regression</option>
                </select>
              </label>
              {short === 'omit' && <label>Reason for omission<input value={reason} disabled={busy || executionBusy} onChange={(event) => setReason(event.target.value)} /></label>}
              <button className="primary-button" disabled={busy || executionBusy || !canSave} onClick={save}>Save and check task</button>
              {savedChoice && plan && (
                <>
                  <dl>
                    <div><dt>Conditions in model</dt><dd>{plan.conditions.join(', ')}</dd></div>
                    <div><dt>Preview recording</dt><dd>{plan.preview_record_id}</dd></div>
                    <div><dt>Formal analysis</dt><dd>{plan.formal_record_ids.length} recordings</dd></div>
                  </dl>
                  <details className="guided-plan-details">
                    <summary>Review formal recording scope and effective parameters</summary>
                    <ul>{plan.formal_record_ids.map((id) => <li key={id}>{id}</li>)}</ul>
                    <pre>{JSON.stringify({ contrasts: plan.contrasts, parameters: plan.effective_parameters }, null, 2)}</pre>
                  </details>
                  {isConfirmed ? <p role="status">Confirmed by {confirmation?.approved_by}</p> : (
                    <>
                      <label>Approving researcher<input value={approvedBy} maxLength={200}
                        disabled={busy || executionBusy} onChange={(event) => setApprovedBy(event.target.value)} /></label>
                      <button className="primary-button" disabled={busy || executionBusy || !approvedBy.trim()}
                        onClick={() => confirm(approvedBy)}>Confirm analysis plan</button>
                    </>
                  )}
                </>
              )}
            </section>
          )}
          <section className="workflow-panel">
            <h3>3. Preview one recording</h3>
            <p>Preview results describe one recording. Use them to review the data and model before a formal run.</p>
            <button className="primary-button" disabled={busy || executionBusy || !isConfirmed || !savedChoice || !canSave}
              onClick={startPreview}>Run recording preview</button>
            {previewBusy && <button className="ghost-button" disabled={busy} onClick={cancelPreview}>Cancel preview</button>}
            {job && (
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
                      <p>Quality check flagged {qc.n_bad_channels} of {qc.n_channels} channels.</p>
                    )}
                    {hasTimeline ? (
                      <GuidedPreviewTimeline key={job.attempt_id} projectId={projectId} attemptId={job.attempt_id}
                        recordId={job.record_id} />
                    ) : (
                      <p>Run this recording again to generate its timeline.</p>
                    )}
                    {artifacts.length > 0 && (
                      <ul>
                        {artifacts.map((item) => <li key={item.relative_path}>
                          <a href={api.taskPreviewArtifactUrl(projectId, job.attempt_id, item.relative_path ?? '')}>
                            {item.relative_path?.split('/').pop()}
                          </a>
                        </li>)}
                      </ul>
                    )}
                  </>
                )}
              </>
            )}
          </section>
          {(isConfirmed || formal) && (
            <section className="workflow-panel">
              <h3>4. Formal analysis</h3>
              <button className="primary-button" disabled={busy || executionBusy || !canRunFormal}
                onClick={startFormal}>{retryableFormal ? 'Retry confirmed analysis' : 'Run confirmed analysis'}</button>
              {formalBusy && formal && (
                <button className="ghost-button" disabled={busy}
                  onClick={cancelFormal}>
                  Cancel formal run
                </button>
              )}
              {formal && (
                <>
                  <p role="status">Formal run {formal.status} · {formal.attempt_id}</p>
                  {formal.error && <p role="alert">{formal.error}</p>}
                  {formal.error_code === 'PROJECT_BUNDLE_CAPACITY_EXCEEDED'
                    && <Link className="ghost-button" to={`${projectUrl}/package`}>Archive previous run evidence</Link>}
                  {formal.result && <p>{formal.result.successful} of {formal.result.total_runs} recordings completed.</p>}
                  {formal.status === 'completed' && (
                    <button className="ghost-button" disabled={busy} onClick={exportFormal}>Export formal run package</button>
                  )}
                  {exported && <p role="status">Verified package saved to <code>{exported.package_path}</code></p>}
                </>
              )}
            </section>
          )}
        </>
      )}
    </div>
  );
}
