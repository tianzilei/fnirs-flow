import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import type { StoreGet, StoreSet, StoreState } from '../src/store/types.ts';
import type { TaskPlan } from '../src/api/client.ts';

// Resolve the same TypeScript feature modules used by the application, replacing
// only their HTTP boundary. Each Node test file has its own module context.
let api: Record<string, (...args: any[]) => any> = {};
(globalThis as any).__storeRequestApi = () => api;
const apiNames = ['getFlowState', 'getProjectStatus', 'getImportStatus', 'getCompileResult', 'getDataWorkspace', 'getSavedFlowValidation',
  'listExecutionAttempts', 'getExecutionAttempt', 'updateFlow', 'validateFlow', 'previewFlowValidation', 'compileFlow', 'discoverData',
  'executeProject', 'dryRun', 'cancelExecutionAttempt', 'subscribeProgress', 'formatApiError', 'isFlowVersionConflict', 'isExecutionActive',
  'getGuidedTask', 'getGuidedPlan', 'getGuidedConfirmation'];
registerHooks({
  resolve(specifier, context, next) {
    if (specifier.endsWith('/api/client')) return { url: 'store-test:api', shortCircuit: true };
    if (specifier.startsWith('.') && context.parentURL?.startsWith('file:')) {
      const candidate = new URL(`${specifier}.ts`, context.parentURL);
      if (existsSync(fileURLToPath(candidate))) return next(candidate.href, context);
    }
    return next(specifier, context);
  },
  load(url, context, next) {
    if (url === 'store-test:api') return { format: 'module', shortCircuit: true,
      source: apiNames.map((name) => `export const ${name} = (...args) => globalThis.__storeRequestApi()['${name}'](...args);`).join('\n') };
    return next(url, context);
  },
});

const { createProjectActions, selectProject } = await import('../src/features/project/store.ts');
const { createFlowActions, selectFlow } = await import('../src/features/flow/store.ts');
const { createDataActions, selectDiscoverResult, selectParticipantTableResult } = await import('../src/features/data/store.ts');
const { createExecutionActions, selectRuns, selectCurrentAttempt, selectProgressEvents } = await import('../src/features/execution/store.ts');
const { excludedConditions, readSavedGuidedPlan } = await import('../src/features/guided-task/plan.ts');

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function setup() {
  api = {
    getFlowState: async (id) => ({ flow: { name: id, flow_atoms: [] }, version: `v-${id}` }),
    getImportStatus: async () => ({}), getProjectStatus: async (id) => ({ project_id: id }),
    getDataWorkspace: async () => ({ discovery: null, participant_table: null }),
    getSavedFlowValidation: async (id) => ({ flow_version: `v-${id}`, result: null }),
    listExecutionAttempts: async () => [], updateFlow: async () => ({ flow_version: 'saved-version' }),
    isExecutionActive: (job) => ['queued', 'running', 'cancelling'].includes(job?.status),
    formatApiError: (error) => String(error), isFlowVersionConflict: (error) => error?.code === 'FLOW_VERSION_CONFLICT',
  };
  let state = { project: { id: 'A' }, flow: { name: 'draft A', flow_atoms: [] }, flowVersion: 'v-A',
    flowConflict: false, readiness: null, currentAttempt: null, loading: false, validating: false,
    loadingProjectHistory: false, executionHistory: [], executionHistoryError: '', error: null, runs: [] } as unknown as StoreState;
  const get: StoreGet = () => state;
  const set: StoreSet = (partial) => { state = { ...state, ...(typeof partial === 'function' ? partial(state) : partial) }; };
  state = { ...state, ...createProjectActions(set, get), ...createFlowActions(set, get),
    ...createDataActions(set, get), ...createExecutionActions(set, get) };
  const select = async (id: string) => state.selectProject({ id } as any);
  return { get, set, select };
}

