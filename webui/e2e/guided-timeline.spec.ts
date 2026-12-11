import { expect, test } from '@playwright/test';
import { apiPath, installProjectApi, json, project, readiness } from './support/apiMocks.ts';
import type { PreviewTimelinePage } from '../src/api/generated';

const timelineArtifact = { type: 'PreviewTimeline', relative_path: 'preview_timeline.json' };

function timeline(record: string): PreviewTimelinePage {
  return {
    metadata: {
      schema_version: 1, record_id: record, revision: 3, input_seal: 'input', compiled_seal: 'flow',
      sfreq: 10, n_samples: 100, duration_s: 10, time_origin: 'first_stored_sample', channel: 'S1_D2',
      signal_stage: 'glm_input', signal_unit: 'µM',
      qc: { channels: 4, flagged_channels: 1, representative_status: 'pass', glm_excluded_channels: 0 },
    },
    start_s: 0, end_s: 10, previous_offset: null, next_offset: null,
    items: [
      { kind: 'modeled_event', condition: 'Zero duration', start_s: 2.4, end_s: 2.5, start_sample: 24,
        end_sample: 25, source_row: 2, onset_s: 2.49, duration_s: 0 },
      { kind: 'excluded_event', condition: 'Excluded by flag', start_s: 3, end_s: 4,
        source_row: 3, onset_s: 3, duration_s: 1, reason: 'include_flag' },
      { kind: 'missing', start_s: 5, end_s: 6, reason: 'acquisition_gap' },
      { kind: 'bad', start_s: 7, end_s: 7.5, reason: 'bad_annotation' },
    ],
    hbo: [{ sample: 0, value: -1, connected: false }, { sample: 49, value: 1, connected: true },
      { sample: 60, value: 2, connected: false }, { sample: 99, value: 1, connected: true }],
    hbr: [{ sample: 0, value: 1, connected: false }, { sample: 49, value: -1, connected: true },
      { sample: 60, value: -2, connected: false }, { sample: 99, value: 0, connected: true }],
  };
}

function guidedJob(projectId: string, status = 'completed') {
  const record_id = `${projectId}-recording`;
  return {
    attempt_id: `${projectId}-preview`, record_id, status, positive: 'task', negative: 'control', short_channel: 'omit',
    error: status === 'failed' ? 'Preview could not run.' : undefined,
    result: status === 'completed' ? { runs: [{ run_id: record_id, atom_results: [], artifacts: [timelineArtifact] }] } : null,
  };
}

test.beforeEach(async ({ page }) => {
  await installProjectApi(page, { value: {} });
  await page.route(/\/api\/projects(?:\/p[12]\/status)?$/, (route) => (
    json(route, apiPath(route).endsWith('/status') ? readiness : [project, { ...project, id: 'p2', name: 'Second project' }])
  ));
  await page.route(/\/api\/projects\/p[12]\/guided-task(?:\?.*)?$/, (route) => json(route, {
    active: true, records: [], diagnostics: [], revision: 3,
  }));
});

test('expert Flow shows the saved guided plan while the canvas remains editable', async ({ page }) => {
  const savedFlow = { value: { name: 'Saved Flow', flow_atoms: [] } };
  await installProjectApi(page, savedFlow, [
    { id: 'example', label: 'Example for editing', flow: { name: 'Example draft', flow_atoms: [] } },
  ]);
  await page.route('**/api/projects/p1/guided-task?*', (route) => json(route, {
    active: true, records: [{ record_id: 'recording' }], selection: { record_id: 'recording' }, revision: 5,
  }));
  const plan = {
    plan_id: 'saved-plan', revision: 5, conditions: ['task', 'control'], contrasts: [],
    short_channel: 'omit', short_distance_mm: 8, omission_reason: 'No short channels',
    records: {}, effective_parameters: { design_matrix: { excluded_event_conditions: ['rest'] } },
  };
  let confirmed = false;
  await page.route('**/api/projects/p1/guided-task/plan', (route) => json(route, plan));
  await page.route('**/api/projects/p1/guided-task/confirmation', (route) => json(route, confirmed
    ? { status: 'current', revision: 6, confirmation: { plan } }
    : { status: 'missing', revision: 5, confirmation: null }));
  await page.goto('/projects/p1/flow');
  const banner = page.getByRole('region', { name: 'Saved guided task plan' });
  await expect(banner.getByText('Prepared guided analysis plan')).toBeVisible();
  await expect(banner.getByText(/Omit · threshold 8 mm/)).toBeVisible();
  await expect(banner.getByText('rest', { exact: true })).toBeVisible();
  await banner.getByText('Effective parameters for the saved plan').click();
  await expect(banner.getByText(/excluded_event_conditions/)).toBeVisible();
  await page.getByRole('button', { name: 'Example for editing' }).click();
  await expect(page.getByText('Example flow loaded')).toBeVisible();
  await expect(banner.getByText('Prepared guided analysis plan')).toBeVisible();
  expect(savedFlow.value.name).toBe('Saved Flow');
  confirmed = true;
  await page.route('**/api/projects/p1/guided-task?*', (route) => json(route, {
    active: true, records: [{ record_id: 'recording' }], selection: { record_id: 'recording' }, revision: 6,
  }));
  await page.reload();
  await expect(banner.getByText('Confirmed guided analysis plan')).toBeVisible();
});

