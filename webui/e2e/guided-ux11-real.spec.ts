import { writeFile } from 'node:fs/promises';
import AxeBuilder from '@axe-core/playwright';
import { expect, type Locator, type Page } from '@playwright/test';
import { test } from './support/localApi.ts';
import { expectVerifiedRunDownload } from './support/runDownload.ts';

const dataRoot = process.env.FNIRS_GUIDED_TEST_DATA;
const origin = `http://127.0.0.1:${process.env.FNIRS_PLAYWRIGHT_BACKEND_PORT ?? '8000'}`;
const records = ['sub-01', 'sub-02', 'sub-03', 'sub-04', 'sub-05'].map(subject => `${subject}_task-tapping`);

test.use({ baseURL: origin });

test('the real catalog builds, saves and compiles all Task GLM connectors', async ({ page, localApi }) => {
  test.skip(!dataRoot, 'Run against the isolated WebUI backend.');
  const created = await localApi.post('/api/projects', {
    data: { name: 'Task GLM connector round trip', data_root: dataRoot },
  });
  expect(created.ok(), await created.text()).toBeTruthy();
  const { id } = await created.json();
  await page.setViewportSize({ width: 1440, height: 960 });
  await page.goto(`/projects/${id}/flow`);
  await page.getByRole('button', { name: 'Preview missing steps', exact: true }).click();
  await expect(page.locator('.checklist-preview')).toContainText('first_level_glm');
  await page.locator('.checklist-preview').getByRole('button', { name: 'Add steps and links', exact: true }).click();
  await page.getByRole('button', { name: 'Save', exact: true }).click();
  await expect(page.getByText('Flow saved', { exact: true })).toBeVisible();
  await page.reload();
  await expect(page.locator('.react-flow__handle[data-handleid="glm_results"]').first()).toBeVisible();

  const saved = await (await localApi.get(`/api/projects/${id}/flow`)).json();
  const atoms: Array<{ id: string; template_id: string }> = saved.flow_atoms;
  const byTemplate = (template: string) => atoms.find((atom) => atom.template_id === template)?.id;
  expect(byTemplate('first_level_glm')).toBeTruthy();
  await expect(page.locator(`.react-flow__node[data-id="${byTemplate('contrast')}"] .flow-node-title`))
    .toHaveText('Contrast Estimation');
  expect(saved.edges).toEqual(expect.arrayContaining([
    expect.objectContaining({
      source: byTemplate('beer_lambert_law'), target: byTemplate('design_matrix'),
      source_handle: 'haemoglobin', target_handle: 'haemoglobin',
    }),
    expect.objectContaining({ source: byTemplate('design_matrix'), target: byTemplate('first_level_glm'),
      source_handle: 'design_matrix', target_handle: 'design_matrix' }),
    expect.objectContaining({ source: byTemplate('beer_lambert_law'), target: byTemplate('first_level_glm'),
      source_handle: 'haemoglobin', target_handle: 'haemoglobin' }),
    expect.objectContaining({ source: byTemplate('first_level_glm'), target: byTemplate('contrast'),
      source_handle: 'glm_results', target_handle: 'glm_results' }),
  ]));
  const configure = page.getByRole('button', { name: 'Confirm settings', exact: true });
  for (const atom of atoms) {
    await page.getByRole('button', { name: 'fit view', exact: true }).click();
    await page.locator(`.react-flow__node[data-id="${atom.id}"] .flow-node-topline`).click();
    await configure.click();
  }
  await page.getByRole('button', { name: 'Validate flow' }).click();
  await expect(page.getByText('Validation passed', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Compile flow' }).click();
  await expect(page.getByText('Compile complete', { exact: true })).toBeVisible();
});

async function tabTo(page: Page, target: Locator) {
  await expect(target).toBeVisible();
  const tabKey = page.context().browser()?.browserType().name() === 'webkit' && process.platform === 'darwin'
    ? 'Alt+Tab' : 'Tab';
  const earlier = await target.evaluate(element => {
    const active = document.activeElement;
    return active !== null && active !== document.body
      && Boolean(active.compareDocumentPosition(element) & Node.DOCUMENT_POSITION_PRECEDING);
  });
  for (let count = 0; count < 110; count += 1) {
    if (await target.evaluate(element => element === document.activeElement)) return;
    await page.keyboard.press(earlier ? `Shift+${tabKey}` : tabKey);
  }
  await expect(target).toBeFocused();
}

async function activate(page: Page, target: Locator) {
  await tabTo(page, target);
  await page.keyboard.press('Enter');
}

async function choose(page: Page, name: string, value: string) {
  const field = page.getByRole('combobox', { name, exact: true });
  await tabTo(page, field);
  await page.keyboard.press('Home');
  const options = page.getByRole('listbox', { name, exact: true });
  await expect(options).toBeVisible();
  const optionId = await options.locator(`[role="option"][data-value="${value}"]`).getAttribute('id');
  for (let index = 0; index < await options.getByRole('option').count(); index += 1) {
    if (await field.getAttribute('aria-activedescendant') === optionId) break;
    await page.keyboard.press('ArrowDown');
  }
  await expect(field).toHaveAttribute('aria-activedescendant', optionId!);
  await page.keyboard.press('Enter');
}

test('UX-11 keyboard-first walkthrough and recovery on the packaged WebUI', async ({ page, localApi, browser, browserName }, info) => {
  test.skip(!dataRoot, 'Set FNIRS_GUIDED_TEST_DATA to the public BIDS-NIRS tapping example.');
  test.setTimeout(180000);
  const evidence: Record<string, string> = {};
  const guide = page.locator('.guided-task-page');
  const screenshot = async (stem: string) => {
    await page.screenshot({ path: info.outputPath(`${stem}.png`), animations: 'disabled' });
    evidence[stem] = await guide.ariaSnapshot();
  };

  try {
    await page.setViewportSize({ width: 900, height: 680 });
    await page.goto('/projects');
    await activate(page, page.getByRole('button', { name: 'Analyze my data' }));
    await tabTo(page, page.getByRole('textbox', { name: 'Project name' }));
    await page.keyboard.insertText('UX-11 first-use acceptance');
    await tabTo(page, page.getByRole('textbox', { name: 'Data folder path' }));
    await page.keyboard.insertText(dataRoot!);
    const create = page.getByRole('button', { name: 'Create', exact: true });
    await expect(page.getByText('The server can read this folder.', { exact: true })).toBeVisible();
    await expect(create).toBeEnabled();
    await activate(page, create);
    const heading = guide.getByRole('heading', { name: 'Compare task conditions' });
    await expect(heading).toBeVisible();
    const project = new URL(page.url()).pathname.replace(/\/task$/, '');
    const guidedPath = `/api${project}/guided-task`;
    await expect(guide.getByRole('button', { name: 'Find recordings', exact: true })).toBeEnabled();
    await screenshot('01-first-entry');
    await activate(page, guide.getByRole('button', { name: 'Find recordings', exact: true }));
    await expect(guide.getByText('5 recordings found.', { exact: false })).toBeVisible({ timeout: 30000 });
    let releaseInspection: () => void = () => {};
    const inspectionGate = new Promise<void>(resolve => { releaseInspection = resolve; });
    const inspectionRoute = (url: URL) => url.pathname === guidedPath && url.searchParams.get('record_id') === records[0];
    await page.route(inspectionRoute, async route => {
      await inspectionGate;
      await route.continue();
    });
    const recording = guide.getByRole('combobox', { name: 'Recording to inspect' });
    try {
      await choose(page, 'Recording to inspect', records[0]);
      await expect(recording).toBeDisabled();
      await expect.soft(recording, 'Checking a recording should preserve focus on that selection').toBeFocused({ timeout: 500 });
      await page.keyboard.press('ArrowDown');
      await expect(recording).toHaveAttribute('aria-expanded', 'false');
    } finally {
      releaseInspection();
    }
    await expect(recording).toBeEnabled({ timeout: 30000 });
    await expect.soft(recording).toBeFocused({ timeout: 500 });
    await page.unroute(inspectionRoute);
    await page.setViewportSize({ width: 1280, height: 800 });
    await choose(page, 'Condition of interest', 'Tapping/Left');
    await choose(page, 'Comparison condition', 'Control');
    await choose(page, 'Short-channel regression', 'apply');
    await activate(page, guide.getByRole('button', { name: 'Save and check task' }));
    await expect(guide.getByText('The saved task passed Flow validation and compilation.')).toBeVisible({ timeout: 45000 });
    await screenshot('02-prepared-plan');

    let fault = true;
    let releaseRetry: () => void = () => {};
    const retryGate = new Promise<void>(resolve => { releaseRetry = resolve; });
    const statusRoute = (url: URL) => url.pathname === guidedPath && url.searchParams.get('record_id') === '';
    await page.route(statusRoute, async route => {
      if (fault) {
        await route.fulfill({ status: 503, json: { detail: 'The test service is temporarily unavailable.' } });
        return;
      }
      await retryGate;
      await route.continue();
    });
    await page.reload();
    await expect(guide.getByRole('alert')).toContainText('Could not load the guided task');
    await expect(guide.getByRole('link', { name: 'Open expert Flow' })).toBeVisible();
    await screenshot('03-load-error');
    const retry = guide.getByRole('button', { name: 'Retry loading task' });
    fault = false;
    try {
      await activate(page, retry);
      await expect(retry).toBeDisabled();
      await expect.soft(retry, 'Retry should retain keyboard focus while the request is outstanding').toBeFocused({ timeout: 500 });
    } finally {
      releaseRetry();
    }
    await expect(guide.getByRole('button', { name: 'Save and check task' })).toBeEnabled({ timeout: 30000 });
    await expect.soft(heading, 'Recovery should leave focus in Guided analysis').toBeFocused({ timeout: 500 });
    await page.unroute(statusRoute);
    await expect(guide.getByRole('combobox', { name: 'Condition of interest' })).toContainText('Tapping/Left');
    await expect(guide.getByRole('combobox', { name: 'Comparison condition' })).toContainText('Control');
    await screenshot('04-recovered-plan');

    const preview = guide.getByRole('button', { name: 'Run recording preview' });
    const formalButton = guide.getByRole('button', { name: 'Run full analysis' });
    const previewAnnouncement = await guide.locator('#guided-preview-status').elementHandle();
    const formalAnnouncement = await guide.locator('#guided-formal-status').elementHandle();
    expect(await previewAnnouncement.evaluate(element => element.getAttribute('role'))).toBe('status');
    expect(await formalAnnouncement.evaluate(element => element.getAttribute('role'))).toBe('status');
    await expect(preview).toBeDisabled();
    await expect(formalButton).toBeDisabled();
    await tabTo(page, guide.getByRole('textbox', { name: 'Operator Signature' }));
    await page.keyboard.insertText('Local browser acceptance');
    await activate(page, guide.getByRole('button', { name: 'Sign & Confirm' }));
    await expect(guide.getByText('Confirmed by Local browser acceptance')).toBeVisible();
    await expect(guide.getByRole('heading', { name: '3. Preview one recording' })).toBeFocused();
    const approval = await (await localApi.get(`${guidedPath}/confirmation?view=receipt`)).json();
    expect(approval.status).toBe('current');
    expect(approval.confirmation.plan.formal_record_ids).toEqual(records);
    await screenshot('05-confirmed-plan');

    await activate(page, preview);
    await expect(guide.getByText('Preview completed · sub-01_task-tapping', { exact: true })).toBeVisible({ timeout: 60000 });
    await expect.soft(preview, 'Preview progress should not drop keyboard focus').toBeFocused({ timeout: 500 });
    expect(await previewAnnouncement.evaluate(element => ({ connected: element.isConnected, text: element.textContent })))
      .toEqual({ connected: true, text: 'Preview completed · sub-01_task-tapping' });
    await expect(guide.getByText(/Quality check flagged/)).toBeVisible();
    await expect(guide.getByRole('region', { name: 'Recording timeline' })).toBeVisible();
    await screenshot('06-preview-result');

    await activate(page, formalButton);
    await expect(guide.getByText('5 of 5 recordings completed.', { exact: true })).toBeVisible({ timeout: 100000 });
    await expect.soft(formalButton, 'Formal progress should not drop keyboard focus').toBeFocused({ timeout: 500 });
    expect(await formalAnnouncement.evaluate(element => ({ connected: element.isConnected, text: element.textContent })))
      .toMatchObject({ connected: true, text: expect.stringContaining('5 of 5 recordings completed.') });
    const [formal] = await (await localApi.get(`/api${project}/attempts`)).json();
    expect(formal.confirmation_id).toBe(approval.confirmation.confirmation_id);

    await page.setViewportSize({ width: 1440, height: 960 });
    await choose(page, 'Condition of interest', 'Control');
    const conditionFields = ['Condition of interest', 'Comparison condition']
      .map((name) => guide.getByRole('combobox', { name }));
    await expect(guide.getByText('Choose two different conditions for the contrast.')).toBeVisible();
    for (const field of conditionFields) {
      await expect(field).toHaveAttribute('aria-invalid', 'true');
      await expect(field).toHaveAccessibleDescription('Choose two different conditions for the contrast.');
    }
    await expect(guide.getByRole('button', { name: 'Save and check task' })).toBeDisabled();
    await choose(page, 'Condition of interest', 'Tapping/Right');
    for (const field of conditionFields) {
      await expect(field).not.toHaveAttribute('aria-invalid');
      await expect(field).not.toHaveAttribute('aria-describedby');
    }
    await expect(guide.getByRole('button', { name: 'Save and check task' })).toBeEnabled();
    await expect(preview).toBeDisabled();
    await expect(formalButton).toBeDisabled();
    const previous = guide.getByText('Previous full analysis · different plan or preview', { exact: true });
    await activate(page, previous);
    await expect(guide.getByText(`Full analysis completed · ${formal.attempt_id}`, { exact: true })).toBeVisible();
    await screenshot('07-previous-evidence');
    await choose(page, 'Condition of interest', 'Tapping/Left');
    await expect(previous).toHaveCount(0);
    await page.setViewportSize({ width: 1280, height: 800 });

    const exportResponse = page.waitForResponse(response => response.request().method() === 'POST'
      && new URL(response.url()).pathname === `${guidedPath}/export-package/confirm`);
    await activate(page, guide.getByRole('button', { name: 'Export full analysis package' }));
    const review = page.getByRole('dialog', { name: 'Review ZIP contents' });
    await expect(review.getByText('manifest.json', { exact: true })).toBeVisible();
    await tabTo(page, review.getByRole('textbox', { name: 'Operator Signature' }));
    await page.keyboard.type('UX11 Archive');
    await activate(page, review.getByRole('button', { name: 'Confirm & Create ZIP' }));
    const exported = await (await exportResponse).json();
    expect(exported.archive?.archived_by).toBe('UX11 Archive');
    await expect(guide.getByText(/Verified package saved to/)).toBeVisible();
    expect(exported).toMatchObject({ verified: true, run_id: formal.attempt_id, snapshot_id: formal.snapshot_id });
    const download = guide.getByRole('link', { name: 'Download ZIP', exact: true });
    await expect.soft(download, 'A verified package should be downloadable from the Guided page').toBeVisible({ timeout: 500 });
    if (await download.isVisible()) {
      await tabTo(page, download);
      await expectVerifiedRunDownload(page, info, exported, {
        projectId: project.split('/').at(-1)!, runId: formal.attempt_id, snapshotId: formal.snapshot_id, records,
        approval: { confirmationId: approval.confirmation.confirmation_id,
          executionPlanSha256: approval.confirmation.plan.execution_plan_sha256 },
      }, () => page.keyboard.press('Enter'));
    }
    await screenshot('08-verified-package');
    const accessibility = await new AxeBuilder({ page }).include('.guided-task-page')
      .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']).analyze();
    expect.soft(accessibility.violations.map(item => ({ id: item.id, targets: item.nodes.map(node => node.target) })))
      .toEqual([]);
  } finally {
    await writeFile(info.outputPath('ux11-observations.json'), JSON.stringify({
      browser: browserName, version: browser.version(), platform: process.platform,
      viewport: '900 × 680 at entry; 1280 × 800 during review and execution; 1440 × 960 for the historical run',
      accessibilityTrees: evidence,
    }, null, 2));
  }
});

test('switching checklist scenarios discards a pending preview', async ({ page, localApi }) => {
  test.skip(!dataRoot, 'Run against the isolated WebUI backend.');
  const project = await localApi.post('/api/projects', { data: { name: 'Scenario isolation' } });
  expect(project.ok()).toBeTruthy();
  const { id } = await project.json();
  await page.goto('/projects/' + id + '/flow');
  const heading = page.locator('.checklist-heading h3');
  await expect(heading).toContainText('Task GLM');
  await expect(async () => {
    await page.locator('.checklist-toolbar button').first().click();
    await expect(page.locator('.checklist-preview')).toContainText('first_level_glm', { timeout: 500 });
  }).toPass({ timeout: 7000 });
  await page.getByRole('combobox', { name: 'Scenario', exact: true }).click();
  await page.getByRole('listbox').locator('[data-value="ml_classification"]').click();
  await expect(heading).toContainText('ML Classification');
  await expect(page.locator('.checklist-preview')).toHaveCount(0);
});
