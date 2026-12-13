import { expect, test } from '@playwright/test';
import { completedExecutionResult, installProjectApi, json } from './support/apiMocks.ts';

const firstRun = completedExecutionResult.runs[0];
const latest = {
  project_id: 'p1', attempt_id: 'newest', created_at: '2026-12-12T04:19:00Z', status: 'completed',
  snapshot_id: 'snap-new',
  result: { ...completedExecutionResult, attempt_id: 'newest' },
};
const old = {
  project_id: 'p1', attempt_id: 'older', created_at: '2026-12-12T03:18:00Z', status: 'partial',
  snapshot_id: 'snap-old',
  result: {
    ...completedExecutionResult, attempt_id: 'older', total_runs: 2, successful: 1, failed: 1, failure_ids: ['run-B'],
    runs: [{
      ...firstRun, atom_results: [
        firstRun.atom_results[0],
        { atom_id: 'study_design_8', status: 'completed', output_handles: { design_spec: {} } },
        { atom_id: 'read_run_2', status: 'completed' },
        firstRun.atom_results[1],
      ],
    }, {
      run_id: 'run-B', status: 'failed', atom_results: [
        { atom_id: 'read_run_2', status: 'failed', error: 'Unreadable recording' },
        { atom_id: 'glm_4', status: 'skipped', warnings: ['Missing upstream input'] },
      ],
    }],
  },
};
const cancelled = {
  project_id: 'p1', attempt_id: 'cancel-1', created_at: '2026-12-11T09:00:00Z', status: 'cancelled',
};

test('execution history opens each saved attempt without mixing results, actions or progress', async ({ page }) => {
  await installProjectApi(page, { value: { flow_id: 'flow-1', nodes: [], edges: [] } });
  const writes: string[] = [];
  page.on('request', (req) => { if (req.method() !== 'GET') writes.push(req.url()); });
  await page.route('**/api/projects/p1/attempts', (route) => json(route, [latest, old, cancelled]));
  await page.route('**/api/projects/p1/progress', (route) => route.fulfill({
    contentType: 'text/event-stream', body: [
      { attempt_id: 'older', type: 'atom_completed', atom_id: 'stale_event' },
      { attempt_id: 'newest', type: 'atom_started', atom_id: 'first_event', sequence: 1 },
      { attempt_id: 'newest', type: 'atom_completed', atom_id: 'last_event', sequence: 2 },
    ].map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''),
  }));
  await page.goto('/projects/p1/runs');
  const history = page.getByRole('region', { name: 'Execution History' });
  const entries = history.locator('.history-attempt');
  const table = page.locator('.run-table-panel');
  const events = page.locator('.event-item');
  const open = page.getByRole('button', { name: 'Show atom details for sub-01_task-tapping' });
  await expect(entries).toHaveCount(3);
  await expect(entries.first()).toHaveAttribute('aria-current', 'page');
  await expect(entries.first()).toContainText('newest');
  await page.setViewportSize({ width: 1280, height: 800 });
  const side = await history.boundingBox();
  const list = await table.boundingBox();
  expect(side!.x).toBeGreaterThanOrEqual(list!.x + list!.width);
  await expect(table).toBeVisible();
  expect(await table.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  await page.setViewportSize({ width: 900, height: 680 });
  const top = await history.boundingBox();
  expect(top!.y + top!.height).toBeLessThanOrEqual((await table.boundingBox())!.y);
  await expect(entries.first()).toBeInViewport();
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(events.first()).toContainText('first_event');
  await expect(events.last()).toContainText('last_event');
  await expect(page.getByText('stale_event')).toHaveCount(0);
  await open.click();
  await expect(page.getByRole('button', { name: 'Copy portable URI' })).toBeVisible();
  await entries.nth(1).press('Enter');
  await expect(page).toHaveURL(/runs\?attempt=older$/);
  await expect(entries.nth(1)).toHaveAttribute('aria-current', 'page');
  await expect(table).toContainText('Attempt older');
  await expect(table).toContainText('run-B');
  await expect(page.locator('.summary-block dd').last()).toHaveText('run-B');
  await expect(events).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'View results' })).toHaveAttribute('href', '/projects/p1/results?run_id=older');
  await expect(history.getByRole('link', { name: 'Open results for older' })).toHaveAttribute('href', '/projects/p1/results?run_id=older');
  await expect(history.getByRole('link', { name: 'Open results for cancel-1' })).toHaveCount(0);
  await expect(open).toHaveAttribute('aria-expanded', 'false');
  await open.click();
  const headings = page.locator('.atom-result-heading');
  await expect(table).not.toContainText('[object Object]');
  await expect(headings.locator('.execution-step')).toHaveText(['Step 1', 'Step 2', 'Step 3']);
  await expect(headings.locator('code')).toHaveText(['study_design_8', 'read_run_2', 'channel_output', 'dataset_discovery']);
  await expect(headings.last().locator('.execution-step')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Copy portable URI' })).toHaveCount(0);
  await expect(page.getByText('/tmp/sub-01_channel_results.json')).toHaveCount(0);
  await page.getByRole('button', { name: 'Show atom details for run-B' }).click();
  await expect(headings.locator('.execution-step')).toHaveText(['Step 1']);
  await expect(table).toContainText('Unreadable recording');
  await expect(table).toContainText('Missing upstream input');
  await page.reload();
  await expect(table).toContainText('Attempt older');
  await entries.last().click();
  await expect(table).toContainText('No recording results were saved');
  await expect(page.getByRole('heading', { name: 'Execution Summary' })).toHaveCount(0);
  await page.getByRole('link', { name: 'Back to latest' }).click();
  await expect(table).toContainText('Attempt newest');
  await expect(table).not.toContainText('run-B');
  await page.goto('/projects/p1/runs?attempt=missing');
  await expect(page.getByRole('alert')).toContainText('unavailable');
  await expect(open).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'View results' })).toHaveCount(0);
  expect(writes).toEqual([]);
});

