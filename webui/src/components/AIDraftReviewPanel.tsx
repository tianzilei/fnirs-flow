import { countLabel } from '../utils/wording';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, CheckCircle2, Loader2, ShieldCheck, Sparkles, Trash2, X } from 'lucide-react';
import {
  AIDraftFlow,
  AIDraftScenario,
  AIDraftValidation,
  confirmProjectAIDraft,
  discardProjectAIDraft,
  formatApiError,
  generateProjectAIDraft,
  getAITaskEvents,
  getFlowState,
  getProjectAIDraft,
  reviewSavedAIFlow,
  validateProjectAIDraft,
} from '../api/client';
import { useAISettings } from '../features/ai/settings';
import { editorIdentity, parameterFields, parameterValue } from '../features/flow/editorIdentity';
import { useModalDialog } from '../utils/useModalDialog';
import { useAsyncResource } from '../utils/useAsyncResource';
import { SelectMenu } from './SelectMenu';

interface AIDraftReviewPanelProps {
  projectId: string;
  projectName: string;
  currentFlow: Record<string, unknown>;
  flowVersion: string | null;
  processedHb?: boolean;
  readOnly?: boolean;
  previewing: boolean;
  getEditorState: () => { flow: Record<string, unknown>; savedFlow: Record<string, unknown> | null } | null;
  onPreview: (draft: AIDraftFlow | null) => void;
  onApplied: (flow: Record<string, unknown>, version: string) => void;
  onClose: () => void;
}

const SCENARIOS: Array<{ value: AIDraftScenario; label: string }> = [
  { value: 'task', label: 'Task GLM' },
  { value: 'resting_state', label: 'Resting state' },
];

const DRAFT_STEPS = [
  { id: 'generate', label: 'Generate' },
  { id: 'validate', label: 'Validate' },
  { id: 'review', label: 'Review' },
  { id: 'apply', label: 'Apply' },
] as const;

type DraftStep = typeof DRAFT_STEPS[number]['id'];

function recordId(item: Record<string, unknown>, index: number): string {
  return typeof item.id === 'string' ? item.id : `item-${index + 1}`;
}

function flowItems(flow: Record<string, unknown>, key: 'flow_atoms' | 'edges'): Array<Record<string, unknown>> {
  const value = flow[key];
  return Array.isArray(value) ? value.filter((item): item is Record<string, unknown> => !!item && typeof item === 'object') : [];
}

function computeDiff(currentFlow: Record<string, unknown>, draft: AIDraftFlow) {
  const currentNodes = flowItems(currentFlow, 'flow_atoms');
  const draftNodes = draft.flow_atoms;
  const currentById = new Map(currentNodes.map((node, index) => [recordId(node, index), node]));
  const draftById = new Map(draftNodes.map((node, index) => [recordId(node, index), node]));
  const added = [...draftById.keys()].filter((id) => !currentById.has(id));
  const removed = [...currentById.keys()].filter((id) => !draftById.has(id));
  const changed = [...draftById.keys()].filter(
    (id) => currentById.has(id) && parameterValue(currentById.get(id)) !== parameterValue(draftById.get(id)),
  );
  const sections = [...new Set([...draftById.keys(), ...currentById.keys()])].map((id) => ({
    id, current: parameterFields(currentById.get(id)?.config), candidate: parameterFields(draftById.get(id)?.config),
  }));
  for (const id of ['study_design', 'data_semantics', 'solver', 'processed_hb']) {
    sections.push({ id, current: parameterFields(currentFlow[id]), candidate: parameterFields(draft[id]) });
  }
  const parameters = sections.flatMap(({ id, current, candidate }) =>
    [...new Set([...Object.keys(current), ...Object.keys(candidate)])].sort().map((field) => ({
      id, field, current: parameterValue(current[field]), candidate: parameterValue(candidate[field]),
    })),
  );
  return {
    added,
    removed,
    changed,
    changedParameters: parameters.filter((row) => row.current !== row.candidate),
    unchangedParameters: parameters.filter((row) => row.current === row.candidate),
    currentEdges: flowItems(currentFlow, 'edges').length,
    draftEdges: draft.edges.length,
  };
}

