import { copyFile, mkdir, writeFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { expect, type Locator, type Page } from '@playwright/test';
import { test } from './support/localApi.ts';

const origin = `http://127.0.0.1:${process.env.FNIRS_PLAYWRIGHT_BACKEND_PORT ?? '8000'}`;
const sample = process.env.FNIRS_GUIDED_TEST_DATA;
const recording = 'sub-01/nirs/sub-01_task-tapping_nirs.snirf';
const decimalSeconds = /^[\d,]+\.\d{2} s$/;
test.use({ baseURL: origin });

async function toggleChannelWithoutShift(page: Page, panel: Locator, checkbox: Locator, checked: boolean, delayedChannel: string) {
  const smoothingToggle = panel.getByRole('checkbox', { name: 'Smooth', exact: true });
  const zoom = panel.getByRole('button', { name: 'Zoom in', exact: true });
  const timeline = (url: URL) => url.pathname.endsWith('/raw-recordings/timeline') && url.searchParams.get('channel') === delayedChannel;
  let release: () => void = () => {};
  const gate = new Promise<void>(resolve => { release = resolve; });
  await expect(zoom).toBeEnabled();
  await checkbox.focus();
  const before = [await checkbox.boundingBox(), await smoothingToggle.boundingBox()];
  expect(before.every(Boolean)).toBe(true);
  await page.route(timeline, async route => {
    await gate;
    await route.continue();
  });
  try {
    const request = page.waitForRequest(item => timeline(new URL(item.url())));
    await checkbox.press('Space');
    await request;
    await expect(checkbox).toBeChecked({ checked });
    await expect(checkbox).toBeFocused();
    await expect(zoom).toBeDisabled();
    expect([await checkbox.boundingBox(), await smoothingToggle.boundingBox()]).toEqual(before);
    await expect(panel.getByText('Reading recording timeline…', { exact: true })).toHaveCount(0);
    const response = page.waitForResponse(item => timeline(new URL(item.url())));
    release();
    await response;
    const secondCurve = panel.getByRole('img', { name: 'Signal trace for S1_D1 850, V' });
    await expect(secondCurve).toHaveCount(checked ? 1 : 0);
    await expect(zoom).toBeEnabled();
    expect([await checkbox.boundingBox(), await smoothingToggle.boundingBox()]).toEqual(before);
  } finally {
    release();
    await page.unroute(timeline);
  }
}

test('discovers CSV metadata and views all selected SNIRF channels on one page', async ({ page, localApi }, info) => {
  test.skip(!sample, 'Set FNIRS_GUIDED_TEST_DATA to the public BIDS-NIRS tapping example.');
  test.setTimeout(80000);
  const dataset = join(process.env.FNIRS_PLAYWRIGHT_STATE_DIR!, `raw-recording-fixture-${info.project.name}`);
  await mkdir(dirname(join(dataset, recording)), { recursive: true });
  await copyFile(join(sample!, recording), join(dataset, recording));
  await writeFile(join(dataset, 'participants.csv'), 'participant_id,include,group\nsub-01,1,"Control, site A"\n');
  const project = await localApi.post('/api/projects', {
    data: { name: 'CSV and raw timeline', data_root: dataset },
  });
  expect(project.ok(), await project.text()).toBeTruthy();
  const { id } = await project.json();
  await page.addInitScript(() => {
    const fillText = CanvasRenderingContext2D.prototype.fillText;
    CanvasRenderingContext2D.prototype.fillText = function (text, x, y, maxWidth) {
      if (this.canvas.closest('.raw-recording-panel')) {
        const attribute = text.endsWith(' s') ? 'data-test-time-tick' : 'data-test-value-tick';
        this.canvas.setAttribute(attribute, text);
      }
      if (maxWidth === undefined) fillText.call(this, text, x, y);
      else fillText.call(this, text, x, y, maxWidth);
    };
  });
  await page.setViewportSize({ width: 1080, height: 760 });
  await page.goto(`/projects/${id}/data`);
  await page.getByRole('button', { name: 'Find recordings' }).click();
  const tablePath = page.getByLabel('Table path');
  await expect(tablePath).toHaveValue('participants.csv');
  const advanced = page.getByRole('button', { name: 'Show advanced column roles' });
  const box = await page.getByRole('textbox', { name: 'Group column' }).boundingBox();
  const toggle = await advanced.boundingBox();
  expect(toggle!.y - (box!.y + box!.height)).toBeGreaterThanOrEqual(12);
  await advanced.press('Enter');
  await expect(page.getByRole('button', { name: 'Hide advanced column roles' })).toHaveAttribute('aria-expanded', 'true');
  await page.getByLabel('Include column', { exact: true }).fill('include');
  await page.getByLabel('Label column', { exact: true }).fill('group');
  await page.getByRole('button', { name: 'Import table' }).click();
  await expect(page.getByRole('heading', { name: 'Participant matching' })).toBeVisible();
  await expect(page.getByText('Control, site A', { exact: true })).toBeVisible();
  const revisionBeforeReload = (await (await localApi.get(`/api/projects/${id}`)).json()).revision;
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Participant matching' })).toBeVisible();
  await expect(page.getByText('Control, site A', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Participants', exact: true }).click();
  await expect(tablePath).toHaveValue('participants.csv');
  await expect(page.getByLabel('Include column', { exact: true })).toHaveValue('include');
  await advanced.click();
  await expect(page.getByLabel('Label column', { exact: true })).toHaveValue('group');
  expect((await (await localApi.get(`/api/projects/${id}`)).json()).revision).toBe(revisionBeforeReload);
  await page.getByRole('button', { name: 'Participant matching', exact: true }).click();
  await page.getByRole('button', { name: 'Inspect raw recordings' }).press('Enter');
  const panel = page.getByRole('region', { name: 'Raw Recordings' });
  await expect(panel.getByRole('heading', { name: 'Raw Recordings' })).toBeFocused();
  await expect(panel.getByRole('combobox', { name: 'Recording' })).toHaveValue(recording);
  const firstCurve = panel.getByRole('img', { name: 'Signal trace for S1_D1 760, V' });
  await expect(firstCurve).toBeVisible();
  await firstCurve.scrollIntoViewIfNeeded();
  await expect(firstCurve).toHaveAttribute('data-test-time-tick', decimalSeconds);
  await expect(firstCurve).toHaveAttribute('data-test-value-tick', /^-?\d\.\d{2}e[+-]\d+$/);
  await expect(panel.getByText(/56 channels.*7\.8125 Hz/)).toBeVisible();
  await expect(panel.getByText(/Overview preserves local extrema/)).toBeVisible();
  await panel.getByText('Channel settings · 1 selected', { exact: true }).click();
  const filter = panel.getByRole('searchbox', { name: 'Filter channels' });
  await filter.fill('850');
  await expect(panel.getByRole('checkbox', { name: 'S1_D1 760', exact: true })).toHaveCount(0);
  const secondChannel = panel.getByRole('checkbox', { name: 'S1_D1 850', exact: true });
  await toggleChannelWithoutShift(page, panel, secondChannel, true, '1');
  await secondChannel.uncheck();
  await expect(panel.getByRole('img', { name: 'Signal trace for S1_D1 850, V' })).toHaveCount(0);
  const plots = panel.locator('.raw-channel-plot');
  await panel.getByRole('button', { name: 'Select all', exact: true }).click();
  await expect(panel.getByText('Channel settings · 29 selected', { exact: true })).toBeVisible();
  await expect(plots).toHaveCount(29, { timeout: 25000 });
  await panel.getByRole('button', { name: 'Invert selection', exact: true }).click();
  await expect(plots).toHaveCount(1);
  await expect(panel.getByText('Channel settings · 1 selected', { exact: true })).toBeVisible();
  await filter.clear();
  await panel.getByRole('button', { name: 'Select all', exact: true }).click();
  await expect(plots).toHaveCount(56, { timeout: 25000 });
  await expect(panel.getByRole('button', { name: /^(Previous|Next) channels$/ })).toHaveCount(0);
  const toolbar = panel.getByRole('region', { name: 'Recording controls', exact: true });
  const chartViewport = async (index: number) => {
    const chart = plots.nth(index).getByRole('img');
    await chart.evaluate(element => element.scrollIntoView({ block: 'start' }));
    await expect(toolbar).toBeInViewport();
    const chartBox = (await chart.boundingBox())!;
    const toolbarBox = (await toolbar.boundingBox())!;
    const workspace = (await page.locator('.data-import').boundingBox())!;
    expect(chartBox.y + chartBox.height).toBeLessThanOrEqual(toolbarBox.y);
    expect(Math.abs(toolbarBox.y + toolbarBox.height - workspace.y - workspace.height)).toBeLessThan(2);
    return toolbarBox.y;
  };
  expect(Math.abs(await chartViewport(27) - await chartViewport(40))).toBeLessThan(2);
  await plots.last().scrollIntoViewIfNeeded();
  await expect(plots.last().getByRole('img')).toBeInViewport();
  await expect(plots.last().getByRole('img')).toHaveAttribute('data-test-time-tick', decimalSeconds);
  await panel.getByRole('button', { name: 'Invert selection', exact: true }).click();
  await expect(plots).toHaveCount(0);
  await filter.fill('S1_D1 760');
  await panel.getByRole('checkbox', { name: 'S1_D1 760', exact: true }).check();
  await filter.fill('S1_D1 850');
  await secondChannel.check();
  await expect(panel.getByRole('img', { name: 'Signal trace for S1_D1 760, V' })).toBeVisible();
  await expect(panel.getByRole('img', { name: 'Signal trace for S1_D1 850, V' })).toBeVisible();
  const runClusters = async (name: string) => {
    const response = page.waitForResponse(item => new URL(item.url()).pathname.endsWith('/raw-recordings/clusters'));
    await panel.getByRole('button', { name, exact: true }).click();
    const result = await response;
    expect(result.ok()).toBe(true);
    return result.json();
  };
  const clusterMethod = panel.getByRole('combobox', { name: 'Clustering method', exact: true });
  await expect(clusterMethod).toHaveValue('auto');
  await filter.clear();
  const grouping = await runClusters('Cluster channels');
  const clusterSelector = panel.getByRole('combobox', { name: 'Channel cluster' });
  await expect(clusterSelector).toBeVisible();
  expect(grouping.sampled_times).toBe(4096);
  expect(grouping.method).toBe('auto');
  expect(grouping.threshold).toBe(0.8);
  expect(grouping.clusters[0].signal).toMatch(/Intensity (760|850) nm/);
  await clusterSelector.selectOption('0');
  await expect(panel.getByRole('group', { name: 'Channels to display' }).getByRole('checkbox'))
    .toHaveCount(grouping.clusters[0].channels.length);
  await expect(plots).toHaveCount(2);
  await filter.fill('850');
  const selectionActions = panel.getByRole('group', { name: 'Channel selection actions' });
  await expect(selectionActions.getByRole('button')).toHaveText(['Select all', 'Clear all', 'Invert selection']);
  const clearAll = selectionActions.getByRole('button', { name: 'Clear all', exact: true });
  await clearAll.press('Enter');
  await expect(plots).toHaveCount(0);
  await expect(clearAll).toBeDisabled();
  await expect(clearAll).toBeFocused();
  await expect(clusterSelector).toHaveValue('0');
  await expect(filter).toHaveValue('850');
  await clusterSelector.selectOption('all');
  await filter.fill('S1_D1 760');
  await panel.getByRole('checkbox', { name: 'S1_D1 760', exact: true }).check();
  await filter.fill('S1_D1 850');
  await secondChannel.check();
  await filter.clear();
  await expect(plots).toHaveCount(2);
  if (info.project.name === 'chromium') {
    await page.screenshot({ path: info.outputPath('channel-settings.png'), timeout: 5000 });
  }
  const responses = ['0', '1'].map(channel => page.waitForResponse(candidate => {
    const url = new URL(candidate.url());
    return url.pathname.endsWith('/raw-recordings/timeline') && url.searchParams.has('end_s')
      && url.searchParams.get('channel') === channel;
  }));
  await panel.getByRole('button', { name: 'Zoom in' }).press('Enter');
  const [first, second] = await Promise.all(responses.map(async response => (await response).json()));
  expect(first.end_s - first.start_s).toBeCloseTo(first.duration_s / 2);
  expect(second.start_s).toBe(first.start_s);
  expect(second.end_s).toBe(first.end_s);
  await firstCurve.scrollIntoViewIfNeeded();
  await expect(firstCurve).toHaveAttribute('data-test-time-tick',
    `${first.end_s.toLocaleString('en', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} s`);
  await expect(firstCurve).toHaveAttribute('data-test-value-tick', /^-?\d\.\d{2}e[+-]\d+$/);
  await expect(panel.getByRole('button', { name: 'Re-cluster view' })).toBeEnabled();
  const smoothing = panel.getByRole('group', { name: 'Smoothing', exact: true });
  const zoomControls = panel.getByRole('group', { name: 'Zoom', exact: true });
  const pan = panel.getByRole('group', { name: 'Pan time window' });
  const earlier = pan.getByRole('button', { name: 'Earlier', exact: true });
  const later = pan.getByRole('button', { name: 'Later', exact: true });
  const range = panel.getByRole('form', { name: 'Set time range' });
  const start = range.getByRole('spinbutton', { name: 'Start (s)', exact: true });
  const end = range.getByRole('spinbutton', { name: 'End (s)', exact: true });
  const expectControlStrip = async () => {
    const groups = await Promise.all([smoothing, zoomControls, pan, range].map(group => group.boundingBox()));
    const [first, ...rest] = groups.map(box => box!);
    let previous = first;
    for (const current of rest) {
      expect(current.x).toBeGreaterThanOrEqual(previous.x + previous.width);
      expect(Math.abs(current.y + current.height / 2 - first.y - first.height / 2)).toBeLessThan(2);
      previous = current;
    }
    await expect(range).toHaveCSS('border-inline-start-width', '1px');
  };
  await expectControlStrip();
  await expect(earlier).toHaveText('');
  await expect(later).toHaveText('');
  await expect(later).toBeEnabled();
  await expect(start).toHaveValue(String(first.start_s));
  await expect(end).toHaveValue(String(first.end_s));
  await start.fill('124.5');
  await end.fill('120');
  await end.press('Enter');
  await expect(panel.getByRole('alert')).toHaveText('Enter an increasing time range within the recording.');
  await end.fill('150');
  await end.press('Enter');
  await expect(panel.getByText('124.5–150 s', { exact: true })).toBeVisible();
  await earlier.press('Enter');
  await expect(panel.getByText('104.1–129.6 s', { exact: true })).toBeVisible();
  await expect(start).toHaveValue('104.1');
  await expect(end).toHaveValue('129.6');
  await later.press('Enter');
  await expect(panel.getByText('124.5–150 s', { exact: true })).toBeVisible();
  const windowClusters = await runClusters('Re-cluster view');
  expect(windowClusters.start_s).toBeCloseTo(124.5);
  expect(windowClusters.end_s).toBeCloseTo(150);
  await panel.getByRole('checkbox', { name: 'Smooth', exact: true }).check();
  const smoothWindow = panel.getByRole('spinbutton', { name: 'Smooth window (s)' });
  await expect(smoothWindow).toHaveValue('1');
  await page.setViewportSize({ width: 900, height: 680 });
  await expectControlStrip();
  expect(await toolbar.locator('.raw-recording-control-strip').evaluate(strip => strip.scrollWidth <= strip.clientWidth + 1)).toBe(true);
  await smoothWindow.fill('3');
  if (info.project.name === 'chromium') {
    await page.screenshot({ path: info.outputPath('recording-controls.png'), timeout: 5000 });
  }
  await page.setViewportSize({ width: 1080, height: 760 });
  const trace = panel.getByRole('region', { name: 'S1_D1 850' });
  await expect(trace.getByText(/3 s moving average/)).toBeVisible();
  expect(await runClusters('Cluster channels')).toEqual(windowClusters);
  await panel.getByRole('button', { name: 'Clear clusters' }).click();
  await expect(clusterSelector).toHaveCount(0);
  await clusterMethod.selectOption('fixed');
  const kInput = panel.getByRole('spinbutton', { name: 'Total clusters (k)', exact: true });
  const clusterButton = panel.getByRole('button', { name: 'Cluster channels', exact: true });
  await expect(clusterButton).toBeDisabled();
  await kInput.fill('1');
  await clusterButton.click();
  await expect(panel.getByRole('alert')).toContainText('Use k between 2 and 56');
  await kInput.fill('4');
  const fixed = await runClusters('Cluster channels');
  expect(fixed.method).toBe('k_medoids');
  expect(fixed.k).toBe(4);
  expect(fixed.threshold).toBeNull();
  expect(fixed.clusters).toHaveLength(4);
  expect([...new Set(fixed.clusters.map((cluster: { signal: string }) => cluster.signal))].sort())
    .toEqual(['Intensity 760 nm', 'Intensity 850 nm']);
  await clusterSelector.selectOption('0');
  await expect(panel.getByRole('group', { name: 'Channels to display' }).getByRole('checkbox'))
    .toHaveCount(fixed.clusters[0].channels.length);
  await panel.getByRole('button', { name: 'Clear clusters' }).click();
  await clusterMethod.selectOption('auto');
  const revision = (await (await localApi.get(`/api/projects/${id}`)).json()).revision;
  await panel.getByRole('button', { name: 'Full recording' }).click();
  await expect(later).toBeDisabled();
  await expect(start).toHaveValue('0');
  await expect(end).toHaveValue(String(first.duration_s));
  await trace.getByRole('img').click({ position: { x: 122, y: 80 } });
  await expect(trace.getByRole('textbox', { name: 'Annotation text' })).toBeFocused();
  await trace.getByRole('spinbutton', { name: 'Time (s)', exact: true }).fill('125.5');
  await trace.getByRole('textbox', { name: 'Annotation text' }).fill('\u8fd0\u52a8\u4f2a\u5f71\u5f85\u6838\u5bf9');
  await trace.getByRole('button', { name: 'Save annotation' }).press('Enter');
  const savedAnnotations = trace.getByRole('listitem');
  await expect(savedAnnotations.getByText('\u8fd0\u52a8\u4f2a\u5f71\u5f85\u6838\u5bf9', { exact: true })).toBeVisible();
  await trace.getByRole('button', { name: 'Edit annotation' }).click();
  await trace.getByRole('textbox', { name: 'Annotation text' }).fill('\u5df2\u590d\u6838\u8fd0\u52a8\u4f2a\u5f71');
  await trace.getByRole('button', { name: 'Save annotation' }).press('Enter');
  await expect(savedAnnotations.getByText('\u5df2\u590d\u6838\u8fd0\u52a8\u4f2a\u5f71', { exact: true })).toBeVisible();
  expect((await (await localApi.get(`/api/projects/${id}`)).json()).revision).toBe(revision);
  await page.reload();
  await page.getByRole('button', { name: 'Inspect raw recordings', exact: true }).click();
  await panel.getByText('Channel settings · 1 selected', { exact: true }).click();
  await panel.getByRole('checkbox', { name: 'S1_D1 850', exact: true }).check();
  await expect(trace.getByText('\u5df2\u590d\u6838\u8fd0\u52a8\u4f2a\u5f71', { exact: true })).toBeVisible();
  await trace.getByRole('button', { name: '125.5 s' }).click();
  await expect(panel.getByText('115.5–135.5 s', { exact: true })).toBeVisible();
  await trace.getByRole('button', { name: 'Delete annotation' }).click();
  await trace.getByRole('button', { name: 'Confirm delete' }).click();
  await expect(trace.getByText('\u5df2\u590d\u6838\u8fd0\u52a8\u4f2a\u5f71', { exact: true })).toHaveCount(0);
});