test('Results identifies the execution and returns to the latest data on the same tab', async ({ page }) => {
  await installProjectApi(page, { value: { flow_id: 'flow-1', nodes: [], edges: [] } });
  await page.route('**/api/projects/p1/attempts', (route) => json(route, [latest, old]));
  await page.route('**/api/projects/p1/attempts/newest', (route) => json(route, latest));
  await page.route('**/api/projects/p1/attempts/older', (route) => json(route, old));
  await page.route('**/api/projects/p1/results/**', (route) => {
    const url = new URL(route.request().url());
    const kind = url.pathname.split('/').pop()!;
    return json(route, { kind, file_count: 1, figures: [], files: [
      { path: 'result.json', data: [{ value: `${kind}-${url.searchParams.get('run_id')}` }] },
    ] });
  });
  const header = page.locator('.results-workspace .page-header');
  const back = header.getByRole('link', { name: 'Back to latest' });
  const assertExecution = async (record: typeof latest | typeof old, label: string) => {
    await expect(header.getByText(label, { exact: true })).toBeVisible();
    await expect(header.locator('time')).toHaveAttribute('datetime', record.created_at);
    await expect(header.getByText(record.attempt_id, { exact: true })).toBeVisible();
    await expect(header.getByText(record.snapshot_id, { exact: true })).toBeVisible();
  };
  await page.goto('/projects/p1/results');
  await assertExecution(latest, 'Latest');
  await expect(back).toHaveCount(0);
  await page.goto('/projects/p1/results?run_id=newest');
  await assertExecution(latest, 'Latest');
  await expect(back).toHaveCount(0);
  await page.goto('/projects/p1/results?run_id=older');
  await assertExecution(old, 'Historical');
  await page.reload();
  await assertExecution(old, 'Historical');
  await page.getByRole('tab', { name: 'QC Results' }).click();
  await expect(page.getByText('qc-older')).toBeVisible();
  await back.click();
  await expect(page).toHaveURL(/\/projects\/p1\/results$/);
  await assertExecution(latest, 'Latest');
  await expect(page.getByText('qc-newest')).toBeVisible();
  await expect(page.getByText('qc-older')).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Export this run' })).toHaveAttribute('href', '/projects/p1/package?run_id=newest');
});

