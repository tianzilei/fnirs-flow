import { expect, test, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { installProjectApi, json } from './support/apiMocks.ts';

const templates = ['Discovery', 'Calculate'].map((name) => ({
  id: name.toLowerCase(), operation: name.toLowerCase(), atom_type: name.toLowerCase(),
  display_name: name, category: 'data', description: name,
  default_config: {}, parameter_specs: {}, input_ports: [], output_ports: [], ports: [], evidence_refs: [],
}));

async function install(page: Page) {
  const flow_atoms = ['dataset_discovery', 'read_run', 'filtering', 'guided_short_channel'].map((id, i) => ({
    id, operation: id, atom_type: id, category: 'data', position: { x: [0, 100, 200, 0][i], y: 0 },
    config: i === 2 ? { l_freq: 0.01, preload: true, method: 'fir | iir' } : {},
    output_ports: [{ name: 'haemoglobin_clean', schema: 'HaemoglobinData' }],
  }));
  await installProjectApi(page, { value: { flow_id: 'flow-1', flow_atoms, edges: [] } });
  await page.route('**/api/atom-templates', (route) => json(route, templates));
  await page.route('**/api/flow-checklists', (route) => json(route, []));
  await page.route('**/api/empty-marker-specs', (route) => json(route, []));
  await page.route('**/api/projects/p1/ai/draft', (route) => json(route, {}, 404));
  await page.route('**/api/projects/p1/ai/task-events', (route) => json(route, {
    recordings: 5, unreadable_recordings: 0,
    labels: ['15.0', 'Control', 'Tapping/Left', 'Tapping/Right'].map((name) => ({ name, recordings: 5 })),
  }));
}

test('the project mark and tab icon load on a nested route and the mark returns to Projects', async ({ page }) => {
  await install(page);
  await page.goto('/projects/p1/flow');
  const home = page.locator('.rail-heading').getByRole('button', { name: 'Projects', exact: true });
  const mark = home.locator('img');
  await expect(mark).toHaveAttribute('alt', '');
  await mark.evaluate((image: HTMLImageElement) => image.decode());
  await expect(home).toHaveCSS('width', '36px');
  await expect(home).toHaveCSS('height', '36px');

  const icon = page.locator('link[rel="icon"]');
  const response = await page.request.get(await icon.evaluate((link: HTMLLinkElement) => link.href));
  expect(response.ok()).toBeTruthy();
  expect(response.headers()['content-type']).toContain('image/svg+xml');
  await home.focus();
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(/\/projects$/);
});

test('overlapping saved nodes have separate click targets and labeled parameter inputs', async ({ page }) => {
  await install(page);
  await page.setViewportSize({ width: 900, height: 680 });
  await page.goto('/projects/p1/flow');
  for (const id of ['dataset_discovery', 'read_run', 'guided_short_channel', 'filtering']) {
    const node = page.locator(`.react-flow__node[data-id="${id}"]`);
    // Opening or closing the inspector refits the canvas. Wait for stable bounds.
    await node.click();
    await expect(page.locator('.inspection-facts dd').first()).toHaveText(id);
    if (id !== 'filtering') await page.getByRole('button', { name: 'Close inspector' }).click();
  }
  await page.getByRole('button', { name: /Parameters/ }).click();
  const panel = page.locator('.inspection-panel');
  await panel.locator('label').filter({ hasText: 'l_freq' }).click();
  await expect(panel.getByRole('spinbutton', { name: 'l_freq' })).toBeFocused();
  const checkbox = panel.getByRole('checkbox', { name: 'preload' });
  await expect(checkbox).toBeChecked();
  await panel.locator('label').filter({ hasText: 'preload' }).click();
  await expect(checkbox).not.toBeChecked();
  await panel.locator('label').filter({ hasText: 'method' }).click();
  await expect(page.getByRole('listbox')).toBeVisible();
});

test('inspector and AI controls stay separated on both sides of the layout breakpoints', async ({ page }) => {
  await install(page);
  await page.goto('/projects/p1/flow?node=filtering&ai=1');
  const choices = page.locator('.quick-entry-buttons');
  await expect(choices.locator('button')).toHaveCount(4);
  for (const width of [981, 1280, 1440, 1600]) {
    await page.setViewportSize({ width, height: 800 });
    const stage = page.locator('.flow-canvas-stage');
    await expect(stage).toBeVisible();
    await expect.poll(() => stage.locator('.react-flow__node').evaluateAll((nodes) =>
      nodes.every((node) => {
        const rect = node.getBoundingClientRect();
        return node.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2));
      }))).toBe(true);
    const bounds = (await stage.boundingBox())!;
    for (const selector of ['.canvas-status-pill', '.canvas-risk-controls']) {
      const box = (await page.locator(selector).boundingBox())!;
      expect(box.x).toBeGreaterThanOrEqual(bounds.x);
      expect(box.x + box.width).toBeLessThanOrEqual(bounds.x + bounds.width + 0.5);
    }
    const row = page.locator('.port-row').first();
    const name = (await row.locator('span').last().boundingBox())!;
    const schema = (await row.locator('code').boundingBox())!;
    expect(name.y + name.height).toBeLessThanOrEqual(schema.y);
    await expect(choices).toHaveCSS('row-gap', '8px');
    await expect(choices).toHaveCSS('column-gap', '8px');
  }
});

