import { readFile } from 'node:fs/promises';
import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { apiPath, installProjectApi, json, project } from './support/apiMocks.ts';

test('unsupported viewport shows only the width notice and preserves the open form', async ({ page }) => {
  await page.route(/^https?:\/\/[^/]+\/api\//, (route) => json(route, []));
  await page.setViewportSize({ width: 899, height: 800 });
  await page.goto('/projects');
  const notice = page.getByRole('main', { name: 'Use a wider browser window' });
  await expect(notice).toBeVisible();
  await expect(notice).toContainText('at least 900 pixels wide');
  await expect(page.getByRole('navigation', { name: 'Main navigation' })).toBeHidden();
  await expect(page.getByRole('button', { name: '+ New project' })).toBeHidden();

  await page.setViewportSize({ width: 900, height: 800 });
  await expect(notice).toBeHidden();
  await expect(page.getByRole('heading', { name: 'Projects', exact: true })).toBeVisible();
  await page.getByRole('button', { name: '+ New project' }).click();
  const name = page.getByRole('textbox', { name: 'Project name' });
  await name.fill('Draft still in progress');
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(notice).toBeVisible();
  await expect(name).toBeHidden();
  await page.setViewportSize({ width: 900, height: 800 });
  await expect(name).toHaveValue('Draft still in progress');

  const accessibility = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze();
  expect(accessibility.violations).toEqual([]);
});

test('AI settings import JSON by picker and drop, then test a selected provider model', async ({ page }) => {
  const model = 'provider/' + 'long-model-identifier'.repeat(9);
  const endpoint = 'https://second.example/v1/chat/completions';
  const settingsDocument = {
    providers: [
      { id: 'first', endpoint: 'https://first.example/v1', api_key: 'first-test-secret', models: ['first-model'] },
      { id: 'second', endpoint, api_key: 'second-test-secret', models: ['standard', model] },
    ],
  };
  const modelDefaults = { temperature: 0.1, max_tokens: 12000, timeout_seconds: 120 };
  const catalog = { providers: [
    {
      id: 'first', name: 'First provider', endpoint: 'https://first.example/v1/chat/completions',
      models: [{ ...modelDefaults, id: 'first-model', name: 'First model' }],
    },
    {
      id: 'second', name: 'Second provider', endpoint,
      models: [
        { ...modelDefaults, id: 'standard', name: 'Standard model' },
        { ...modelDefaults, id: model, name: 'Long model' },
      ],
    },
  ] };
  await page.setViewportSize({ width: 960, height: 844 });
  await installProjectApi(page, {
    value: { schema_version: '0.4.0', flow_id: 'draft', flow_atoms: [], edges: [] },
  });
  await page.route('**/ai/draft', (route) => json(route, { detail: 'No pending draft' }, 404));
  let imports = 0;
  let previews = 0;
  await page.route('**/api/ai/provider/preview', (route) => {
    expect(route.request().postDataJSON()).toEqual(settingsDocument);
    previews += 1;
    return json(route, catalog);
  });
  await page.route('**/api/ai/provider', (route) => {
    if (route.request().method() === 'GET') return json(route, imports ? catalog : { providers: [] });
    expect(route.request().postDataJSON()).toEqual(settingsDocument);
    imports += 1;
    return json(route, catalog);
  });
  let probeCount = 0;
  await page.route('**/api/ai/test-endpoint', (route) => {
    expect(route.request().postDataJSON()).toEqual({ provider_id: 'second', model });
    probeCount += 1;
    if (probeCount === 1) {
      return json(route, { code: 'AI_ENDPOINT_TEST_FAILED', message: 'Check the server API key.' }, 502);
    }
    return json(route, { endpoint, model, latency_ms: 123 });
  });
  await page.goto('/projects/p1/data');
  await page.getByRole('button', { name: 'AI Settings', exact: true }).click();
  const settings = page.getByRole('dialog', { name: 'AI Settings', exact: true });
  const picker = page.waitForEvent('filechooser');
  await settings.getByRole('button', { name: 'Choose JSON', exact: true }).click();
  await (await picker).setFiles({
    name: 'providers.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(settingsDocument)),
  });
  await expect(settings.getByText('Ready to save providers.json', { exact: true })).toBeVisible();

  const dropped = await page.evaluateHandle((content) => {
    const transfer = new DataTransfer();
    transfer.items.add(new File([content], 'dropped-providers.json', { type: 'application/json' }));
    return transfer;
  }, JSON.stringify(settingsDocument));
  await settings.locator('.ai-provider-dropzone').dispatchEvent('drop', { dataTransfer: dropped });
  await expect(settings.getByText('Ready to save dropped-providers.json', { exact: true })).toBeVisible();
  expect(previews).toBe(2);
  expect(imports).toBe(0);

  const [download] = await Promise.all([
    page.waitForEvent('download'),
    settings.getByRole('button', { name: 'Download template', exact: true }).click(),
  ]);
  expect(download.suggestedFilename()).toBe('fnirs-flow-providers.template.json');
  const templateText = await readFile((await download.path())!, 'utf8');
  const template = JSON.parse(templateText);
  expect(template.providers).toHaveLength(2);
  expect(template.providers[0].models).toHaveLength(2);
  expect(templateText).toContain('YOUR_FIRST_API_KEY');
  expect(templateText).not.toContain('test-secret');

  const modelSelect = settings.getByRole('combobox', { name: 'Model', exact: true });
  await modelSelect.click();
  const menu = settings.getByRole('listbox', { name: 'Model', exact: true });
  await expect(menu).toBeVisible();
  const secondGroup = menu.getByRole('group', { name: 'Second provider (second)', exact: true });
  await expect(menu.getByRole('group', { name: 'First provider (first)', exact: true })).toBeVisible();
  await expect(secondGroup.getByText('second', { exact: true })).toBeVisible();
  await expect(secondGroup.getByRole('option', { name: 'Long model', exact: true })).toBeVisible();
  await expect(secondGroup.locator('.select-menu-group-label')).toHaveCSS('position', 'sticky');
  const modelTypography = await modelSelect.locator('span').evaluate((element) => {
    const { fontFamily, fontSize, fontWeight, lineHeight } = getComputedStyle(element);
    return { fontFamily, fontSize, fontWeight, lineHeight };
  });
  const optionTypography = await menu.getByRole('option').locator('span').evaluateAll((elements) =>
    elements.map((element) => {
      const { fontFamily, fontSize, fontWeight, lineHeight } = getComputedStyle(element);
      return { fontFamily, fontSize, fontWeight, lineHeight };
    }),
  );
  expect(optionTypography).toEqual(Array.from({ length: 4 }, () => modelTypography));
  const fieldBounds = (await modelSelect.boundingBox())!;
  const menuBounds = (await menu.boundingBox())!;
  const arrowBounds = (await modelSelect.locator('svg').boundingBox())!;
  expect(menuBounds.x).toBeCloseTo(fieldBounds.x, 0);
  expect(menuBounds.width).toBeCloseTo(fieldBounds.width, 0);
  expect(menuBounds.y).toBeCloseTo(fieldBounds.y + fieldBounds.height + 6, 0);
  expect(arrowBounds.y + arrowBounds.height / 2).toBeCloseTo(fieldBounds.y + fieldBounds.height / 2, 0);
  expect(fieldBounds.x + fieldBounds.width - arrowBounds.x - arrowBounds.width).toBeCloseTo(12, 0);
  await modelSelect.press('Escape');
  await expect(menu).toHaveCount(0);
  await expect(settings).toBeVisible();
  await modelSelect.press('End');
  await modelSelect.press('Enter');
  await expect(modelSelect).toHaveText('Long model');
  await expect(settings.getByText(endpoint, { exact: true })).toBeVisible();
  await expect(settings.getByRole('button', { name: 'Test endpoint', exact: true })).toBeDisabled();
  await settings.getByRole('button', { name: 'Save settings', exact: true }).click();
  await expect(settings).toHaveCount(0);
  await page.getByRole('button', { name: 'AI Settings', exact: true }).click();
  await expect(modelSelect).toHaveText('Long model');
  const settingsAccessibility = await new AxeBuilder({ page }).include('.ai-settings-dialog')
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']).analyze();
  expect(settingsAccessibility.violations).toEqual([]);
  await settings.getByRole('button', { name: 'Test endpoint', exact: true }).click();
  await expect(settings.getByRole('alert')).toContainText('Check the server API key.');
  await settings.getByRole('button', { name: 'Test endpoint', exact: true }).click();
  const receipt = settings.getByRole('status').filter({ hasText: 'Endpoint connected' });
  await expect(receipt).toContainText('123 ms');
  expect(await receipt.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true);
  await settings.getByRole('button', { name: 'Save settings', exact: true }).click();
  await expect(settings).toHaveCount(0);
  const saved = await page.evaluate(() => localStorage.getItem('fnirs-flow-ai-selection'));
  expect(saved).toContain('second');
  expect(saved).not.toContain('test-secret');

  const openDraft = page.getByRole('button', { name: 'AI Assist', exact: true });
  await openDraft.click();
  await expect(page).toHaveURL(/\/projects\/p1\/flow\?ai=1$/);
  const panel = page.getByRole('complementary', { name: 'AI Draft Review', exact: true });
  await expect(panel.getByText(model, { exact: true })).toBeVisible();
  await panel.getByRole('button', { name: 'Close AI Draft Review' }).click();
  await expect(openDraft).toHaveAttribute('aria-expanded', 'false');

  await page.reload();
  await page.getByRole('button', { name: 'AI Settings', exact: true }).click();
  await expect(settings.getByRole('combobox', { name: 'Model', exact: true })).toHaveText('Long model');

  const canceledPicker = page.waitForEvent('filechooser');
  await settings.getByRole('button', { name: 'Choose JSON', exact: true }).click();
  await (await canceledPicker).element().dispatchEvent('cancel', { bubbles: true, cancelable: false });
  await expect(settings).toBeVisible();
  await expect(settings.getByRole('combobox', { name: 'Model', exact: true })).toHaveText('Long model');
  expect(imports).toBe(1);
  await settings.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(settings).toHaveCount(0);
  const settingsTrigger = page.getByRole('button', { name: 'AI Settings', exact: true });
  await expect(settingsTrigger).toBeFocused();
  await settingsTrigger.press('Enter');
  await expect(settings).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(settings).toHaveCount(0);
  await expect(settingsTrigger).toBeFocused();
});

test('navigation labels can collapse and a short window keeps the drawer keyboard accessible', async ({ page, browserName }) => {
  await installProjectApi(page, { value: {} });
  await page.route('**/api/backends', (route) => json(route, []));
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/projects/p1/flow');
  const navigation = page.getByRole('navigation', { name: 'Main navigation' });
  await expect(navigation.getByText('Projects', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Collapse navigation', exact: true }).click();
  await expect(navigation.getByText('Projects', { exact: true })).toBeHidden();

  await page.setViewportSize({ width: 1024, height: 440 });
  const toggle = page.getByRole('button', { name: 'Expand navigation', exact: true });
  await toggle.click();
  await expect(page.getByRole('button', { name: 'Collapse navigation', exact: true })).toBeFocused();
  const system = navigation.getByRole('button', { name: 'Navigate to System', exact: true });
  const tabKey = browserName === 'webkit' && process.platform === 'darwin' ? 'Alt+Tab' : 'Tab';
  for (const button of await navigation.getByRole('button').all()) {
    await page.keyboard.press(tabKey);
    await expect(button).toBeFocused();
  }
  await expect(system).toBeFocused();
  await expect(system).toBeInViewport({ ratio: 1 });
  await page.keyboard.press('Escape');
  await expect(toggle).toBeFocused();
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await toggle.click();
  await system.click();
  await expect(page).toHaveURL(/\/system$/);
  await expect(page.locator('.system-diagnostics')).toBeVisible();
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
});

test('project details stay beside the list and wrap long paths at the supported minimum', async ({ page }) => {
  const longPath = '/data/' + 'long-dataset-folder-name-'.repeat(9);
  const second = { ...project, id: 'p2', name: 'Finger-tapping example', data_root: longPath };
  await page.route(/^https?:\/\/[^/]+\/api\//, (route) => {
    if (apiPath(route) === '/api/projects') return json(route, [project, second]);
    if (apiPath(route).endsWith('/version-history')) return json(route, []);
    return json(route, {});
  });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/projects');

  const list = page.locator('.project-list');
  const selected = list.getByRole('button', { name: /Finger-tapping example/ });
  await selected.click();
  await expect(selected).toHaveAttribute('aria-pressed', 'true');
  const details = page.getByRole('region', { name: second.name, exact: true });
  await expect(details.getByText(longPath, { exact: true })).toBeVisible();
  await expect(details.getByRole('button', { name: 'Open project' })).toBeVisible();

  const history = details.getByRole('list', { name: 'Project history categories' });
  const recovery = history.getByRole('button', { name: 'Restore a project revision', exact: true });
  const design = history.getByRole('button', { name: 'Design History', exact: true });
  await expect(recovery).toBeVisible();
  await expect(design).toBeVisible();
  expect((await details.boundingBox())!.x).toBeGreaterThan((await list.boundingBox())!.x);
  expect((await recovery.boundingBox())!.y).toBeGreaterThan((await design.boundingBox())!.y);

  await page.setViewportSize({ width: 900, height: 844 });
  expect((await details.boundingBox())!.x).toBeGreaterThan((await list.boundingBox())!.x);
  expect(await details.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true);
  await page.getByRole('button', { name: '+ New project' }).click();
  await expect(page.getByRole('textbox', { name: 'Data folder path' })).toBeEnabled();
  const accessibility = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  await page.getByRole('button', { name: 'Cancel', exact: true }).click();

  await list.getByRole('button', { name: /Browser Project/ }).click();
  await expect(page.getByRole('region', { name: project.name, exact: true })).toBeVisible();
  await expect(page.getByText(longPath, { exact: true })).toHaveCount(0);
});

test('guided status can recover without losing expert access or stealing keyboard focus', async ({ page }) => {
  await installProjectApi(page, { value: {} });
  await page.route('**/api/guided-task', (route) => json(route, { enabled: true }));
  let unavailable = true;
  await page.route('**/api/projects/p1/guided-task?*', async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 350));
    if (unavailable) return json(route, { detail: 'Guided task is temporarily unavailable' }, 503);
    return json(route, { active: true, records: [], diagnostics: [], revision: 3 });
  });

  await page.goto('/projects');
  const expert = page.getByRole('button', { name: 'Open project', exact: true });
  await expect(expert).toBeEnabled();
  await expect(page.getByRole('alert')).toContainText('You can still open the expert Flow.');
  await expert.click();
  await expect(page).toHaveURL(/\/flow$/);
  await expect(page.locator('.flow-canvas-stage')).toBeVisible();
  await page.getByRole('button', { name: 'Navigate to Projects' }).click();
  const retry = page.getByRole('button', { name: 'Retry guided analysis' });
  await expect(retry).toBeVisible();
  unavailable = false;
  await retry.click();
  await page.getByRole('button', { name: 'Continue guided analysis' }).click();
  await expect(page).toHaveURL(/\/task$/);
  await expect(page.getByRole('heading', { name: '4. Full analysis' })).toBeVisible();

  unavailable = true;
  await page.reload();
  await expect(page.getByRole('alert')).toContainText('Could not load the guided task');
  await expect(page.getByRole('link', { name: 'Open expert Flow' })).toBeEnabled();
  unavailable = false;
  const retryTask = page.getByRole('button', { name: 'Retry loading task' });
  await retryTask.click();
  await expect(retryTask).toBeDisabled();
  const expertLink = page.getByRole('link', { name: 'Open expert Flow' });
  await expertLink.focus();
  await expect(page.getByRole('heading', { name: '4. Full analysis' })).toBeVisible();
  const find = await page.getByRole('button', { name: 'Find recordings', exact: true }).boundingBox();
  const data = await page.getByRole('link', { name: 'Open Data workspace' }).boundingBox();
  expect(data!.x - (find!.x + find!.width)).toBeGreaterThanOrEqual(7);
  await expect(expertLink).toBeFocused();
  await expect(page.getByRole('button', { name: 'Run full analysis' })).toBeDisabled();

  const step = page.getByRole('button', { name: '2. Prepare plan', exact: true });
  await step.press('Enter');
  await expect(page.getByRole('heading', { name: '2. Prepare plan', exact: true })).toBeFocused();

  await expect(page.getByRole('button', { name: 'Validate Flow' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'AI Settings', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'AI Assist', exact: true }).click();
  await expect(page).toHaveURL(/\/projects\/p1\/flow\?ai=1$/);
  await expect(page.getByRole('complementary', { name: 'AI Draft Review' })).toBeVisible();
  await page.goBack();
  await expect(page).toHaveURL(/\/projects\/p1\/task$/);
  await expect(page.getByRole('heading', { name: '4. Full analysis' })).toBeVisible();
});
