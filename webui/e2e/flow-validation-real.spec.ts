import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { expect, test } from '@playwright/test';

const origin = `http://127.0.0.1:${process.env.FNIRS_PLAYWRIGHT_BACKEND_PORT ?? '8000'}`;
test.use({ baseURL: origin, viewport: { width: 1440, height: 900 } });
test.skip(!process.env.FNIRS_GUIDED_TEST_DATA && process.env.FNIRS_REAL_E2E !== '1', 'Run with the real local API.');

test('prefills the dataset ID, shares Checks across navigation and reload, and locates the affected node', async ({ page }, info) => {
  const dataset = join(process.env.FNIRS_PLAYWRIGHT_STATE_DIR!, `checks-${info.project.name}`);
  const recording = join(dataset, 'sub-01/nirs/sub-01_task-rest_nirs.snirf');
  await mkdir(dirname(recording), { recursive: true });
  await writeFile(recording, 'SNIRF filename fixture for discovery');
  const created = await page.request.post('/api/projects', { data: { name: 'Validation and focus', data_root: dataset } });
  expect(created.ok(), await created.text()).toBe(true);
  const { id } = await created.json();
  const api = `/api/projects/${id}`;
  const discovered = await page.request.post(`${api}/discover-data?dataset_id=project-local-data`);
  expect(discovered.ok(), await discovered.text()).toBe(true);
  const current = await page.request.get(`${api}/flow`);
  const saved = await page.request.put(`${api}/flow`, {
    headers: { 'If-Match': current.headers().etag },
    data: {
      flow: {
        flow_id: 'validation-focus-test',
        flow_atoms: [
          { id: 'dataset-first', atom_type: 'data_import', operation: 'dataset_discovery', category: 'data',
            position: { x: 0, y: 0 }, config: { dataset_id: '' }, readiness_status: 'not_configured' },
          { id: 'filter-far', atom_type: 'filtering', operation: 'filtering', category: 'preprocessing',
            position: { x: 1600, y: 600 }, config: { l_freq: 0.01 }, readiness_status: 'not_configured' },
        ],
        edges: [],
      },
    },
  });
  expect(saved.ok(), await saved.text()).toBe(true);

  let submissions = 0;
  page.on('request', (request) => {
    if (request.method() === 'POST' && new URL(request.url()).pathname === `${api}/validate`) submissions += 1;
  });
  await page.goto(`/projects/${id}/flow?node=dataset-first`);
  const panel = page.locator('.inspection-panel');
  await panel.getByRole('button', { name: /^Parameters/ }).click();
  const datasetId = panel.getByRole('textbox', { name: 'dataset_id', exact: true });
  await expect(datasetId).toHaveValue('project-local-data');
  await datasetId.fill('manual-dataset-id');
  const toolbar = page.locator('.flow-toolbar');
  await toolbar.getByRole('button', { name: 'Validate flow' }).click();
  await expect(toolbar.getByRole('status')).toContainText(/Validation (needs attention|blocked)/);
  await expect(toolbar.getByRole('status')).toContainText(/\d+ issues?/);
  await toolbar.getByRole('link', { name: 'View checks' }).click();
  const queue = page.getByRole('heading', { name: /^Fix Queue \(/ });
  await expect(queue).toBeVisible();
  await expect(page.getByRole('button', { name: 'Run validation again' })).toBeVisible();

  const filterIssue = page.locator('.validation-fix-card').filter({ hasText: "Atom 'filter-far' has readiness" });
  await filterIssue.getByRole('button', { name: 'Open node' }).press('Enter');
  await expect(page).toHaveURL(/\/flow\?node=filter-far$/);
  await expect(panel.locator('.inspection-facts')).toContainText('filter-far');
  const target = page.locator('.react-flow__node[data-id="filter-far"]');
  await expect(target).toHaveClass(/flow-node-focused/);
  await expect(panel.getByRole('heading', { name: 'filtering' })).toBeFocused();
  // The inspector gets focus before React Flow centers the node on its next animation frame.
  await expect.poll(async () => {
    const canvas = (await page.locator('.flow-canvas-stage').boundingBox())!;
    const node = (await target.boundingBox())!;
    return Math.max(
      Math.abs(node.x + node.width / 2 - canvas.x - canvas.width / 2),
      Math.abs(node.y + node.height / 2 - canvas.y - canvas.height / 2),
    );
  }).toBeLessThan(30);
  await expect(page.locator('.react-flow__node.flow-node-focused')).toHaveCount(1);

  await toolbar.getByRole('link', { name: 'View checks' }).click();
  await expect(queue).toBeVisible();
  const revision = (await (await page.request.get(api)).json()).revision;
  await page.reload();
  await expect(queue).toBeVisible();
  expect(submissions).toBe(1);
  expect((await (await page.request.get(api)).json()).revision).toBe(revision);
  const reopened = await (await page.request.get(`${api}/flow`)).json();
  expect(reopened.flow_atoms.find((atom: { id: string }) => atom.id === 'dataset-first').config.dataset_id)
    .toBe('manual-dataset-id');
});

test('keeps Checks updating across consecutive fixes and saves only when requested', async ({ page }) => {
  const created = await page.request.post('/api/projects', { data: { name: 'Continuous Checks' } });
  expect(created.ok(), await created.text()).toBe(true);
  const { id } = await created.json();
  const api = `/api/projects/${id}`;
  const fixture = new URL('../../configs/demo_task_glm_real.json', import.meta.url);
  const flow = JSON.parse(await readFile(fixture, 'utf8'));
  flow.metadata = { ...flow.metadata, checklist: { scenario_id: 'task_glm' } };
  for (const node of flow.nodes) {
    if (['filtering', 'qc_metrics'].includes(node.id)) node.status = 'not_configured';
  }
  const current = await page.request.get(`${api}/flow`);
  const saved = await page.request.put(`${api}/flow`, {
    headers: { 'If-Match': current.headers().etag },
    data: { flow },
  });
  expect(saved.ok(), await saved.text()).toBe(true);

  await page.goto(`/projects/${id}/checks`);
  await page.getByRole('button', { name: 'Run validation', exact: true }).click();
  const queue = page.locator('.risks-section');
  const filterIssue = queue.locator('article').filter({ hasText: "Atom 'filtering' has readiness" });
  const qcIssue = queue.locator('article').filter({ hasText: "Atom 'qc_metrics' has readiness" });
  const checks = page.locator('.flow-toolbar').getByRole('link', { name: 'View checks' });
  const confirm = page.locator('.inspection-panel').getByRole('button', { name: 'Confirm settings' });
  await expect(filterIssue).toBeVisible();
  await expect(qcIssue).toBeVisible();
  const validationRevision = (await (await page.request.get(api)).json()).revision;

  let releasePreview!: () => void;
  const waitForPreviousReport = new Promise<void>((resolve) => { releasePreview = resolve; });
  await page.route(`**${api}/validate-preview`, async (route) => {
    await waitForPreviousReport;
    await route.continue();
  }, { times: 1 });
  await filterIssue.getByRole('button', { name: 'Open node' }).click();
  await confirm.click();
  await checks.click();
  try {
    await expect(page.getByText('Updating checks… Showing the previous result.', { exact: true })).toBeVisible();
    await expect(filterIssue).toBeVisible();
    await expect(qcIssue).toBeVisible();
  } finally {
    releasePreview();
  }
  await expect(filterIssue).toHaveCount(0);
  await expect(qcIssue).toBeVisible();
  await qcIssue.getByRole('button', { name: 'Open node' }).click();
  await confirm.click();
  await checks.click();
  await expect(page.getByRole('heading', { name: 'Flow passed validation' })).toBeVisible();
  await expect(queue).toHaveCount(0);
  await expect(page.getByText('Checks reflect your current draft. Save the Flow to keep this report.')).toBeVisible();
  expect((await (await page.request.get(api)).json()).revision).toBe(validationRevision);

  await page.locator('.flow-toolbar').getByRole('button', { name: 'Save', exact: true }).click();
  await expect(page.getByText('Flow saved', { exact: true })).toBeVisible();
  expect((await (await page.request.get(api)).json()).revision).toBe(validationRevision + 1);
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Flow passed validation' })).toBeVisible();
  await expect(queue).toHaveCount(0);
});

test('Study Design selects recorded conditions and saves multiple named contrasts', async ({ page }, info) => {
  const dataset = join(process.env.FNIRS_PLAYWRIGHT_STATE_DIR!, `study-design-${info.project.name}`);
  const recording = join(dataset, 'sub-01/nirs/sub-01_task-tapping_nirs.snirf');
  await mkdir(dirname(recording), { recursive: true });
  await writeFile(recording, 'SNIRF filename fixture for discovery');
  await writeFile(join(dirname(recording), 'sub-01_task-tapping_events.tsv'),
    'onset\tduration\ttrial_type\n0\t5\tTapping/Right\n10\t5\tControl\n20\t5\tTapping/Left\n30\t5\t15.0\n');
  const created = await page.request.post('/api/projects', { data: { name: 'Study Design editor', data_root: dataset } });
  expect(created.ok(), await created.text()).toBe(true);
  const { id } = await created.json();
  const api = `/api/projects/${id}`;
  const discovery = await page.request.post(`${api}/discover-data?dataset_id=project-local-data`);
  expect(discovery.ok(), await discovery.text()).toBe(true);

  const fixture = new URL('../../configs/demo_task_glm_real.json', import.meta.url);
  const flow = JSON.parse(await readFile(fixture, 'utf8'));
  const stored = {
    conditions: ['Tapping/Right', { name: 'Control', onset_field: 'onset' }],
    contrasts: [{ name: 'right_vs_control', conditions: ['Tapping/Right', 'Control'], weights: [1, -1] }],
    excluded_event_conditions: [],
  };
  flow.study_design = { type: 'task', ...stored };
  flow.nodes.push({
    id: 'study-editor', atom_type: 'design', operation: 'study_design', category: 'design',
    position: { x: 120, y: 120 }, config: { design_type: 'block', conditions: [], contrasts: [] },
    readiness_status: 'configured',
    ports: [{ name: 'design_spec', direction: 'out', schema: 'DesignSpec', required: true }],
  });
  flow.nodes.find((node: { id: string }) => node.id === 'estimate_contrast').config.contrasts = stored.contrasts;
  const current = await page.request.get(`${api}/flow`);
  const saved = await page.request.put(`${api}/flow`, {
    headers: { 'If-Match': current.headers().etag }, data: { flow },
  });
  expect(saved.ok(), await saved.text()).toBe(true);

  const flowUrl = `/projects/${id}/flow`;
  await page.goto(flowUrl);
  await expect(page.locator('.react-flow__node[data-id="study-editor"]')).toBeVisible();
  const canvas = page.locator('.flow-canvas-stage');
  const canvasWidth = (await canvas.boundingBox())!.width;
  const panelWidth = (await page.locator('.flow-side-stack').boundingBox())!.width;
  await page.goto(`${flowUrl}?node=study-editor`);
  const sidebar = page.locator('.inspection-panel');
  const parameters = sidebar.getByRole('button', { name: 'Parameters', exact: true });
  const expectStableLayout = async () => {
    await expect(sidebar).toHaveCSS('width', `${panelWidth}px`);
    await expect(canvas).toHaveCSS('width', `${canvasWidth}px`);
    expect(await sidebar.evaluate((panel) => panel.scrollWidth - panel.clientWidth)).toBe(0);
  };
  await expectStableLayout();
  await parameters.click();
  const conditions = sidebar.getByRole('group', { name: 'Conditions', exact: true });
  await expect(conditions.getByRole('checkbox', { name: /Tapping\/Right/ })).toBeChecked();
  await expect(conditions.getByRole('checkbox', { name: /Control/ })).toBeChecked();
  await expect(conditions.getByText('1/1 recordings', { exact: true })).toHaveCount(4);
  await expect(sidebar.getByRole('textbox', { name: 'conditions', exact: true })).toHaveCount(0);
  await expect(sidebar.getByRole('textbox', { name: 'contrasts', exact: true })).toHaveCount(0);
  const table = sidebar.getByRole('table', { name: 'Contrast weights' });
  await expect(table.getByRole('spinbutton', { name: 'Weight for Control in contrast 1' })).toHaveValue('-1');
  await expectStableLayout();

  await conditions.getByRole('checkbox', { name: /Tapping\/Left/ }).check();
  await expect(table.getByRole('spinbutton', { name: 'Weight for Tapping/Left in contrast 1' })).toHaveValue('0');
  await expect(table.getByRole('spinbutton', { name: 'Weight for Tapping/Right in contrast 1' })).toHaveValue('1');
  await expect(conditions.getByRole('checkbox', { name: /15\.0/ })).not.toBeChecked();
  const add = sidebar.getByRole('button', { name: 'Add contrast' });
  await add.click();
  await table.getByRole('textbox', { name: 'Name for contrast 2' }).fill('left_vs_control');
  await table.getByRole('spinbutton', { name: 'Weight for Tapping/Left in contrast 2' }).fill('1');
  await table.getByRole('spinbutton', { name: 'Weight for Control in contrast 2' }).fill('-1');
  await add.click();
  await table.getByRole('button', { name: 'Remove contrast 3' }).click();
  await expect(table.getByRole('row')).toHaveCount(3);
  await expectStableLayout();
  const cells = table.getByRole('spinbutton', { name: /in contrast 1$/ });
  await expect(cells).toHaveCount(3);
  const positions = await cells.evaluateAll((inputs) => inputs.map((input) => input.getBoundingClientRect().top));
  expect(new Set(positions).size).toBe(1);
  await conditions.getByRole('checkbox', { name: /15\.0/ }).check();
  await expect(cells).toHaveCount(4);
  await expectStableLayout();
  await conditions.getByRole('checkbox', { name: /15\.0/ }).uncheck();
  await parameters.click();
  await expect(table).toBeHidden();
  await expectStableLayout();

  await parameters.click();
  await add.click();
  await table.getByRole('textbox', { name: 'Name for contrast 3' }).fill('Tapping_vs_Control');
  const weight = (condition: string) => table.getByRole('spinbutton', { name: `Weight for ${condition} in contrast 3` });
  const left = weight('Tapping/Left');
  const right = weight('Tapping/Right');
  await weight('Control').fill('-1');
  await left.click();
  await left.pressSequentially('0.');
  await expect(left).toHaveValue('0.');
  await left.press('5');
  await left.press('Tab');
  await expect(left).toHaveValue('0.5');
  for (const invalid of ['0。5', '0．5', '０.５', '－0.5']) {
    await left.click();
    await left.selectText();
    await left.pressSequentially(invalid);
    await expect(left).toHaveAttribute('aria-invalid', 'true');
    await left.press('Tab');
    await expect(left).toHaveValue('0.5');
  }
  await right.fill('1');
  await right.press('Enter');
  await expect(right).toHaveValue('1');
  await left.focus();
  await right.click();
  await right.pressSequentially('0.5');
  await expect(right).toHaveValue('0.5');
  await page.getByRole('button', { name: 'Save', exact: true }).click();
  await expect(page.getByText('Flow saved', { exact: true })).toBeVisible();
  const result = await (await page.request.get(`${api}/flow`)).json();
  const model = result.flow_atoms.find((atom: { id: string }) => atom.id === 'study-editor').config;
  expect(model.conditions).toEqual([...stored.conditions, { name: 'Tapping/Left' }]);
  expect(model.excluded_event_conditions).toEqual(['15.0']);
  const ordered = ['Tapping/Right', 'Control', 'Tapping/Left'];
  expect(model.contrasts).toEqual([
    { name: 'right_vs_control', conditions: ordered, weights: [1, -1, 0] },
    { name: 'left_vs_control', conditions: ordered, weights: [0, -1, 1] },
    { name: 'Tapping_vs_Control', conditions: ordered, weights: [0.5, -1, 0.5] },
  ]);
  expect(result.study_design.contrasts).toEqual(model.contrasts);
  expect(result.flow_atoms.find((atom: { id: string }) => atom.id === 'estimate_contrast').config.contrasts)
    .toEqual(model.contrasts);

  await page.reload();
  await sidebar.getByRole('button', { name: 'Parameters', exact: true }).click();
  await expect(conditions.getByRole('checkbox', { name: /Tapping\/Left/ })).toBeChecked();
  await expect(table.getByRole('textbox', { name: 'Name for contrast 2' })).toHaveValue('left_vs_control');
  await expect(table.getByRole('spinbutton', { name: 'Weight for Control in contrast 2' })).toHaveValue('-1');
  await expect(left).toHaveValue('0.5');
  await expect(right).toHaveValue('0.5');
  const compiled = await page.request.post(`${api}/compile`);
  expect(compiled.ok(), await compiled.text()).toBe(true);
});
