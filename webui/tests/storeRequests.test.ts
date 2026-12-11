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
const apiNames = ['getFlowState', 'getProjectStatus', 'getImportStatus', 'getCompileResult', 'getDiscoverResult',
  'listExecutionAttempts', 'getExecutionAttempt', 'updateFlow', 'validateFlow', 'compileFlow', 'discoverData',
  'executeProject', 'dryRun', 'cancelExecutionAttempt', 'subscribeProgress', 'formatApiError', 'isFlowVersionConflict',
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
    listExecutionAttempts: async () => [], updateFlow: async () => 'saved-version',
    formatApiError: (error) => String(error), isFlowVersionConflict: (error) => error?.code === 'FLOW_VERSION_CONFLICT',
  };
  let state = { project: { id: 'A' }, flow: { name: 'draft A', flow_atoms: [] }, flowVersion: 'v-A',
    flowConflict: false, readiness: null, currentAttempt: null, loading: false, error: null, runs: [] } as unknown as StoreState;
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
  const pending = deferred<string>();
  api.updateFlow = () => pending.promise;
  const promise = store.get().saveFlow();
  store.get().setFlow({ name: 'later draft', flow_atoms: [] });
  pending.resolve('saved-A');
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
