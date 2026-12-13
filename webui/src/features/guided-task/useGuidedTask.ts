import { useEffect, useRef, useState } from 'react';
import * as api from '../../api/client';
import { useStore } from '../../store';
import { useAttemptPolling } from '../execution/useAttemptPolling';
import { executionAttemptState } from '../execution/store';
import { normalizeFlowPayload } from '../flow/normalization';
import { projectRequestScope } from '../project/requestScope';
import { GUIDED_REVISION_CHANGED, readGuidedPlan } from './plan';

type ShortChannelChoice = api.GuidedTaskChoice['short_channel'] | '';

export function useGuidedTask(projectId: string) {
  const [task, setTask] = useState<api.GuidedTaskStatus | null>(null);
  const [record, setRecord] = useState('');
  const [positive, setPositive] = useState('');
  const [negative, setNegative] = useState('');
  const [short, setShort] = useState<ShortChannelChoice>('');
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(true);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [loadError, setLoadError] = useState('');
  const [loadRevision, setLoadRevision] = useState(0);
  const [plan, setPlan] = useState<api.TaskPlan | null>(null);
  const [confirmation, setConfirmation] = useState<api.TaskConfirmation | null>(null);
  const [job, setJob] = useState<api.TaskPreview | null>(null);
  const [formal, setFormal] = useState<api.ExecutionJob | null>(null);
  const [exported, setExported] = useState<api.ConfirmedExport | null>(null);
  const [exportReview, setExportReview] = useState<api.ExportPreview | null>(null);
  const lifetime = useRef<AbortSignal | null>(null);
  const performing = useRef(false);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    lifetime.current = signal;
    async function load() {
      try {
        const result = await api.getGuidedTask(projectId, '', signal);
        if (signal.aborted) return;
        if (!result.active) {
          setTask(result);
          return;
        }
        const [readiness, previews, attempts] = await Promise.all([
          api.getProjectStatus(projectId), api.listTaskPreviews(projectId),
          api.listExecutionAttempts(projectId),
        ]);
        if (signal.aborted) return;
        setTask(result);
        setJob(previews[0] ?? null);
        setFormal(attempts.find((item) => item.submission_scope?.startsWith('formal:')) ?? null);
        const selection = result.selection;
        if (!selection || !result.records.some((item) => item.record_id === selection.record_id)) return;
        const inspected = await api.getGuidedTask(projectId, selection.record_id, signal);
        if (signal.aborted) return;
        if (inspected.revision !== result.revision) throw new Error(GUIDED_REVISION_CHANGED);
        setTask(inspected);
        setRecord(selection.record_id);
        setPositive(selection.positive);
        setNegative(selection.negative);
        setShort(selection.short_channel);
        setReason(selection.omission_reason ?? '');
        if (!readiness.compiled || inspected.diagnostics.length) return;
        const saved = await readGuidedPlan(projectId, signal);
        if (signal.aborted) return;
        if (saved.revision !== inspected.revision) throw new Error(GUIDED_REVISION_CHANGED);
        setPlan(saved.plan);
        setConfirmation(saved.confirmation);
      } catch (failure) {
        if (signal.aborted) return;
        if (api.isStaleTaskPlan(failure)) {
          setPlan(null);
          setConfirmation(null);
          setError('The saved plan is out of date. Find recordings again or save and check the task to rebuild it.');
        } else {
          setLoadError(api.formatApiError(failure));
        }
      } finally {
        if (!signal.aborted) setBusy(false);
      }
    }
    void load();
    return () => controller.abort();
  }, [projectId, loadRevision]);

  useAttemptPolling(projectId, job, busy, api.getTaskPreview, setJob, setError);
  useAttemptPolling(projectId, formal, busy, api.getGuidedExecutionAttempt, setFormal, setError);

  useEffect(() => {
    if (!formal) return;
    const { project, currentAttempt } = useStore.getState();
    if (project?.id !== projectId || (currentAttempt && currentAttempt.attempt_id !== formal.attempt_id
      && currentAttempt.created_at >= formal.created_at)) return;
    useStore.setState((state) => executionAttemptState(formal, state.executionHistory));
  }, [projectId, formal]);

  const perform = async (action: (signal: AbortSignal) => Promise<void>) => {
    const signal = lifetime.current;
    if (!signal || signal.aborted || performing.current) return;
    performing.current = true;
    setError('');
    setMessage('');
    setBusy(true);
    try {
      await action(signal);
    } catch (failure) {
      if (!signal.aborted) setError(api.formatApiError(failure));
    } finally {
      performing.current = false;
      if (!signal.aborted) setBusy(false);
    }
  };

  const clearPlan = () => {
    setPlan(null);
    setConfirmation(null);
  };

  const chooseRecord = (next: string) => {
    setRecord(next);
    setPositive('');
    setNegative('');
    setShort('');
    setReason('');
  };

  const reloadTask = () => {
    setBusy(true);
    setLoadError('');
    setError('');
    setMessage('');
    clearPlan();
    chooseRecord('');
    setLoadRevision((revision) => revision + 1);
  };

  const discover = () => perform(async (signal) => {
    if (!task) return;
    const bound = await api.bindGuidedTask(projectId, task.revision);
    if (signal.aborted) return;
    setTask(bound);
    clearPlan();
    chooseRecord('');
  });

  const inspect = (next: string) => perform(async (signal) => {
    chooseRecord(next);
    if (!next) return;
    const inspected = await api.getGuidedTask(projectId, next, signal);
    if (signal.aborted) return;
    if (inspected.revision !== task?.revision) clearPlan();
    setTask(inspected);
  });

  const save = () => perform(async (signal) => {
    if (!task || !short) return;
    const persisted = normalizeFlowPayload(await api.getFlow(projectId));
    if (signal.aborted) return;
    const workspace = useStore.getState();
    if (workspace.project?.id === projectId && Object.keys(workspace.flow).length
      && JSON.stringify(normalizeFlowPayload(workspace.flow)) !== JSON.stringify(persisted)) {
      throw new Error('The expert Flow has unsaved changes. Open it and save your edits before changing this task.');
    }
    const refresh = projectRequestScope(useStore.getState).begin('guided-prepare', true, projectId);
    const prepared = await api.prepareGuidedTask(projectId, {
      record_id: record, positive, negative, short_channel: short,
      omission_reason: reason, revision: task.revision,
    });
    if (signal.aborted) return;
    const refreshed = await api.getGuidedTask(projectId, record, signal);
    if (signal.aborted) return;
    setTask(refreshed);
    const currentProject = useStore.getState().project;
    if (refresh.isCurrent() && currentProject?.id === projectId) {
      await useStore.getState().selectProject(currentProject);
    }
    if (signal.aborted) return;
    if (refreshed.revision !== prepared.revision) {
      clearPlan();
      throw new Error('The project changed after preparation. Check the current task before starting a preview.');
    }
    setPlan(prepared);
    setConfirmation((receipt) => receipt?.plan.plan_id === prepared.plan_id ? receipt : null);
    setMessage('The saved task passed Flow validation and compilation.');
  });

  const confirm = (approvedBy: string) => perform(async (signal) => {
    if (!plan || !task || !approvedBy.trim()) return;
    const receipt = await api.confirmGuidedPlan(projectId, plan, approvedBy.trim());
    if (signal.aborted) return;
    if (receipt.next_action === 'read_confirmation') {
      clearPlan();
      setMessage('Your confirmation was saved. The project changed afterward. Reload the task and review the current plan and approval before running.');
      return;
    }
    setConfirmation(receipt.confirmation);
    setTask({ ...task, revision: receipt.revision });
  });

  const startPreview = () => perform(async (signal) => {
    if (!confirmation) return;
    const storageKey = `fnirs-flow:preview:${projectId}:${confirmation.confirmation_id}`;
    let submissionKey = window.sessionStorage.getItem(storageKey);
    if (!submissionKey) {
      submissionKey = Array.from(crypto.getRandomValues(new Uint32Array(4)), (value) => value.toString(16)).join('-');
      window.sessionStorage.setItem(storageKey, submissionKey);
    }
    const preview = await api.startTaskPreview(projectId, record, confirmation.confirmation_id, submissionKey);
    if (signal.aborted) return;
    setJob(preview);
    window.sessionStorage.removeItem(storageKey);
  });

  const cancelPreview = () => perform(async (signal) => {
    if (!job) return;
    const cancelled = await api.cancelTaskPreview(projectId, job.attempt_id);
    if (!signal.aborted) setJob(cancelled);
  });

  const formalForPreview = formal?.submission_scope === `formal:${job?.attempt_id}` ? formal : null;
  const retryableFormal = formalForPreview && ['failed', 'partial', 'cancelled'].includes(formalForPreview.status)
    ? formalForPreview : null;

  const startFormal = () => perform(async (signal) => {
    if (!job || !confirmation) return;
    const submissionKey = retryableFormal
      ? `webui-formal-retry:${retryableFormal.attempt_id}`
      : `webui-formal:${job.attempt_id}`;
    const receipt = await api.startGuidedRun(projectId, {
      preview_id: job.attempt_id, confirmation_id: confirmation.confirmation_id,
      idempotency_key: submissionKey,
    });
    if (signal.aborted) return;
    setExported(null);
    setFormal(receipt);
  });

  const cancelFormal = () => perform(async (signal) => {
    if (!formal) return;
    const cancelled = await api.cancelExecutionAttempt(projectId, formal.attempt_id);
    if (!signal.aborted) setFormal(cancelled);
  });

  const exportFormal = () => perform(async (signal) => {
    if (!formal) return;
    const preview = await api.previewExport(projectId, formal.attempt_id, signal, true);
    if (signal.aborted) return;
    if (preview.snapshot_id !== formal.snapshot_id) throw new Error('The package no longer matches this run.');
    setExportReview(preview);
  });

  const confirmExport = (signature: string) => perform(async (signal) => {
    if (!formal || !exportReview || exportReview.run_id !== formal.attempt_id) return;
    try {
      const result = await api.exportPackage(projectId, {
        run_id: formal.attempt_id, review_id: exportReview.review_id,
        ...(exportReview.archive_action === 'archive' && { archived_by: signature.trim() }),
      }, true);
      if (signal.aborted) return;
      if (!result.verified || result.run_id !== formal.attempt_id || result.snapshot_id !== formal.snapshot_id) {
        throw new Error('The exported package did not verify for this formal run.');
      }
      setExported(result);
      if (result.archive || result.archive_error) {
        void useStore.getState().refreshExecutionHistory();
        void useStore.getState().refreshStatus();
      }
    } finally {
      if (!signal.aborted) setExportReview(null);
    }
  });

  return {
    task, record, positive, setPositive, negative, setNegative, short, setShort, reason, setReason,
    busy, message, error, loadError, reloadTask, plan, confirmation, job, formal, formalForPreview, retryableFormal, exported,
    exportReview, confirmExport, cancelExport: () => setExportReview(null),
    discover, inspect, save, confirm, startPreview, cancelPreview, startFormal, cancelFormal, exportFormal,
  };
}