for (const operation of ['discover', 'validate', 'execute'] as const) {
  for (const revisit of [false, true]) {
    test(`${operation} cannot overwrite another project${revisit ? ' after A→B→A' : ''}`, async () => {
      const store = setup();
      const pending = deferred<any>();
      const entered = deferred<void>();
      api.discoverData = api.validateFlow = api.executeProject = () => { entered.resolve(); return pending.promise; };
      const operationPromise = operation === 'discover' ? store.get().discover('dataset-A') : store.get()[operation]();
      await entered.promise;
      await store.select('B');
      if (revisit) await store.select('A');
      const before = { ...store.get() };
      pending.resolve(operation === 'discover' ? { files: 1, runs: 1 } : operation === 'validate'
        ? { is_valid: true, errors: [], warnings: [] }
        : { status: 'completed', attempt_id: 'old-A', result: { runs: [{ run_id: 'old-A' }] } });
      await operationPromise;
      assert.equal(store.get().validation, before.validation);
      assert.equal(store.get().discoverResult, before.discoverResult);
      assert.equal(store.get().currentAttempt, before.currentAttempt);
      assert.equal(store.get().readiness, before.readiness);
    });
  }
}

test('newer discovery wins when responses arrive in reverse order', async () => {
  const store = setup();
  const first = deferred<any>();
  api.discoverData = (id, dataset) => dataset === 'old' ? first.promise : Promise.resolve({ dataset_id: 'new', files: 2, runs: 2 });
  const old = store.get().discover('old');
  await store.get().discover('new');
  first.resolve({ dataset_id: 'old', files: 1, runs: 1 });
  await old;
  assert.equal((store.get().discoverResult as any).dataset_id, 'new');
});

test('reopening restores saved data before compile and a late workspace read cannot overwrite newer discovery', async () => {
  const store = setup();
  api.getDataWorkspace = async () => ({
    discovery: { dataset_id: 'saved' }, participant_table: { table_path: 'metadata/cohort.csv' },
  });
  await store.select('A');
  assert.equal(store.get().discoverResult?.dataset_id, 'saved');
  assert.equal(store.get().participantTableResult?.table_path, 'metadata/cohort.csv');

  const pending = deferred<any>();
  const entered = deferred<void>();
  api.getDataWorkspace = () => { entered.resolve(); return pending.promise; };
  const reopening = store.select('A');
  await entered.promise;
  api.discoverData = async () => ({ dataset_id: 'new', files: 1, runs: 1 });
  await store.get().discover('new');
  pending.resolve({ discovery: { dataset_id: 'saved' }, participant_table: { table_path: 'old.csv' } });
  await reopening;
  assert.equal(store.get().discoverResult?.dataset_id, 'new');
  assert.equal(store.get().participantTableResult, null);
});

test('editing the draft invalidates a pending validation', async () => {
  const store = setup();
  const pending = deferred<any>();
  const entered = deferred<void>();
  api.validateFlow = () => { entered.resolve(); return pending.promise; };
  const promise = store.get().validate();
  await entered.promise;
  store.get().setFlow({ name: 'edited', flow_atoms: [] });
  pending.resolve({ is_valid: true, errors: [], warnings: [] });
  await promise;
  assert.equal(store.get().validation, null);
  assert.equal(store.get().loading, false);
});

test('validation from the saved Flow survives a status failure and reopening without a new save', async () => {
  const store = setup();
  const result = { is_valid: false, errors: [], warnings: [], risks: [{ severity: 'fatal' }] };
  await store.select('A');
  api.updateFlow = async () => { throw new Error('Already saved'); };
  api.validateFlow = async () => result;
  api.getProjectStatus = async () => { throw new Error('Status unavailable'); };
  await store.get().validate();
  assert.equal(store.get().validation, result);
  assert.equal(store.get().validating, false);

  api.getSavedFlowValidation = async () => ({ flow_version: 'v-A', result });
  await store.select('A');
  assert.equal(store.get().validation, result);
  await store.select('B');
  assert.equal(store.get().validation, null);
});