function ParameterTable({ rows, label }: { rows: ReturnType<typeof computeDiff>['changedParameters']; label: string }) {
  return (
    <table className="draft-parameter-table" aria-label={label}>
      <thead><tr><th scope="col">Atom or section / Field</th><th scope="col">Current</th><th scope="col">Draft</th></tr></thead>
      <tbody>
        {rows.map(({ id, field, current, candidate }) => (
          <tr key={JSON.stringify([id, field])}>
            <th scope="row"><span>{id}</span><code>{field}</code></th>
            <td><code>{current ?? 'Not set'}</code></td>
            <td><code>{candidate ?? 'Not set'}</code></td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function AIDraftReviewPanel({
  projectId,
  projectName,
  currentFlow,
  flowVersion,
  processedHb = false,
  readOnly = false,
  previewing,
  getEditorState,
  onPreview,
  onApplied,
  onClose,
}: AIDraftReviewPanelProps) {
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const currentAtoms = flowItems(currentFlow, 'flow_atoms');
  const savedGeneration = parameterFields(parameterFields(currentFlow.metadata).ai_generation);
  const canReviewSaved = Boolean(savedGeneration.base_flow_version || savedGeneration.confirmed_flow_sha256);
  const design = currentAtoms.find((atom) => atom.atom_type === 'study_design');
  const designConfig = design?.config as Record<string, unknown> | undefined;
  const [scenario, setScenario] = useState<AIDraftScenario>(() => {
    const metadata = currentFlow.metadata as { tags?: string[] } | undefined;
    return metadata?.tags?.includes('resting_state') || (!design && currentAtoms.some((atom) => atom.operation === 'pearson'))
      ? 'resting_state' : 'task';
  });
  const [studyName, setStudyName] = useState(projectName);
  const [dataFormat, setDataFormat] = useState('snirf');
  const [conditions, setConditions] = useState(() =>
    Array.isArray(designConfig?.conditions) ? designConfig.conditions.filter((item) => typeof item === 'string').join(', ') : '',
  );
  const [researchIntent, setResearchIntent] = useState('');
  const aiSettings = useAISettings((state) => state.settings);
  const [draft, setDraft] = useState<AIDraftFlow | null>(null);
  const [validation, setValidation] = useState<AIDraftValidation | null>(null);
  const [confirmedItems, setConfirmedItems] = useState<Set<string>>(new Set());
  const [reviewer, setReviewer] = useState('');
  const [draftStep, setDraftStep] = useState<DraftStep>('generate');
  const [showConfirmations, setShowConfirmations] = useState(false);
  const reviewContentRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    reviewContentRef.current?.scrollTo({ top: 0 });
  }, [draftStep, showConfirmations]);
  const [loading, setLoading] = useState(true);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [confirmAction, setConfirmAction] = useState<'apply' | 'discard' | null>(null);
  const applyTriggerRef = useRef<HTMLButtonElement>(null);
  const discardTriggerRef = useRef<HTMLButtonElement>(null);
  const confirmationsHeadingRef = useRef<HTMLHeadingElement>(null);
  const restoreTrigger = useRef<HTMLButtonElement | null>(null);
  const closeConfirmation = useCallback(() => {
    restoreTrigger.current = confirmAction === 'apply' ? applyTriggerRef.current : discardTriggerRef.current;
    setConfirmAction(null);
  }, [confirmAction]);
  const confirmationRef = useModalDialog(confirmAction !== null, closeConfirmation);
  useEffect(() => {
    // A failed write can close the dialog while the trigger is still disabled.
    // Wait for React to commit both updates and release the modal focus trap.
    if (working || confirmAction !== null) return;
    restoreTrigger.current?.focus();
    restoreTrigger.current = null;
  }, [working, confirmAction]);

  useEffect(() => {
    let active = true;
    setLoading(true);
    getProjectAIDraft(projectId)
      .then((pending) => {
        if (!active) return;
        setDraft(pending);
        const confirmed = pending?.metadata.ai_generation.confirmed_parameters ?? [];
        setConfirmedItems(new Set(confirmed));
        if (pending) setDraftStep('validate');
      })
      .catch((loadError) => active && setError(formatApiError(loadError)))
      .finally(() => active && setLoading(false));
    return () => { active = false; };
  }, [projectId]);

  const ai = draft?.metadata.ai_generation;
  const required = ai?.requires_user_confirmation ?? [];
  const confirmedCount = required.filter((item) => confirmedItems.has(item)).length;
  const allConfirmed = required.every((item) => confirmedItems.has(item));
  const canApply = !!draft && validation?.valid === true && validation.flow_id === draft.flow_id && allConfirmed && reviewer.trim().length > 0 && !working && !readOnly;
  const reviewRequired = validation?.valid === true && validation.risks.some((risk) => risk.code === 'AI_CONFIRMATION_REQUIRED')
    && validation.risks.every((risk) => risk.severity !== 'fatal' || risk.code === 'AI_CONFIRMATION_REQUIRED');
  const validationStatus = reviewRequired ? 'Review required' : validation?.readiness.status;
  const diff = useMemo(() => (draft ? computeDiff(currentFlow, draft) : null), [currentFlow, draft]);
  const loadTaskEvents = useMemo(() => {
    if (scenario !== 'task' || processedHb) return null;
    return (signal: AbortSignal) => getAITaskEvents(projectId, signal);
  }, [scenario, processedHb, projectId]);
  const { data: eventCoverage, loading: checkingEvents, error: eventCheckError } = useAsyncResource(loadTaskEvents);
  const plannedConditions = [...new Set(conditions.split(',').map((item) => item.trim()).filter(Boolean))];
  const observedLabels = eventCoverage?.labels ?? [];
  const additionalLabels = observedLabels.filter((label) => !plannedConditions.includes(label.name));
  const unknownLabels = plannedConditions.filter((name) => !observedLabels.some((label) => label.name === name));
  const hasRecordedEvents = Boolean(eventCoverage?.recordings);
  const incompleteEvents = hasRecordedEvents && (Boolean(eventCoverage?.unreadable_recordings)
    || observedLabels.some((label) => label.recordings !== eventCoverage?.recordings));
  const eventCheckBlocksDraft = hasRecordedEvents && (
    incompleteEvents || unknownLabels.length > 0 || plannedConditions.length < 2 || observedLabels.length > 64
  );

  async function prepareDraft(create: () => Promise<AIDraftFlow>) {
    try {
      setWorking(true);
      setError(null);
      setNotice(null);
      const generated = await create();
      onPreview(null);
      setDraft(generated);
      setValidation(null);
      setConfirmedItems(new Set());
      setDraftStep('validate');
      setNotice('Draft saved for review.');
    } catch (generateError) {
      setError(formatApiError(generateError));
    } finally {
      setWorking(false);
    }
  }

  function handleGenerate() {
    return prepareDraft(() => generateProjectAIDraft(projectId, {
      scenario,
      study_name: studyName.trim(),
      data_format: processedHb ? 'vendor_processed_hb' : dataFormat,
      conditions: scenario === 'task' && !processedHb ? plannedConditions : [],
      research_intent: researchIntent.trim(),
      ai_settings: aiSettings,
    }));
  }

  async function handleValidate() {
    try {
      setWorking(true);
      setError(null);
      const result = await validateProjectAIDraft(projectId);
      setValidation(null);
      if (result.flow_id !== draft?.flow_id) {
        setError('The pending draft changed. Reopen AI Assist to review it.');
        return;
      }
      setValidation(result);
      setDraftStep('validate');
    } catch (validateError) {
      setError(formatApiError(validateError));
    } finally {
      setWorking(false);
    }
  }

  function toggleConfirmation(item: string) {
    setConfirmedItems((previous) => {
      const next = new Set(previous);
      if (next.has(item)) next.delete(item);
      else next.add(item);
      return next;
    });
  }

  async function handleApply() {
    if (!draft || !canApply) return;
    try {
      setWorking(true);
      setError(null);
      const editor = getEditorState();
      if (!mounted.current || !editor) return;
      if (editor.savedFlow === null) {
        closeConfirmation();
        setError('Load the saved Flow before applying a draft.');
        return;
      }
      if (editorIdentity(editor.flow) !== editorIdentity(editor.savedFlow)) {
        closeConfirmation();
        setError('The current Flow has unsaved changes. Save or download your edits before applying a draft.');
        return;
      }
      const receipt = await confirmProjectAIDraft(
        projectId, required.filter((item) => confirmedItems.has(item)), reviewer.trim(), draft.flow_id,
      );
      if (!mounted.current) return;
      onPreview(null);
      setDraft(null);
      setValidation(null);
      setConfirmAction(null);
      setDraftStep('generate');
      setNotice(null);
      try {
        const applied = receipt.flow && receipt.flow_version
          ? { flow: { ...receipt.flow }, version: receipt.flow_version }
          : await getFlowState(projectId);
        const latest = getEditorState();
        if (mounted.current && latest && editorIdentity(latest.flow) === editorIdentity(editor.flow)
          && applied.flow.flow_id === draft.flow_id) {
          onApplied(applied.flow, applied.version);
        } else if (mounted.current) {
          setNotice('The draft was applied on the server. Your current editor was preserved. Reload the saved Flow when ready.');
        }
      } catch {
        if (mounted.current) setNotice('The draft was applied. Reload the saved Flow to see the result.');
      }
    } catch (applyError) {
      setError(formatApiError(applyError));
    } finally {
      setWorking(false);
    }
  }

  async function handleDiscard() {
    if (!draft) return;
    try {
      setWorking(true);
      setError(null);
      setNotice(null);
      await discardProjectAIDraft(projectId, draft.flow_id);
      onPreview(null);
      setDraft(null);
      setValidation(null);
      setConfirmedItems(new Set());
      setConfirmAction(null);
      setDraftStep('generate');
      setNotice('Pending AI draft discarded. The current flow was not changed.');
    } catch (discardError) {
      closeConfirmation();
      setError(formatApiError(discardError));
    } finally {
      setWorking(false);
    }
  }

  return (
    <aside className="ai-draft-panel" aria-label="AI Draft Review">
      <header className="ai-draft-toolbar">
        <div className="ai-draft-heading">
          <h3>AI Draft Review</h3>
          <Sparkles size={18} aria-hidden="true" />
          <button className="icon-button" type="button" onClick={onClose} aria-label="Close AI Draft Review" title="Close AI Draft Review"><X size={16} aria-hidden="true" /></button>
        </div>
        {!loading && (
          <div className="workflow-stepper ai-stepper">
            {DRAFT_STEPS.map((step, index) => {
              const done = (
                (step.id === 'generate' && !!draft)
                || (step.id === 'validate' && !!validation?.valid)
                || (step.id === 'review' && !!draft && allConfirmed)
              );
              return (
                <button
                  key={step.id}
                  className={`${draftStep === step.id ? 'active' : ''} ${done ? 'done' : ''}`}
                  aria-label={`${index + 1} ${step.label}`}
                  aria-current={draftStep === step.id ? 'step' : undefined}
                  onClick={() => {
                    setShowConfirmations(false);
                    setDraftStep(step.id);
                  }}
                  disabled={step.id !== 'generate' && !draft}
                >
                  {done ? <CheckCircle2 size={14} /> : <span>{index + 1}</span>}
                  {step.label}
                </button>
              );
            })}
          </div>
        )}
        {(draftStep === 'review' || draftStep === 'apply') && required.length > 0 && (
          <p className="muted" role="status">{confirmedCount} of {required.length} confirmed</p>
        )}
      </header>

      {loading ? <div className="panel-state"><Loader2 size={18} className="spin" /> Loading draft…</div> : null}
      {error ? <div className="ai-review-message error" role="alert"><AlertTriangle size={16} /><span>{error}</span></div> : null}
      {notice ? <div className="ai-review-message success" role="status"><CheckCircle2 size={16} /><span>{notice}</span></div> : null}

      {!loading && (
        <div className="ai-draft-content" ref={reviewContentRef}>
          {draftStep === 'generate' && (
          <section className="ai-review-section">
            <h4>Generate draft</h4>
            {processedHb ? <p>Using the vendor-processed Hb template and its frozen input contract.</p> : (
              <>
                <label>Scenario
                  <SelectMenu aria-label="Scenario" value={scenario}
                    onChange={(value) => setScenario(value as AIDraftScenario)} options={SCENARIOS} />
                </label>
                <label>Recording format
                  <SelectMenu aria-label="Recording format" value={dataFormat} onChange={setDataFormat}
                    options={[{ value: 'snirf', label: 'SNIRF' }, { value: 'bids-snirf', label: 'BIDS-SNIRF' }]} />
                </label>
                {scenario === 'task' && (
                  <>
                    <label>Planned conditions
                      <input value={conditions} aria-describedby="ai-task-event-hint"
                        onChange={(event) => setConditions(event.target.value)} placeholder="Condition of interest, comparison condition" />
                    </label>
                    <p id="ai-task-event-hint">Enter the labels you want to compare. The template uses Control as the reference when present, or the last label otherwise.</p>
                    {checkingEvents && <p role="status">Checking recorded event labels…</p>}
                    {eventCheckError && <p role="status">Recorded event check unavailable. Generation will check the project data again.</p>}
                    {hasRecordedEvents && (
                      <div className="guided-plan-details">
                        <p><strong>Recorded labels in {countLabel(eventCoverage?.recordings ?? 0, 'recording')}</strong></p>
                        <div className="quick-entry-buttons" role="group" aria-label="Recorded labels">
                          {observedLabels.map(({ name, recordings }) => (
                            <button key={name} className="ghost-button" type="button"
                              disabled={working || plannedConditions.includes(name) || name.includes(',')}
                              onClick={() => setConditions([...plannedConditions, name].join(', '))}>
                              Add {name} ({recordings}/{eventCoverage?.recordings})
                            </button>
                          ))}
                        </div>
                        {incompleteEvents && <p role="alert">Some recordings have a missing or unreadable events table, or different labels. Review the files before generating this task draft.</p>}
                        {plannedConditions.length < 2 && <p>Choose at least two recorded labels to compare.</p>}
                        {unknownLabels.length > 0 && <p role="alert">Check the spelling of these unobserved labels: {unknownLabels.join(', ')}.</p>}
                        {observedLabels.length > 64 && <p role="alert">This draft supports up to 64 modeled labels. Review the event tables.</p>}
                        {additionalLabels.length > 0 && <p>Additional model terms get zero contrast weight: {additionalLabels.map((label) => label.name).join(', ')}.</p>}
                      </div>
                    )}
                  </>
                )}
              </>
            )}
            <label>Study name<input maxLength={256} value={studyName} onChange={(event) => setStudyName(event.target.value)} /></label>
            {aiSettings.mode === 'openai-compatible' && (
              <label>Analysis intent (optional)
                <textarea rows={3} maxLength={1600} value={researchIntent} aria-label="Analysis intent (optional)"
                  onChange={(event) => setResearchIntent(event.target.value)}
                  placeholder="Describe the design, planned comparison, or preprocessing preference." />
                <small>The selected model uses this intent to suggest settings within the chosen analysis template. Check the generated graph and assumptions before applying.</small>
              </label>
            )}
            <p>
              {aiSettings.mode === 'template' ? 'Using the local template.'
                : <>Model <strong>{aiSettings.model}</strong> · Provider <code>{aiSettings.provider_id}</code></>}
            </p>
            <button className="primary-button full-width" onClick={handleGenerate}
              disabled={working || readOnly || checkingEvents || eventCheckBlocksDraft}>
              {working ? <Loader2 size={15} className="spin" /> : <Sparkles size={15} />}
              {draft ? 'Replace pending draft' : 'Generate draft'}
            </button>
            {canReviewSaved && flowVersion && (
              <button type="button" className="ghost-button full-width"
                disabled={working || readOnly}
                onClick={() => prepareDraft(() => reviewSavedAIFlow(projectId, flowVersion))}>
                {draft ? 'Replace draft with saved parameters' : 'Review saved parameters'}
              </button>
            )}
            <p className="ai-safety-note">Review and confirm the draft before execution.</p>
          </section>
          )}

          {draft && ai && diff ? (
            <>
              {draftStep === 'validate' && (
              <section className="ai-review-section draft-summary">
                <h4>Draft summary</h4>
                <div className="draft-identity">
                  <strong>{draft.name}</strong>
                  <code>{draft.flow_id}</code>
                </div>
                <p>{draft.description}</p>
                <dl className="draft-metrics">
                  <div><dt>Draft nodes</dt><dd>{draft.flow_atoms.length}</dd></div>
                  <div><dt>Draft links</dt><dd>{draft.edges.length}</dd></div>
                  <div><dt>Model</dt><dd>{ai.model}</dd></div>
                </dl>
              </section>
              )}

              {draftStep === 'review' && !showConfirmations && (
              <section className="ai-review-section">
                <div className="section-title-row">
                  <h4>Diff from current flow</h4>
                  <button type="button" className="ghost-button compact" onClick={() => {
                    setShowConfirmations(true);
                    requestAnimationFrame(() => confirmationsHeadingRef.current?.focus({ preventScroll: true }));
                  }}>
                    Go to confirmations
                  </button>
                </div>
                <div className="diff-grid">
                  <span className="added">+{diff.added.length} added</span>
                  <span className="changed">~{diff.changed.length} changed</span>
                  <span className="removed">−{diff.removed.length} removed</span>
                  <span>Links: {diff.currentEdges} → {diff.draftEdges}</span>
                </div>
                {diff.added.length > 0 ? <p><strong>Added:</strong> {diff.added.join(', ')}</p> : null}
                {diff.removed.length > 0 ? <p><strong>Removed:</strong> {diff.removed.join(', ')}</p> : null}
                {diff.changed.length > 0 ? <p><strong>Changed:</strong> {diff.changed.join(', ')}</p> : null}
                {diff.changedParameters.length > 0 && (
                  <ParameterTable label="Changed parameters" rows={diff.changedParameters} />
                )}
                {diff.unchangedParameters.length > 0 && (
                  <details open={diff.changedParameters.length === 0}>
                    <summary>Unchanged parameters ({diff.unchangedParameters.length})</summary>
                    <ParameterTable label="Unchanged parameters" rows={diff.unchangedParameters} />
                  </details>
                )}
              </section>
              )}

              {draftStep === 'review' && !showConfirmations && (
              <section className="ai-review-section">
                <h4>Assumptions</h4>
                <ul>{ai.assumptions.map((item) => <li key={item}>{item}</li>)}</ul>
              </section>
              )}

              {draftStep === 'validate' && (
              <section className="ai-review-section">
                <div className="section-title-row"><h4>Validation & risks</h4>
                  <button className="ghost-button compact" onClick={handleValidate} disabled={working}>Validate draft</button>
                </div>
                {!validation ? <p>Run validation to inspect schema, graph, readiness, and risk rules.</p> : (
                  <div className="draft-validation">
                    <div className={`readiness ${validationStatus?.toLowerCase().replace(' ', '-')}`} role="status">
                      {validationStatus} · {countLabel(validation.errors.length, 'error')} · {countLabel(validation.risks.length, 'risk')}
                    </div>
                    {reviewRequired && <p>Review the draft and confirm the required items before applying. Other risks are listed below.</p>}
                    <div className="page-actions">
                      {validation.valid && <button type="button" className="primary-button compact" onClick={() => setDraftStep('review')}>Review draft</button>}
                      <button type="button" className="ghost-button compact" onClick={() => setDraftStep('generate')}>Edit draft inputs</button>
                    </div>
                    {validation.errors.map((item) => <div className="validation-item error" key={item}>{item}</div>)}
                    {validation.warnings.map((item) => <div className="validation-item warning" key={item}>{item}</div>)}
                    {validation.risks.map((risk) => (
                      <div className={`validation-item risk ${risk.severity}`} key={risk.risk_id}>
                        <strong>{risk.code || risk.severity}</strong><span>{risk.message}</span>
                        {risk.suggested_action ? <small>{risk.suggested_action}</small> : null}
                      </div>
                    ))}
                  </div>
                )}
              </section>
              )}

              {draftStep === 'review' && (
              <section className="ai-review-section confirmations">
                <div className="section-title-row">
                  <h4 ref={confirmationsHeadingRef} tabIndex={-1}>Required confirmations</h4>
                  {required.length > 0 && !allConfirmed && <button type="button" className="ghost-button compact"
                    onClick={() => reviewContentRef.current?.querySelector<HTMLInputElement>('.confirmation-item input:not(:checked)')?.focus()}>
                    Next unchecked
                  </button>}
                </div>
                {required.length === 0 ? <p>No explicit high-impact confirmations were generated.</p> : required.map((item) => (
                  <label className="confirmation-item" key={item}>
                    <input type="checkbox" checked={confirmedItems.has(item)} onChange={() => toggleConfirmation(item)} />
                    <span>{item}</span>
                  </label>
                ))}
                <label>Reviewer
                  <input value={reviewer} onChange={(event) => setReviewer(event.target.value)} placeholder="Name or email" />
                </label>
                <p className="ai-safety-note">Applying records the reviewer, timestamp, and exact confirmations. Remaining validation risks still block compile or execution.</p>
                {showConfirmations && <button type="button" className="ghost-button compact"
                  onClick={() => setShowConfirmations(false)}>Show changes and assumptions</button>}
              </section>
              )}

              {draftStep === 'apply' && (
              <section className="ai-review-section">
                <h4>Apply reviewed draft</h4>
                <p>{canApply ? 'All required confirmations are complete.' : 'Complete validation and the required reviewer fields before applying.'}</p>
                {!canApply && (
                  <button type="button" className="ghost-button compact" onClick={() => setDraftStep(validation?.valid ? 'review' : 'validate')}>
                    {validation?.valid ? 'Return to review' : 'Open validation'}
                  </button>
                )}
                <dl className="draft-metrics">
                  <div><dt>Draft nodes</dt><dd>{draft.flow_atoms.length}</dd></div>
                  <div><dt>Draft links</dt><dd>{draft.edges.length}</dd></div>
                </dl>
              </section>
              )}

              <button type="button" className="ghost-button compact"
                onClick={() => onPreview(previewing ? null : draft)} aria-pressed={previewing}>
                {previewing ? 'Show current Flow' : 'Preview draft graph'}
              </button>
            </>
          ) : null}
        </div>
      )}

      {draft && !loading && (
        <div className="ai-draft-actions" role="group" aria-label="Draft actions">
          <button ref={discardTriggerRef} className="ghost-button danger" type="button" onClick={() => setConfirmAction('discard')} disabled={working || readOnly}>
            <Trash2 size={15} aria-hidden="true" />Discard
          </button>
          <button ref={applyTriggerRef} className="primary-button" type="button" onClick={() => setConfirmAction('apply')} disabled={!canApply}>
            <ShieldCheck size={15} aria-hidden="true" />Apply reviewed draft
          </button>
        </div>
      )}

      {confirmAction ? (
        <div
          ref={confirmationRef}
          className="ai-review-confirmation"
          role="alertdialog"
          aria-modal="true"
          aria-label={confirmAction === 'apply' ? 'Apply AI draft' : 'Discard AI draft'}
          aria-describedby="ai-draft-confirmation-description"
          tabIndex={-1}
        >
          <strong>{confirmAction === 'apply' ? 'Replace the current flow?' : 'Discard the pending draft?'}</strong>
          <p id="ai-draft-confirmation-description">{confirmAction === 'apply'
            ? 'The reviewed draft will become the editable current flow. It will not execute automatically.'
            : 'The draft will be removed. The current Flow stays unchanged.'}</p>
          <div>
            <button className={confirmAction === 'apply' ? 'primary-button' : 'ghost-button danger'} onClick={confirmAction === 'apply' ? handleApply : handleDiscard} disabled={working}>
              {working ? 'Working…' : confirmAction === 'apply' ? 'Confirm apply' : 'Confirm discard'}
            </button>
            <button className="ghost-button" onClick={closeConfirmation} disabled={working}>Cancel</button>
          </div>
        </div>
      ) : null}
    </aside>
  );
}
