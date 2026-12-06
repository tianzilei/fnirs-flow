import { expect, test } from '@playwright/test';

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
  await page.getByRole('button', { name: 'Find recordings' }).click();
  await page.getByLabel('Recording to inspect').selectOption('sub-01_task-tapping');
  await page.getByLabel('Condition of interest').selectOption('Tapping/Left');
  await page.getByLabel('Comparison condition').selectOption('Control');
  await page.getByLabel('Short-channel regression').selectOption('apply');
  await page.getByRole('button', { name: 'Save and check task' }).click();
  await expect(page.getByText('The saved task passed Flow validation and compilation.')).toBeVisible({ timeout: 30000 });
  await page.getByRole('link', { name: 'Open expert Flow' }).click();
  await expect(page.locator('.react-flow__node[data-id="guided_short_channel"]')).toBeVisible();
  await page.getByRole('link', { name: 'Back to guided task' }).click();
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
  await expect(timeline.getByRole('button', { name: 'Earlier' })).toBeDisabled();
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
  await page.getByLabel('Export scope').selectOption(formal.attempt_id);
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
  await page.getByLabel('Condition of interest').selectOption('Control');
  await page.getByLabel('Comparison condition').selectOption('Tapping/Left');
  await page.getByRole('button', { name: 'Save and check task' }).click();
  await expect(page.getByLabel('Approving researcher')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Run recording preview' })).toBeDisabled();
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
  expect((await page.request.post(`/api${projectPath}/export-package`, {
    data: { run_id: formal.attempt_id, snapshot_id: newFormal.snapshot_id },
  })).status()).toBe(422);

  await page.goto(`${projectPath}/package`);
  await page.getByLabel('Export scope').selectOption(formal.attempt_id);
  const historyExport = page.waitForResponse((response) => response.request().method() === 'POST'
    && new URL(response.url()).pathname.endsWith('/export-package'));
  await page.getByRole('button', { name: 'Export Package', exact: true }).click();
  const historical = await (await historyExport).json();
  expect(historical.run_id).toBe(formal.attempt_id);
  expect(historical.snapshot_id).toBe(formal.snapshot_id);
  expect(historical.verified).toBe(true);
  expect(historical.contents).toEqual(exported.contents);
});