test('automatic checks keep warnings visible, ignore old results, and stop after all issues clear', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const store = setup();
  const initial = { is_valid: true, errors: [], warnings: ['Unresolved warning'], risks: [] };
  const resolved = { is_valid: true, errors: [], warnings: [], risks: [] };
  const old = deferred<typeof initial>();
  const checkedFlows: string[] = [];
  api.previewFlowValidation = async (_id, flow) => {
    checkedFlows.push(flow.name);
    if (flow.name === 'first') return old.promise;
    if (flow.name === 'second') throw new Error('Temporary failure');
    return resolved;
  };
  store.set({ validation: initial });
  store.get().setFlow({ name: 'first', flow_atoms: [] });
  assert.equal(store.get().validation, initial);
  assert.equal(store.get().validationRefresh?.status, 'pending');
  t.mock.timers.tick(500);
  store.get().setFlow({ name: 'discarded edit', flow_atoms: [] });
  store.get().setFlow({ name: 'second', flow_atoms: [] });
  t.mock.timers.tick(500);
  await Promise.resolve();
  assert.deepEqual(checkedFlows, ['first', 'second']);
  assert.equal(store.get().validationRefresh?.status, 'failed');
  assert.equal(store.get().validation, initial);

  api.previewFlowValidation = async () => resolved;
  store.get().retryValidationRefresh();
  t.mock.timers.tick(1);
  await Promise.resolve();
  assert.equal(store.get().validation, resolved);
  old.resolve(initial);
  await old.promise;
  assert.equal(store.get().validation, resolved);

  store.get().setFlow({ name: 'after resolution', flow_atoms: [] });
  t.mock.timers.tick(500);
  assert.equal(store.get().validation, null);
  assert.equal(store.get().validationRefresh, null);
});

test('editing a Flow keeps the completed attempt available as project history', async () => {
  const store = setup();
  const runs = [{ run_id: 'recording-01', status: 'completed', atom_results: [], artifacts: [] }];
  const attempt = { attempt_id: 'previous-run', status: 'completed', result: { runs } } as StoreState['currentAttempt'];
  const executeInfo = { attempt_id: 'previous-run', successful: 1, failed: 0, failure_ids: [] };
  store.set({ currentAttempt: attempt, runs, executeInfo });
  store.get().setFlow({ name: 'Edited plan', flow_atoms: [] });

  assert.equal(store.get().currentAttempt, attempt);
  assert.equal(store.get().runs, runs);
  assert.equal(store.get().executeInfo, executeInfo);
  assert.equal(store.get().compileResult, null);
});

test('canvas layout changes leave a pending validation active', async () => {
  const store = setup();
  const pending = deferred<any>();
  const entered = deferred<void>();
  api.validateFlow = () => { entered.resolve(); return pending.promise; };
  const validation = store.get().validate();
  await entered.promise;
  const flow = { ...store.get().flow, flow_atoms: [{ id: 'atom', position: { x: 24, y: 36 } }] };
  store.get().setFlow(flow, true);
  pending.resolve({ is_valid: true, errors: [], warnings: [] });
  await validation;
  assert.equal(store.get().validation?.is_valid, true);
  assert.deepEqual(store.get().flow.flow_atoms, flow.flow_atoms);
});

test('an early draft edit does not interrupt loading saved runs', async () => {
  const store = setup();
  const entered = deferred<void>();
  const savedStatus = deferred<Record<string, unknown>>();
  api.getProjectStatus = () => { entered.resolve(); return savedStatus.promise; };
  api.listExecutionAttempts = async () => [{ attempt_id: 'saved-run', status: 'completed' }];
  const opened = store.select('B');
  await entered.promise;
  store.get().setFlow({ name: 'Edited while opening', flow_atoms: [] });
  assert.equal(store.get().loadingProjectHistory, true);
  savedStatus.resolve({ project_id: 'B' });
  await opened;
  assert.equal(store.get().flow.name, 'Edited while opening');
  assert.equal(store.get().currentAttempt?.attempt_id, 'saved-run');
  assert.equal(store.get().loadingProjectHistory, false);
});

test('history refresh cannot replace a newer execution or another project', async () => {
  const store = setup();
  const attempts = [{ attempt_id: 'one', status: 'completed' }, { attempt_id: 'zero', status: 'failed' }];
  api.listExecutionAttempts = async () => attempts;
  await store.select('A');
  assert.deepEqual(store.get().executionHistory, attempts);
  const initial = deferred<any[]>();
  api.listExecutionAttempts = () => initial.promise;
  const load = store.get().refreshExecutionHistory();
  api.executeProject = async () => ({ attempt_id: 'two', status: 'completed', result: { runs: [] } });
  await store.get().execute();
  initial.resolve(attempts);
  await load;
  assert.deepEqual(store.get().executionHistory.map(job => job.attempt_id), ['two', 'one', 'zero']);
  const previous = deferred<any[]>();
  api.listExecutionAttempts = () => previous.promise;
  const refresh = store.get().refreshExecutionHistory();
  api.listExecutionAttempts = async () => [];
  await store.select('B');
  previous.resolve(attempts);
  await refresh;
  assert.deepEqual(store.get().executionHistory, []);
  assert.equal(store.get().currentAttempt, null);
});