test('Results never labels an older output as latest when the newest attempt has no results', async ({ page }) => {
  await installProjectApi(page, { value: { flow_id: 'flow-1', nodes: [], edges: [] } });
  await page.route('**/api/projects/p1/attempts', (route) => json(route, [
    { ...cancelled, created_at: '2026-12-12T05:00:00Z' }, latest,
  ]));
  await page.goto('/projects/p1/results');
  const header = page.locator('.results-workspace .page-header');
  await expect(header).toContainText('Latest');
  await expect(header).toContainText('cancel-1');
  await expect(page.getByText('No results were saved for the latest execution.')).toBeVisible();
  await expect(page.getByRole('tablist', { name: 'Result views' })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Execution History' })).toHaveAttribute('href', '/projects/p1/runs');
});

test('a historical Results link pins every tab and stops if that archive is missing', async ({ page }) => {
  await installProjectApi(page, { value: { flow_id: 'flow-1', nodes: [], edges: [] } });
  await page.route('**/api/projects/p1/attempts', (route) => json(route, [latest, old]));
  await page.route('**/api/projects/p1/attempts/older', (route) => json(route, old));
  const reads: string[] = [];
  await page.route('**/api/projects/p1/results/**', (route) => {
    const url = new URL(route.request().url());
    const kind = url.pathname.split('/').pop()!;
    const id = url.searchParams.get('run_id');
    reads.push(`${kind}:${id}`);
    if (kind === 'group') return json(route, { detail: 'The original result could not be verified.' }, 409);
    return json(route, { kind, files: [{ path: 'same.json', data: [{ result: `${kind}-${id}` }] }],
      figures: [], file_count: 1 });
  });
  await page.goto('/projects/p1/runs');
  await page.getByRole('link', { name: 'Open results for older' }).click();
  await expect(page.getByText('channel-older', { exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByText('channel-older', { exact: true })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Export this run' })).toHaveCount(0);
  for (const [tab, kind] of [['QC Results', 'qc'], ['ROI', 'roi']]) {
    await page.getByRole('tab', { name: tab, exact: true }).click();
    await expect(page.getByText(`${kind}-older`, { exact: true })).toBeVisible();
  }
  await page.getByRole('tab', { name: 'Group' }).click();
  await expect(page.getByRole('alert')).toContainText('could not be verified');
  await page.getByRole('link', { name: 'Back to run' }).click();
  await expect(page.locator('.run-table-panel')).toContainText('Attempt older');
  expect(reads).toEqual(['channel:older', 'channel:older', 'qc:older', 'roi:older', 'group:older']);
});

test('dry run, saved attempts, and a new execution stay distinct', async ({ page }) => {
  await installProjectApi(page, { value: { flow_id: 'flow-1', nodes: [], edges: [] } });
  const result = { ...completedExecutionResult, attempt_id: 'fresh' };
  await page.route('**/api/projects/p1/attempts', (route) => json(route, [latest, old]));
  await page.route('**/api/projects/p1/attempts/newest', (route) => json(route, latest));
  await page.route('**/api/projects/p1/results/channel**', (route) => json(route, {
    kind: 'channel', files: [], figures: [], file_count: 0,
  }));
  await page.route('**/api/projects/p1/dry-run', (route) => json(route, {
    planned_runs: [{ run_id: 'planned-only', status: 'planned' }],
  }));
  await page.route('**/api/projects/p1/execute', (route) => json(route, {
    ...latest, attempt_id: 'fresh', result, created_at: '2026-12-12T05:00:00Z',
  }));
  await page.goto('/projects/p1/runs');
  const entries = page.getByRole('region', { name: 'Execution History' }).locator('.history-attempt');
  const table = page.locator('.run-table-panel');
  await page.getByRole('button', { name: 'Preview run plan' }).click();
  await expect(table).toContainText('planned-only');
  await expect(table).not.toContainText('newest');
  await expect(entries).toHaveCount(2);
  await entries.first().click();
  await expect(table).toContainText('Attempt newest');
  await expect(table).not.toContainText('planned-only');
  await page.getByRole('link', { name: 'View results' }).click();
  await expect(page.getByText('Execution attempt · newest')).toBeVisible();
  await page.getByRole('tab', { name: 'Artifacts' }).click();
  await expect(page.locator('.atom-output-table .execution-step')).toHaveText(['Step 1']);
  await page.goBack();
  await page.getByRole('link', { name: 'Back to dry run' }).click();
  await expect(table).toContainText('planned-only');
  await entries.last().click();
  await page.locator('.run-monitor').getByRole('button', { name: 'Run analysis' }).click();
  await expect(table).toContainText('Attempt fresh');
  await expect(entries).toHaveCount(3);
  await expect(entries.first()).toContainText('fresh');
  await expect(entries.nth(1)).toContainText('newest');
  await expect(entries.last()).toContainText('older');
});

test('restored live execution finishes while viewing older history and cannot be cancelled from it', async ({ page }) => {
  await installProjectApi(page, { value: { flow_id: 'flow-1', nodes: [], edges: [] } });
  const running = { ...latest, status: 'running', result: null };
  await page.route('**/api/projects/p1/attempts', (route) => json(route, [running, old]));
  let release!: () => void;
  const finished = new Promise<void>((resolve) => { release = resolve; });
  await page.route('**/api/projects/p1/attempts/newest', async (route) => {
    await finished;
    await json(route, latest);
  });
  await page.goto('/projects/p1/runs');
  const entries = page.getByRole('region', { name: 'Execution History' }).locator('.history-attempt');
  const cancel = page.getByRole('button', { name: 'Cancel', exact: true });
  const toolbarRun = page.locator('.flow-toolbar').getByRole('button', { name: 'Run analysis', exact: true });
  try {
    await expect(cancel).toBeVisible();
    await entries.last().click();
    await expect(cancel).toHaveCount(0);
    await expect(page.locator('.run-monitor').getByRole('button', { name: 'Run analysis' })).toBeDisabled();
    await expect(toolbarRun).toBeDisabled();
  } finally {
    release();
  }
  await expect(entries.first()).toContainText('1/1 completed');
  await expect(toolbarRun).toBeEnabled();
  await expect(entries).toHaveCount(2);
  await expect(page.locator('.run-table-panel')).toContainText('Attempt older');
  await page.getByRole('link', { name: 'Back to latest' }).click();
  await expect(page.locator('.run-table-panel')).toContainText('Attempt newest');
  await expect(page.getByRole('link', { name: 'View results' })).toBeVisible();
});
