import { expect, test } from '@playwright/test';
import { selectMenuOption } from './support/selectMenu.ts';

const dataRoot = process.env.FNIRS_GUIDED_TEST_DATA;

test('guides a real BIDS-NIRS recording through preview and formal analysis', async ({ page }) => {
  test.skip(!dataRoot, 'Set FNIRS_GUIDED_TEST_DATA to the extracted public BIDS-NIRS tapping dataset.');
  test.setTimeout(180000);
  await page.goto('/projects');
  await page.getByRole('button', { name: 'Analyze my data' }).click();
  await page.getByRole('textbox', { name: 'Project name' }).fill('Independent task analysis');
  await page.getByLabel('Data folder path').fill(dataRoot!);
  await page.getByRole('button', { name: 'Create', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Compare task conditions' })).toBeVisible();
  const projectPath = new URL(page.url()).pathname.replace(/\/task$/, '');
  await expect(page.getByRole('button', { name: 'Validate flow' })).toHaveCount(0);
  await page.getByRole('button', { name: 'Find recordings', exact: true }).click();
  await selectMenuOption(page, page.getByLabel('Recording to inspect'), 'sub-01_task-tapping');
  await selectMenuOption(page, page.getByLabel('Condition of interest'), 'Tapping/Left');
  await selectMenuOption(page, page.getByLabel('Comparison condition'), 'Control');
  await selectMenuOption(page, page.getByLabel('Short-channel regression'), 'apply');
  await page.getByRole('button', { name: 'Save and check task' }).click();
  await expect(page.getByText('The saved task passed Flow validation and compilation.')).toBeVisible({ timeout: 30000 });
  await page.getByRole('link', { name: 'Open expert Flow' }).click();
  await expect(page.locator('.react-flow__node[data-id="guided_short_channel"]')).toBeVisible();
  await page.getByRole('button', { name: 'Navigate to Guide' }).click();
  await expect(page.getByRole('button', { name: 'Run recording preview' })).toBeDisabled();
  await page.getByLabel('Approving researcher').fill('Local browser acceptance');
  await page.getByRole('button', { name: 'Confirm analysis plan' }).click();
  await expect(page.getByText('Confirmed by Local browser acceptance')).toBeVisible();
  await page.getByRole('button', { name: 'Run recording preview' }).click();
  await expect(page.getByText('Preview completed · sub-01_task-tapping')).toBeVisible({ timeout: 60000 });
  await expect(page.getByText('Contrast · Tapping/Left minus Control')).toBeVisible();
  await expect(page.getByText('Short-channel regression was applied.')).toBeVisible();
  await expect(page.getByText(/Quality check flagged/)).toBeVisible();
  const timeline = page.getByRole('region', { name: 'Recording timeline' });
  await expect(timeline.getByRole('img', { name: /HbO and HbR traces/ })).toBeVisible();
  await expect(timeline.getByText(/GLM input · µM/)).toBeVisible();
  await expect(timeline.getByText(/Modeled .*Samples/)).toBeVisible();
  const previews = `/api${projectPath}/guided-task/previews`;
  const [completed] = await (await page.request.get(previews)).json();
  expect(completed.confirmation_id).toBeTruthy();
  const timelineUrl = `${previews}/${completed.attempt_id}/timeline`;
  const timelineResponse = await page.request.get(timelineUrl);
  const overview = await timelineResponse.json();
  expect(timelineResponse.ok()).toBe(true);
  expect((await timelineResponse.body()).byteLength).toBeLessThanOrEqual(512 * 1024);
  expect(overview.hbo.length).toBeGreaterThan(0);
  expect(overview.hbr.length).toBeGreaterThan(0);
  expect(overview.items.some((item: { kind: string }) => item.kind === 'modeled_event')).toBe(true);
  const zoomRequest = page.waitForResponse((response) => response.url().includes('/timeline?')
    && new URL(response.url()).searchParams.has('end_s'));
  await timeline.getByRole('button', { name: 'Zoom in' }).click();
  const zoom = await (await zoomRequest).json();
  expect(zoom.end_s - zoom.start_s).toBeCloseTo(overview.end_s / 2);
  await timeline.getByRole('button', { name: 'Reset view' }).click();
  await expect(timeline.getByRole('button', { name: 'Pan earlier' })).toBeDisabled();
  const anotherProject = await page.request.post('/api/projects', { data: { name: 'Timeline isolation check' } });
  expect(anotherProject.ok()).toBe(true);
  const { id: otherId } = await anotherProject.json();
  expect((await page.request.get(timelineUrl.replace(projectPath, `/projects/${otherId}`))).status()).toBe(404);
  const artifact = page.getByRole('link', { name: 'sub-01_task-tapping_channel_results.csv' });
  const artifactUrl = await artifact.getAttribute('href');
  expect((await page.request.get(artifactUrl!)).ok()).toBe(true);
  expect(await (await page.request.get(`/api${projectPath}/attempts`)).json()).toEqual([]);
  await page.reload();
  await expect(page.getByText('Preview completed · sub-01_task-tapping')).toBeVisible({ timeout: 30000 });
  await expect(page.getByText('Confirmed by Local browser acceptance')).toBeVisible();
  await expect(timeline.getByRole('img', { name: /HbO and HbR traces/ })).toBeVisible();

  await page.getByRole('button', { name: 'Run confirmed analysis' }).click();
  await expect.poll(async () => {
    const jobs = await (await page.request.get(`/api${projectPath}/attempts`)).json();
    return jobs[0]?.result?.successful;
  }, { timeout: 90000 }).toBe(5);
  const before = await (await page.request.get(`/api${projectPath}/status`)).json();
  expect(before.last_attempt_id).toBeTruthy();
  const [formal] = await (await page.request.get(`/api${projectPath}/attempts`)).json();
  expect(formal.confirmation_id).toBe(completed.confirmation_id);
  expect(formal.submission_scope).toBe(`formal:${completed.attempt_id}`);
  const exportResponse = page.waitForResponse((response) => response.request().method() === 'POST'
    && new URL(response.url()).pathname.endsWith('/export-package'));
  await page.getByRole('button', { name: 'Export formal run package' }).click();
  const exported = await (await exportResponse).json();
  expect(exported.run_id).toBe(formal.attempt_id);
  expect(exported.snapshot_id).toBe(formal.snapshot_id);
  expect(exported.verified).toBe(true);
  await expect(page.getByText(/Verified package saved to/)).toBeVisible();
  const groupPath = `/api${projectPath}/results/group`;
  const groupBefore = await (await page.request.get(groupPath)).json();
  expect(groupBefore.files.length).toBeGreaterThan(0);
  await page.getByRole('link', { name: 'View formal results' }).click();
  await expect(page).toHaveURL(new RegExp(`/results\\?run_id=${formal.attempt_id}$`));
  await expect(page.getByText(`Guided formal run · ${formal.attempt_id}`)).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Channel Results' })).toBeVisible();
  await expect(page.getByText(/5 files ·/)).toBeVisible();
  await page.getByRole('tab', { name: 'QC Results', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'QC Results' })).toBeVisible();
  await expect(page.getByText(/sub-01.*_qc_summary\.json/)).toBeVisible();
  await page.getByRole('link', { name: 'Export this run' }).click();
  await expect(page.getByRole('combobox', { name: 'Export scope' })).toContainText(formal.attempt_id);
  await page.goto(`${projectPath}/task`);
  const previewRequest = page.waitForResponse((response) =>
    response.request().method() === 'POST' && new URL(response.url()).pathname.endsWith('/guided-task/previews'));
  await page.getByRole('button', { name: 'Run recording preview' }).click();
  const second = await (await previewRequest).json();
  await expect.poll(async () => {
    const job = await (await page.request.get(
      `/api${projectPath}/guided-task/previews/${second.attempt_id}`,
    )).json();
    return job.status;
  }, { timeout: 60000 }).toBe('completed');
  const after = await (await page.request.get(`/api${projectPath}/status`)).json();
  expect(after.last_attempt_id).toBe(before.last_attempt_id);
  expect(await (await page.request.get(groupPath)).json()).toEqual(groupBefore);
  expect(await (await page.request.get(`/api${projectPath}/attempts`)).json()).toHaveLength(1);

  await page.goto(`${projectPath}/package`);
  await selectMenuOption(page, page.getByRole('combobox', { name: 'Export scope' }), formal.attempt_id);
  await page.getByRole('button', { name: 'Archive run evidence' }).click();
  const archiveResponse = page.waitForResponse((response) => response.request().method() === 'POST'
    && new URL(response.url()).pathname.endsWith(`/attempts/${formal.attempt_id}/archive`));
  await page.getByRole('button', { name: 'Confirm run archive' }).click();
  const response = await archiveResponse;
  const archived = await response.json();
  expect(response.status(), JSON.stringify(archived)).toBe(200);
  expect(archived.run_id).toBe(formal.attempt_id);
  expect(archived.snapshot_id).toBe(formal.snapshot_id);
  expect(archived.archive_sha256).toMatch(/^[a-f0-9]{64}$/);
  await expect(page.getByText(/Run archive saved to/)).toBeVisible();
  const archivedJob = await (await page.request.get(`/api${projectPath}/attempts/${formal.attempt_id}`)).json();
  expect(archivedJob.result.run_archive_sha256).toBe(archived.archive_sha256);
  await page.goto(`${projectPath}/task`);
  await selectMenuOption(page, page.getByLabel('Condition of interest'), 'Control');
  await selectMenuOption(page, page.getByLabel('Comparison condition'), 'Tapping/Left');
  await page.getByRole('button', { name: 'Save and check task' }).click();
  await expect(page.getByLabel('Approving researcher')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Run recording preview' })).toBeDisabled();
  await expect(page.getByText('Previous preview · different plan or selection', { exact: true })).toBeVisible();
  await expect(page.getByText('Previous formal run · different plan or preview', { exact: true })).toBeVisible();
  await expect(page.getByRole('link', { name: 'View formal results' })).toHaveCount(0);
  await page.getByLabel('Approving researcher').fill('Browser reverse contrast');
  await page.getByRole('button', { name: 'Confirm analysis plan' }).click();
  await page.getByRole('button', { name: 'Run recording preview' }).click();
  await expect(page.getByText('Contrast · Control minus Tapping/Left')).toBeVisible({ timeout: 60000 });
  const runsUrl = `**/api${projectPath}/guided-task/runs`;
  const capacityFailureId = 'attempt-simulated-capacity-failure';
  await page.route(runsUrl, async (route) => {
    const request = route.request().postDataJSON();
    await route.fulfill({ status: 202, json: {
      ...formal,
      attempt_id: capacityFailureId,
      status: 'failed',
      result: null,
      confirmation_id: request.confirmation_id,
      submission_scope: `formal:${request.preview_id}`,
      error_code: 'PROJECT_BUNDLE_CAPACITY_EXCEEDED',
      error: 'The editable bundle is full.',
    } });
  }, { times: 1 });
  await page.getByRole('button', { name: 'Run confirmed analysis' }).click();
  await expect(page.getByRole('link', { name: 'Archive previous run evidence' })).toBeVisible();
  const retryRequest = page.waitForRequest((request) => request.method() === 'POST'
    && new URL(request.url()).pathname.endsWith('/guided-task/runs'));
  await page.getByRole('button', { name: 'Retry confirmed analysis' }).click();
  expect((await retryRequest).postDataJSON().idempotency_key).toBe(`webui-formal-retry:${capacityFailureId}`);
  await expect.poll(async () => {
    const jobs = await (await page.request.get(`/api${projectPath}/attempts`)).json();
    return jobs[0]?.attempt_id !== formal.attempt_id && jobs[0]?.result?.successful;
  }, { timeout: 90000 }).toBe(5);
  const [newFormal] = await (await page.request.get(`/api${projectPath}/attempts`)).json();
  expect(newFormal.snapshot_id).not.toBe(formal.snapshot_id);
  expect(newFormal.confirmation_id).not.toBe(formal.confirmation_id);
  const historicalGroup = await page.request.get(`${groupPath}?run_id=${formal.attempt_id}`);
  expect(historicalGroup.ok()).toBe(true);
  expect(await historicalGroup.json()).toEqual(groupBefore);
  const archivedQc = await (await page.request.get(`/api${projectPath}/results/qc?run_id=${formal.attempt_id}`)).json();
  expect(archivedQc.file_count).toBe(5);
  expect((await page.request.post(`/api${projectPath}/export-package`, {
    data: { run_id: formal.attempt_id, snapshot_id: newFormal.snapshot_id },
  })).status()).toBe(422);

  await page.goto(`${projectPath}/package`);
  await selectMenuOption(page, page.getByRole('combobox', { name: 'Export scope' }), formal.attempt_id);
  const historyExport = page.waitForResponse((response) => response.request().method() === 'POST'
    && new URL(response.url()).pathname.endsWith('/export-package'));
  await page.getByRole('button', { name: 'Create ZIP', exact: true }).click();
  const historical = await (await historyExport).json();
  expect(historical.run_id).toBe(formal.attempt_id);
  expect(historical.snapshot_id).toBe(formal.snapshot_id);
  expect(historical.verified).toBe(true);
  expect(historical.contents).toEqual(exported.contents);
});

test('AI Draft Review uses recorded task labels and runs the reviewed contrasts', async ({ page }) => {
  test.skip(!dataRoot, 'Set FNIRS_GUIDED_TEST_DATA to the extracted public BIDS-NIRS tapping dataset.');
  test.setTimeout(180000);
  await page.goto('/projects');
  await page.getByRole('button', { name: '+ New Project', exact: true }).click();
  await page.getByRole('textbox', { name: 'Project name' }).fill('Recorded task labels');
  await page.getByLabel('Data folder path').fill(dataRoot!);
  await page.getByRole('button', { name: 'Create', exact: true }).click();
  await expect(page).toHaveURL(/\/flow$/);
  const projectPath = new URL(page.url()).pathname.replace(/\/flow$/, '');
  await page.getByRole('button', { name: 'AI Assist', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Add 15.0 (5/5)', exact: true })).toBeVisible();
  await page.getByLabel('Planned conditions').fill('Tapping/Left, Tapping/Right, Control');
  await expect(page.getByText('Additional model terms get zero contrast weight: 15.0.')).toBeVisible();
  await page.getByRole('button', { name: 'Generate draft' }).click();
  await expect(page.getByText('Candidate saved for review.')).toBeVisible();
  await page.getByRole('button', { name: 'Validate draft' }).click();
  await expect(page.getByText(/0 errors ·/)).toBeVisible();
  await page.getByRole('button', { name: /^3 Review$/ }).click();
  const confirmations = page.locator('.confirmation-item input[type="checkbox"]');
  await confirmations.first().waitFor();
  for (const checkbox of await confirmations.all()) await checkbox.check();
  await page.getByLabel('Reviewer').fill('Recorded-label browser test');
  await page.getByRole('button', { name: 'Apply reviewed draft' }).click();
  await page.getByRole('button', { name: 'Confirm apply' }).click();
  await expect(page.getByText('AI draft applied', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Close AI Draft Review' }).click();
  await page.getByRole('button', { name: 'Validate flow' }).click();
  await expect(page.getByText('Validation passed', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Compile flow' }).click();
  await expect(page.getByText('Compile complete', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Navigate to Data' }).click();
  await page.getByRole('button', { name: /BIDS-NIRS Finger Tapping/ }).click();
  await page.getByRole('button', { name: 'Discover Dataset', exact: true }).click();
  await page.getByRole('button', { name: 'Run', exact: true }).click();
  await expect(page).toHaveURL(`${new URL(page.url()).origin}${projectPath}/runs`);
  await expect(page.getByRole('heading', { name: 'Run Monitor' })).toBeVisible();
  await expect.poll(async () => {
    const jobs = await (await page.request.get(`/api${projectPath}/attempts`)).json();
    return jobs[0]?.result?.successful;
  }, { timeout: 90000 }).toBe(5);
  const [run] = await (await page.request.get(`/api${projectPath}/attempts`)).json();
  await page.getByRole('button', { name: 'Navigate to Results' }).click();
  await page.getByRole('tab', { name: 'Channel', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Channel Results' })).toBeVisible();
  await expect(page.getByText(/5 files ·/)).toBeVisible();
  await page.getByRole('link', { name: 'Export this run' }).click();
  await expect(page.getByRole('combobox', { name: 'Export scope' })).toContainText(run.attempt_id);
  const exportResponse = page.waitForResponse((response) =>
    response.request().method() === 'POST' && new URL(response.url()).pathname.endsWith('/export-package'));
  await page.getByRole('button', { name: 'Create ZIP', exact: true }).click();
  const exported = await (await exportResponse).json();
  expect(exported.verified).toBe(true);
  expect(exported.run_id).toBe(run.attempt_id);
});
