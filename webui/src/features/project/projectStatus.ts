import { hasAnalysisChanges, hasDraftChanges } from '../flow/editorIdentity.ts';
import type { StoreState } from '../../store/types';

const EMPTY_QUARANTINED_ATOMS: string[] = [];

export const selectProjectStatus = (state: StoreState) => {
  const { project, flow, validation, compileResult, discoverResult, executeInfo, readiness, currentAttempt } = state;
  const running = ['queued', 'running', 'cancelling'].includes(currentAttempt?.status ?? '');
  const hasFatalRisk = validation?.risks?.some(
    (risk: Record<string, unknown>) => risk.severity === 'fatal',
  ) ?? false;
  const dirty = hasDraftChanges(flow, state.savedFlow);
  const analysisChanged = dirty && hasAnalysisChanges(flow, state.savedFlow);
  const compiled = !analysisChanged && (!!compileResult || !!readiness?.compiled);
  const dataDiscovered = !!discoverResult || !!readiness?.data_discovered;
  const quarantinedAtoms = readiness?.quarantined_atoms ?? EMPTY_QUARANTINED_ATOMS;
  const needsReview = !!(quarantinedAtoms.length || state.importStatus?.quarantined_atoms?.length);
  const runBlocker = needsReview ? 'Review quarantined atoms in Runs before running the analysis.'
    : hasFatalRisk ? 'Resolve fatal risks in Checks before running the analysis.'
    : validation && !validation.is_valid ? 'Resolve validation errors in Checks before running the analysis.'
    : analysisChanged ? 'Save and compile the current draft before running the analysis.'
    : !compiled ? 'Compile the Flow before running the analysis.'
    : !dataDiscovered ? 'Find or relink the data before running the analysis.'
    : running ? 'Wait for the active run to finish or cancel it in Runs.'
    : '';
  return {
    selected: !!project,
    dirty,
    runBlocker,
    flowSaved: !dirty && (readiness?.flow_saved ?? Boolean(state.savedFlow && Object.keys(state.savedFlow).length)),
    validated: !dirty && !state.validationRefresh && (validation ? validation.is_valid && !hasFatalRisk : !!readiness?.validated),
    compiled,
    dataDiscovered,
    executed: !running && (executeInfo ? executeInfo.successful > 0 && executeInfo.failed === 0
      : Boolean(readiness?.executed && readiness.last_execution_status !== 'failed'
        && readiness.last_execution_status !== 'cancelled')),
    hasFatalRisk,
    quarantinedAtoms,
  };
};