test('displays the model interval, exclusions, missing segments and QC on a shared axis', async ({ page }) => {
  await page.setViewportSize({ width: 960, height: 900 });
  await page.route('**/api/projects/p1/guided-task/previews', (route) => json(route, [guidedJob('p1')]));
  await page.route('**/p1-preview/timeline?*', (route) => {
    const query = new URL(route.request().url()).searchParams;
    const start_s = Number(query.get('start_s'));
    const end_s = Number(query.get('end_s') ?? 10);
    const response = timeline('p1-recording');
    return json(route, { ...response, start_s, end_s });
  });
  await page.goto('/projects/p1/task');
  await page.getByText('Previous preview · different plan or selection', { exact: true }).click();
  const region = page.getByRole('region', { name: 'Recording timeline' });
  await expect(region.getByText('S1_D2 · GLM input · µM · Representative-pair QC pass')).toBeVisible();
  await expect(region.getByText('Modeled 2.4–2.5 s · Samples [24, 25)')).toBeVisible();
  await expect(region.getByText('Original onset 2.49 s · Duration 0 s')).toBeVisible();
  await region.getByRole('button', { name: 'Next item' }).press('ArrowRight');
  await expect(region.getByText('BIDS include flag · 3–4 s')).toBeVisible();
  await region.getByRole('button', { name: 'Next item' }).click();
  await expect(region.getByText('Acquisition gap marked in the recording · 5–6 s')).toBeVisible();
  await region.getByRole('button', { name: 'Next item' }).click();
  await expect(region.getByText('Bad segment marked in the recording · 7–7.5 s')).toBeVisible();
  await region.getByRole('button', { name: 'Zoom in' }).click();
  await expect(region.getByRole('button', { name: 'Pan earlier' })).toBeEnabled();
  await region.getByRole('button', { name: 'Reset view' }).click();
  await expect(region.getByRole('button', { name: 'Pan earlier' })).toBeDisabled();
  await expect(region.getByRole('img', { name: /HbO and HbR traces/ })).toBeVisible();
});

test('keeps late responses out of another project and hides failed or cancelled timelines', async ({ page }) => {
  let status = 'completed';
  await page.route(/\/api\/projects\/p[12]\/guided-task\/previews$/, (route) => (
    json(route, [guidedJob(apiPath(route).includes('/p1/') ? 'p1' : 'p2', status)])
  ));
  let releaseOldResponse: () => void = () => {};
  const holdOldResponse = new Promise<void>((resolve) => { releaseOldResponse = resolve; });
  const timelineRequests: string[] = [];
  await page.route('**/*-preview/timeline?*', async (route) => {
    const isFirstProject = apiPath(route).includes('/p1/');
    timelineRequests.push(isFirstProject ? 'p1' : 'p2');
    if (isFirstProject) {
      await holdOldResponse;
      await json(route, timeline('p1-recording')).catch(() => {});
    } else {
      const response = timeline('p2-recording');
      await json(route, { ...response, metadata: { ...response.metadata, channel: 'S2_D3' } });
    }
  });
  await page.goto('/projects/p1/task');
  await page.getByText('Previous preview · different plan or selection', { exact: true }).click();
  await expect.poll(() => timelineRequests.includes('p1')).toBe(true);
  await page.evaluate(() => {
    history.pushState(null, '', '/projects/p2/task');
    window.dispatchEvent(new PopStateEvent('popstate'));
  });
  await page.getByText('Previous preview · different plan or selection', { exact: true }).click();
  await expect(page.getByText('Preview completed · p2-recording')).toBeVisible();
  await expect(page.getByRole('img', { name: /HbO and HbR traces/ })).toBeVisible();
  releaseOldResponse();
  await expect(page.getByText('Preview completed · p1-recording')).toHaveCount(0);
  await expect(page.getByText(/S2_D3 · GLM input/)).toBeVisible();
  await expect(page.getByText(/S1_D2 · GLM input/)).toHaveCount(0);
  const successfulRequests = timelineRequests.length;
  status = 'failed';
  await page.reload();
  await page.getByText('Previous preview · different plan or selection', { exact: true }).click();
  await expect(page.getByText('Preview could not run.')).toBeVisible();
  await expect(page.getByRole('region', { name: 'Recording timeline' })).toHaveCount(0);
  status = 'cancelled';
  await page.reload();
  await page.getByText('Previous preview · different plan or selection', { exact: true }).click();
  await expect(page.getByText('Preview cancelled · p2-recording')).toBeVisible();
  await expect(page.getByRole('region', { name: 'Recording timeline' })).toHaveCount(0);
  expect(timelineRequests).toHaveLength(successfulRequests);
});