test('an unavailable history can be refreshed without discarding the dry run', async () => {
  const store = setup();
  api.listExecutionAttempts = async () => { throw new Error('History unavailable'); };
  await store.select('B');
  assert.match(store.get().executionHistoryError, /History unavailable/);
  api.dryRun = async () => ({ planned_runs: [{ run_id: 'planned-only', status: 'planned' }] });
  await store.get().dryRun();
  api.listExecutionAttempts = async () => [{ attempt_id: 'saved', status: 'completed', result: { runs: [] } }];
  await store.get().refreshExecutionHistory();
  assert.equal(store.get().executionHistoryError, '');
  assert.equal(store.get().executionHistory[0].attempt_id, 'saved');
  assert.equal(store.get().dryRunResult?.planned_runs[0].run_id, 'planned-only');
  assert.deepEqual(store.get().runs, []);
});

test('progress replay is deduplicated within each attempt', () => {
  const store = setup();
  store.set({ progressEvents: [] });
  let emit!: (event: Record<string, unknown>) => void;
  api.subscribeProgress = (_id, callback) => { emit = callback; return () => {}; };
  const close = store.get().subscribeExecutionProgress('A');
  for (const attempt_id of ['old', 'new']) {
    for (const sequence of [1, 2, 1, 2, 3]) emit({ attempt_id, sequence, type: 'atom_completed' });
  }
  close();
  assert.deepEqual(store.get().progressEvents.map(event => event.sequence), [1, 2, 3, 1, 2, 3]);
});

test('save conflicts preserve the draft and its base until explicit reload', async () => {
  const store = setup();
  api.updateFlow = async () => { throw { code: 'FLOW_VERSION_CONFLICT' }; };
  await store.get().saveFlow();
  assert.equal(store.get().flow.name, 'draft A');
  assert.equal(store.get().flowVersion, 'v-A');
  assert.equal(store.get().flowConflict, true);
  await store.get().reloadFlow();
  assert.equal(store.get().flow.name, 'A');
  assert.equal(store.get().flowConflict, false);
});

test('a save acknowledgement advances the base without erasing later local edits', async () => {
  const store = setup();
  const pending = deferred<{ flow_version: string }>();
  api.updateFlow = () => pending.promise;
  const promise = store.get().saveFlow();
  store.get().setFlow({ name: 'later draft', flow_atoms: [] });
  pending.resolve({ flow_version: 'saved-A' });
  await promise;
  assert.equal(store.get().flow.name, 'later draft');
  assert.equal(store.get().flowVersion, 'saved-A');
});

test('late failures and progress messages cannot pollute the new project', async () => {
  const store = setup();
  const pending = deferred<any>();
  const entered = deferred<void>();
  let callback!: (event: any) => void;
  api.subscribeProgress = (_id, listener) => { callback = listener; return () => {}; };
  store.get().subscribeExecutionProgress('A');
  api.validateFlow = () => { entered.resolve(); return pending.promise; };
  const promise = store.get().validate();
  await entered.promise;
  await store.select('B');
  pending.reject(new Error('old failure'));
  callback({ project_id: 'A' });
  await promise;
  assert.equal(store.get().error, null);
  assert.deepEqual(store.get().progressEvents, []);
});

test('workspace selectors keep snapshot identity across unrelated store updates', () => {
  const store = setup();
  store.set({ discoverResult: {} as StoreState['discoverResult'],
    participantTableResult: {} as StoreState['participantTableResult'], progressEvents: [] });
  const selectors = [selectProject, selectFlow, selectDiscoverResult, selectParticipantTableResult,
    selectRuns, selectCurrentAttempt, selectProgressEvents];
  const values = selectors.map((select) => select(store.get()));
  store.set({ loading: true });
  selectors.forEach((select, index) => assert.strictEqual(select(store.get()), values[index]));
});