test('search retains its label and keyboard focus, and template buttons work in both lists', async ({ page, browserName }) => {
  await install(page);
  const tab = browserName === 'webkit' ? 'Alt+Tab' : 'Tab';
  for (const route of ['atoms', 'flow']) {
    await page.goto('/projects/p1/' + route);
    const search = page.getByRole('searchbox', { name: 'Search atoms' });
    await search.fill('Calculate');
    await page.keyboard.press(tab);
    await page.keyboard.press('Shift+' + tab);
    await expect(search).toBeFocused();
    await expect(page.locator('.search-field')).toHaveCSS('outline-width', '3px');
    const item = page.locator(route === 'atoms' ? '.atom-library-item' : '.atom-item .atom-add');
    await expect(item).toHaveCount(1);
    for (let i = 0; i < 12 && !(await item.evaluate((el) => el === document.activeElement)); ++i) {
      await page.keyboard.press(tab);
    }
    await expect(item).toBeFocused();
    await page.keyboard.press('Enter');
    if (route === 'atoms') {
      await expect(page.locator('.atom-detail-header h3')).toHaveText('Calculate');
    } else {
      await expect(page.locator('.react-flow__node')).toHaveCount(5);
      await expect(page.locator('.flow-node-title').filter({ hasText: 'calculate' })).toBeInViewport();
    }
  }
});

test('keyboard users can scroll System to the last diagnostic', async ({ page, browserName }) => {
  await install(page);
  await page.route('**/api/health', (route) => json(route, { status: 'ok', version: '1.0' }));
  await page.route('**/api/backends', (route) => json(route,
    Array.from({ length: 8 }, (_, i) => ({ backend_id: 'test-' + i, is_available: true }))));
  await page.setViewportSize({ width: 900, height: 680 });
  await page.goto('/system');
  const region = page.getByRole('region', { name: 'System' });
  const end = page.locator('.health-raw pre');
  await expect(end).toBeVisible();
  await expect(end).not.toBeInViewport();
  await page.getByRole('button', { name: 'AI Settings' }).focus();
  await page.keyboard.press(browserName === 'webkit' ? 'Alt+Tab' : 'Tab');
  await expect(region).toBeFocused();
  await page.keyboard.press('End');
  await expect(end).toBeInViewport({ ratio: 0.99 });
});

test('error messages and invalid badges meet small text contrast requirements', async ({ page }) => {
  await install(page);
  await page.route('**/api/projects/p1/import-package?*', (route) => json(route, { detail: 'Missing package' }, 404));
  await page.route('**/api/projects/p1/validate', (route) => json(route, {
    is_valid: false, errors: ['Missing connection'], warnings: [], risks: [],
  }));
  await page.route('**/api/projects/p1/participant-table', (route) => json(route, { detail: 'Invalid column' }, 422));
  for (const section of ['import', 'data', 'checks']) {
    await page.goto('/projects/p1/' + section);
    if (section === 'import') {
      await page.getByLabel('Package path').fill('/missing.fnirsflow.zip');
      await page.getByRole('button', { name: 'Import…', exact: true }).click();
      await page.getByRole('button', { name: 'Replace and import' }).click();
    } else if (section === 'data') {
      await page.getByRole('button', { name: /Participants/ }).click();
      await page.getByLabel('Table path', { exact: true }).fill('participants.tsv');
      await page.getByRole('button', { name: 'Import table' }).click();
    } else {
      await page.getByRole('button', { name: 'Run validation' }).click();
    }
    const target = section === 'checks' ? '.status-badge.invalid' : '.error-message';
    await expect(page.locator(target)).toBeVisible();
    const audit = await new AxeBuilder({ page }).include(target).withRules(['color-contrast']).analyze();
    expect(audit.violations).toEqual([]);
  }
});