test('closed progress streams ignore late callbacks while the project is still selected', () => {
  const store = setup();
  store.set({ progressEvents: [] });
  let emit!: (event: any) => void;
  let closed = false;
  api.subscribeProgress = (_id, listener) => {
    emit = listener;
    return () => { closed = true; };
  };
  const close = store.get().subscribeExecutionProgress('A');
  emit({ type: 'run_started', project_id: 'A' });
  close();
  emit({ type: 'run_finished', project_id: 'A' });
  assert.equal(closed, true);
  assert.deepEqual(store.get().progressEvents, [{ type: 'run_started', project_id: 'A' }]);
});

test('guided observability uses the confirmed plan and reports both policy and record exclusions', async () => {
  setup();
  const approved = {
    revision: 4, effective_parameters: { design_matrix: { excluded_event_conditions: ['ignored'] } },
    records: { first: { excluded_conditions: { ignored: 'entry_policy', dropped: 'entry_policy' } } },
  } as unknown as TaskPlan;
  api.getGuidedTask = async () => ({ active: true, selection: {}, records: [{}], revision: 5 });
  api.getGuidedConfirmation = async () => ({
    status: 'current', confirmation: { plan: approved }, revision: 5,
  });
  const saved = await readSavedGuidedPlan('A', new AbortController().signal);
  assert.ok(saved);
  assert.strictEqual(saved.plan, approved);
  assert.equal(saved.revision, 5);
  assert.deepEqual(excludedConditions(approved), ['ignored', 'dropped']);
});

test('guided observability rejects a plan and confirmation read across project revisions', async () => {
  setup();
  api.getGuidedTask = async () => ({ active: true, selection: {}, records: [{}], revision: 5 });
  api.getGuidedConfirmation = async () => ({ status: 'stale', revision: 5 });
  api.getGuidedPlan = async () => ({ revision: 6 });
  await assert.rejects(readSavedGuidedPlan('A', new AbortController().signal), /project changed/);
});

test('reselection preserves only the matching draft and its original optimistic lock', async () => {
  const store = setup();
  await store.select('A');
  store.get().setFlow({ name: 'unsaved A' });
  await store.select('A');
  assert.equal(store.get().flow.name, 'unsaved A');
  await store.select('B');
  assert.equal(store.get().flow.name, 'B');
  api.getFlowState = async () => ({ flow: { name: 'edited elsewhere' }, version: 'new' });
  await store.select('A');
  assert.equal(store.get().flow.name, 'unsaved A');
  assert.equal(store.get().flowVersion, 'v-A');
  assert.equal(store.get().flowConflict, true);
  await store.get().reloadFlow();
  await store.select('A');
  assert.equal(store.get().flow.name, 'edited elsewhere');
  assert.equal(store.get().flowConflict, false);
});

test('a failed Flow load can be retried without losing the draft', async () => {
  const store = setup();
  await store.select('A');
  store.get().setFlow({ name: 'preserve me' });
  const load = api.getFlowState;
  api.getFlowState = async () => { throw new Error('unavailable'); };
  await store.select('A');
  assert.match(store.get().flowLoadError, /unavailable/);
  assert.equal(store.get().flowVersion, null);
  api.getFlowState = load;
  await store.select('A');
  assert.equal(store.get().flowLoadError, '');
  assert.equal(store.get().flow.name, 'preserve me');
});

test('only layout changes can reuse a compiled plan', async () => {
  const store = setup();
  api.getFlowState = async () => ({ flow: { flow_atoms: [{ id: 'source', position: { x: 0, y: 0 } }] }, version: '1' });
  api.getProjectStatus = async () => ({ compiled: true, data_discovered: true });
  await store.select('A');
  store.get().setFlow({ flow_atoms: [{ id: 'source', position: { x: 4, y: 5 } }] }, true);
  assert.equal(store.get().projectStatus().dirty, true);
  assert.equal(store.get().projectStatus().runBlocker, '');
  store.get().setFlow({ flow_atoms: [{ id: 'changed' }] }, true);
  assert.notEqual(store.get().projectStatus().runBlocker, '');
});
