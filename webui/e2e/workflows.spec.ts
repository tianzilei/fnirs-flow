import { expect, test } from '@playwright/test';
import { selectMenuOption } from './support/selectMenu.ts';
import {
  apiPath,
  completedExecutionResult,
  eventStream,
  installProjectApi,
  json,
  project,
  readiness,
} from './support/apiMocks.ts';

test('project creation accepts a typed local data folder path', async ({ page }) => {
  let createdBody: Record<string, unknown> | null = null;
  await page.route(/^https?:\/\/[^/]+\/api\//, async (route) => {
    const request = route.request();
    const path = apiPath(route);
    if (path === '/api/projects' && request.method() === 'GET') return json(route, []);
    if (path === '/api/local-folders') {
      const folder = new URL(request.url()).searchParams.get('path');
      return folder === 'E:/data/bids-nirs-tapping'
        ? json(route, { current: folder, folders: [] })
        : json(route, { detail: folder === '/private/folder' ? 'The server cannot read this folder.' : 'Folder does not exist or is not a directory' }, 422);
    }
    if (path === '/api/projects' && request.method() === 'POST') {
      createdBody = request.postDataJSON();
      return json(route, {
        ...project,
        id: 'typed-data-root',
        name: String(createdBody?.name || ''),
        description: String(createdBody?.description || ''),
        data_root: String(createdBody?.data_root || ''),
      });
    }
    if (path === '/api/projects/typed-data-root' && request.method() === 'GET') {
      return json(route, { ...project, id: 'typed-data-root', data_root: String(createdBody?.data_root || '') });
    }
    if (path === '/api/projects/typed-data-root/flow') return json(route, { flow_id: 'flow-typed', nodes: [], edges: [] });
    if (path === '/api/projects/typed-data-root/status') return json(route, readiness);
    if (path === '/api/projects/typed-data-root/import-status') {
      return json(route, { imported: false, read_only: false, quarantined_atoms: [] });
    }
    if (path === '/api/projects/typed-data-root/attempts' || path === '/api/projects/typed-data-root/version-history') {
      return json(route, []);
    }
    if (path === '/api/projects/typed-data-root/progress') {
      return eventStream(route);
    }
    if (path === '/api/atom-templates') return json(route, []);
    return json(route, {});
  });

  await page.goto('/projects');
  await page.getByRole('button', { name: '+ New Project' }).click();
  const dataFolder = page.getByLabel('Data folder path');
  const create = page.getByRole('button', { name: 'Create', exact: true });
  await dataFolder.fill('/missing/folder');
  await expect(page.getByRole('alert')).toHaveText('Folder does not exist or is not a directory');
  await expect(create).toBeDisabled();
  await dataFolder.fill('/private/folder');
  await expect(page.getByRole('alert')).toHaveText('The server cannot read this folder.');
  await expect(create).toBeDisabled();
  expect(createdBody).toBeNull();
  await page.getByPlaceholder('Project name').fill('Typed Root Project');
  await dataFolder.fill('E:/data/bids-nirs-tapping');
  await expect(page.getByText('Data folder ready')).toBeVisible();
  await dataFolder.fill('   ');
  await expect(create).toBeDisabled();
  await dataFolder.fill('E:/data/bids-nirs-tapping');
  await create.click();

  await expect(page).toHaveURL(/\/projects\/typed-data-root\/flow$/);
  expect(createdBody?.data_root).toBe('E:/data/bids-nirs-tapping');
});

test('parameter edits persist across save and browser refresh', async ({ page }) => {
  const flowState = {
    value: {
      flow_id: 'flow-1',
      nodes: [
        {
          id: 'filter-1',
          atom_type: 'filtering',
          operation: 'filtering',
          category: 'preprocessing',
          position: { x: 100, y: 100 },
          config: { high_pass: 0.01, method: 'fir | iir' },
          parameter_specs: { high_pass: { minimum: 0, maximum: 0.5 } },
        },
      ],
      edges: [],
    },
  };
  await installProjectApi(page, flowState);
  await page.goto('/projects/p1/flow');

  await page.getByText('filtering', { exact: true }).click();
  await page.getByRole('button', { name: /Parameters/ }).click();
  const highPassRow = page.locator('.param-row').filter({ hasText: 'high_pass' });
  await expect(highPassRow.getByText('Range:')).toBeVisible();
  const methodRow = page.locator('.param-row').filter({ hasText: 'method' });
  await expect(methodRow.getByRole('combobox')).toBeVisible();
  await methodRow.getByRole('combobox').click();
  await page.getByRole('option', { name: 'iir', exact: true }).click();
  const input = highPassRow.locator('input');
  await input.fill('0.02');
  const canvasBounds = await page.locator('.canvas-layout').boundingBox();
  await page.getByRole('button', { name: 'Save' }).click();
  await expect(page.locator('.flow-toolbar').getByText('Flow saved')).toBeVisible();
  expect(await page.locator('.canvas-layout').boundingBox()).toEqual(canvasBounds);
  expect(((flowState.value.flow_atoms as Array<Record<string, unknown>>)[0].config as Record<string, unknown>).high_pass).toBe(0.02);
  expect(((flowState.value.flow_atoms as Array<Record<string, unknown>>)[0].config as Record<string, unknown>).method).toBe('iir');

  await page.reload();
  await page.getByText('filtering', { exact: true }).click();
  await page.getByRole('button', { name: /Parameters/ }).click();
  await expect(page.locator('.param-row').filter({ hasText: 'high_pass' }).locator('input')).toHaveValue('0.02');
});

test('example flow replaces the current canvas instead of appending atoms', async ({ page }) => {
  const flowState = {
    value: {
      flow_id: 'flow-1',
      nodes: [
        {
          id: 'existing-filter',
          atom_type: 'filtering',
          operation: 'filtering',
          category: 'preprocessing',
          position: { x: 100, y: 100 },
          config: { high_pass: 0.01 },
        },
      ],
      edges: [],
    },
  };
  await installProjectApi(page, flowState, [
    {
      id: 'blank_template',
      label: 'Blank Template',
      flow: {
        schema_version: '0.3.0',
        flow_id: 'blank-template',
        nodes: [],
        flow_atoms: [],
        edges: [],
        metadata: { checklist: {} },
      },
    },
  ]);
  await page.goto('/projects/p1/flow');

  await expect(page.getByText('filtering', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Blank Template' }).click();
  await expect(page.getByText('filtering', { exact: true })).toHaveCount(0);
  await expect(page.getByText('0 atoms')).toBeVisible();
});

test('selected canvas node can be deleted with keyboard', async ({ page }) => {
  const flowState = {
    value: {
      flow_id: 'flow-1',
      nodes: [
        {
          id: 'loader-1',
          atom_type: 'load_snirf',
          operation: 'load_snirf',
          category: 'data',
          position: { x: 0, y: 0 },
          output_ports: [{ name: 'raw', schema: 'RawNIRS' }],
        },
        {
          id: 'filter-1',
          atom_type: 'filtering',
          operation: 'filtering',
          category: 'preprocessing',
          position: { x: 180, y: 0 },
          input_ports: [{ name: 'raw', schema: 'RawNIRS' }],
          output_ports: [{ name: 'filtered', schema: 'RawNIRS' }],
        },
      ],
      edges: [{ id: 'edge-1', source: 'loader-1', target: 'filter-1' }],
    },
  };
  await installProjectApi(page, flowState);
  await page.goto('/projects/p1/flow?node=filter-1');

  await expect(page.locator('.canvas-status-pill')).toContainText('2 atoms');
  await expect(page.locator('.canvas-status-pill')).toContainText('1 links');
  await expect(page.locator('.inspection-panel')).toBeVisible();

  await page.keyboard.press('Delete');

  await expect(page.getByText('filtering', { exact: true })).toHaveCount(0);
  await expect(page.locator('.canvas-status-pill')).toContainText('1 atoms');
  await expect(page.locator('.canvas-status-pill')).toContainText('0 links');

  await page.getByRole('button', { name: 'Save' }).click();
  await expect(page.getByText('Flow saved')).toBeVisible();
  expect((flowState.value.flow_atoms as Array<Record<string, unknown>>).map((node) => node.id)).toEqual(['loader-1']);
  expect(flowState.value.edges).toEqual([]);
});

test('imported package can be relinked, trusted, and forked', async ({ page }) => {
  let imported = false;
  let quarantined = ['custom-glm'];
  let relinked = false;
  let forkFlowRequests = 0;
  await page.route(/^https?:\/\/[^/]+\/api\//, async (route) => {
    const request = route.request();
    const path = apiPath(route);
    if (path === '/api/projects' && request.method() === 'GET') return json(route, [project]);
    if (path === '/api/atom-templates') return json(route, []);
    if (path === '/api/projects/p1/flow') return json(route, { flow_id: 'flow-1', nodes: [], edges: [] });
    if (path === '/api/projects/fork-1' && request.method() === 'GET') return json(route, {
      ...project,
      id: 'fork-1',
      name: 'Editable Copy',
      flow_id: 'fork-flow-1',
    });
    if (path === '/api/projects/fork-1/flow') {
      forkFlowRequests += 1;
      return json(route, { flow_id: 'fork-flow-1', nodes: [], edges: [] });
    }
    if (path === '/api/projects/fork-1/status') return json(route, { ...readiness, read_only: false });
    if (path === '/api/projects/fork-1/import-status') {
      return json(route, { imported: false, read_only: false, quarantined_atoms: [] });
    }
    if (path === '/api/projects/fork-1/attempts') return json(route, []);
    if (path === '/api/projects/fork-1/progress') {
      return eventStream(route);
    }
    if (path === '/api/projects/p1/status') return json(route, { ...readiness, read_only: imported });
    if (path === '/api/projects/p1/attempts') return json(route, []);
    if (path === '/api/projects/p1/progress') {
      return eventStream(route);
    }
    if (path === '/api/projects/p1/import-package' && request.method() === 'POST') {
      imported = true;
      return json(route, { status: 'imported' });
    }
    if (path === '/api/projects/p1/import-status') {
      return json(route, {
        imported,
        read_only: imported,
        quarantined_atoms: quarantined,
        relinked,
        data_root: relinked ? '/data/example-dataset' : '',
      });
    }
    if (path === '/api/projects/p1/relink-data' && request.method() === 'POST') {
      relinked = true;
      return json(route, { status: 'relinked', data_root: '/data/example-dataset' });
    }
    if (path === '/api/projects/p1/trust-atom/custom-glm' && request.method() === 'POST') {
      quarantined = [];
      return json(route, { status: 'trusted' });
    }
    if (path === '/api/projects/p1/fork' && request.method() === 'POST') {
      return json(route, { fork_project_id: 'fork-1' });
    }
    return json(route, {});
  });

  await page.goto('/projects/p1/import');
  const guide = page.getByRole('region', { name: 'How to Import' }).getByRole('list');
  await expect(guide.getByRole('listitem')).toHaveCount(3);
  expect(await guide.evaluate((list) => parseFloat(getComputedStyle(list).paddingInlineStart))).toBeGreaterThan(20);
  await page.getByLabel('Package Path').fill('/packages/analysis.fnirsflow.zip');
  await page.locator('.import-form').filter({ has: page.getByLabel('Package Path') })
    .getByRole('button', { name: 'Import' }).click();
  await expect(page.getByText('Read-Only Package')).toBeVisible();

  await page.getByLabel('Data Root').fill('/data/example-dataset');
  await page.getByRole('button', { name: 'Relink' }).click();
  await expect(page.getByText('Linked to /data/example-dataset')).toBeVisible();

  await page.locator('.quarantine-item').getByRole('button', { name: 'Trust' }).click();
  await expect(page.locator('.quarantine-item')).toHaveCount(0);

  await page.getByRole('button', { name: 'Fork to Editable Copy' }).click();
  await expect(page).toHaveURL(/\/projects\/fork-1\/flow$/);
  await expect.poll(() => forkFlowRequests).toBeGreaterThan(0);
});

test('compile summary keeps execution layer details collapsed until requested', async ({ page }) => {
  await installProjectApi(page, { value: { flow_id: 'flow-1', nodes: [], edges: [] } });
  await page.route('**/api/projects/p1/compile', (route) => json(route, {
    flow_id: 'flow-1', revision: 3, steps: 12, layers: 10,
    dag_layers: Array.from({ length: 10 }, (_, index) => [
      { id: `compiled-atom-${index + 1}`, operation: 'build_design_matrix', atom_type: 'design' },
    ]),
    output_files: ['plan.json'],
  }));
  await page.goto('/projects/p1/compile');
  const dag = page.getByRole('region', { name: 'Execution DAG' });
  await expect(dag.getByText('10 layers')).toBeVisible();
  await expect(dag.getByText('12 steps')).toBeVisible();
  await expect(dag.getByText('Layer 10', { exact: true })).toBeHidden();
  await dag.locator('summary').first().press('Enter');
  await expect(dag.getByText('Layer 10', { exact: true })).toBeVisible();
  await expect(dag.getByText('compiled-atom-10', { exact: true })).toBeHidden();
  await dag.getByText('Layer 10', { exact: true }).click();
  await expect(dag.getByText('compiled-atom-10', { exact: true })).toBeVisible();
  await expect(dag.getByText('compiled-atom-1', { exact: true })).toBeHidden();
});

test('run monitor reaches the last recording and expanded atom details', async ({ page }) => {
  await page.setViewportSize({ width: 900, height: 680 });
  await installProjectApi(page, { value: { flow_id: 'flow-1', nodes: [], edges: [] } });
  const runs = Array.from({ length: 40 }, (_, index) => ({
    ...completedExecutionResult.runs[0],
    run_id: `recording-${index + 1}`,
  }));
  await page.route('**/api/projects/p1/attempts', (route) => json(route, [{
    attempt_id: 'attempt-1', project_id: 'p1', status: 'completed',
    result: { ...completedExecutionResult, total_runs: runs.length, successful: runs.length, runs },
  }]));
  await page.goto('/projects/p1/runs');
  const monitor = page.locator('.run-monitor');
  const last = page.getByText('recording-40', { exact: true });
  await expect(page.getByText('recording-1', { exact: true })).toBeInViewport();
  await page.getByText('recording-1', { exact: true }).hover();
  await expect.poll(async () => {
    await page.mouse.wheel(0, 600);
    return monitor.evaluate((node) => node.scrollTop);
  }).toBeGreaterThan(100);
  await monitor.press('End');
  await expect(last).toBeInViewport();
  const expand = page.getByRole('button', { name: 'Show atom details for recording-40' });
  await expand.press('Enter');
  await monitor.press('End');
  await expect(page.getByRole('button', { name: 'Copy portable URI' })).toBeInViewport();
  await monitor.press('Home');
  await expect(page.getByRole('heading', { name: 'Run Monitor' })).toBeInViewport();
});

test('run monitor page actions work under toast overlay and atom rows expand', async ({ page }) => {
  let dryRunRequests = 0;
  let executeRequests = 0;
  await page.route(/^https?:\/\/[^/]+\/api\//, async (route) => {
    const request = route.request();
    const path = apiPath(route);
    if (path === '/api/projects' && request.method() === 'GET') return json(route, [project]);
    if (path === '/api/projects/p1/flow' && request.method() === 'GET') {
      return json(route, { flow_id: 'flow-1', nodes: [], edges: [] });
    }
    if (path === '/api/projects/p1/status') return json(route, readiness);
    if (path === '/api/projects/p1/import-status') {
      return json(route, { imported: false, read_only: false, quarantined_atoms: [] });
    }
    if (path === '/api/projects/p1/attempts') return json(route, []);
    if (path === '/api/projects/p1/progress') {
      return eventStream(route);
    }
    if (path === '/api/projects/p1/validate' && request.method() === 'POST') {
      return json(route, { is_valid: true, errors: [], warnings: [], risks: [] });
    }
    if (path === '/api/projects/p1/dry-run' && request.method() === 'POST') {
      dryRunRequests += 1;
      return json(route, {
        total_runs: 1,
        status: 'ok',
        summary: {},
        planned_runs: [{
          run_id: 'sub-01_task-tapping_run-01',
          status: 'planned',
          subject: 'sub-01',
          session: '',
          run: '01',
          started_at: '',
          completed_at: '',
        }],
      });
    }
    if (path === '/api/projects/p1/execute' && request.method() === 'POST') {
      executeRequests += 1;
      return json(route, {
        attempt_id: 'attempt-1',
        project_id: 'p1',
        status: 'completed',
        created_at: '2026-07-18T10:00:00Z',
        started_at: '2026-07-18T10:00:00Z',
        completed_at: '2026-07-18T10:01:00Z',
        recovery_count: 0,
        cancel_requested: false,
        result: completedExecutionResult,
      }, 202);
    }
    return json(route, {});
  });

  await page.goto('/projects/p1/runs');
  await page.getByRole('button', { name: 'Validate flow' }).click();
  await expect(page.getByText('Validation passed')).toBeVisible();
  await page.getByRole('button', { name: 'Dry run project' }).click();

  await expect.poll(() => dryRunRequests).toBe(1);
  await expect(page.getByText('sub-01_task-tapping_run-01')).toBeVisible();
  await expect(page.locator('.status-chip.planned')).toBeVisible();

  await page.getByRole('button', { name: 'Execute project' }).click();
  await expect.poll(() => executeRequests).toBe(1);
  await expect(page.getByText('Execution Summary')).toBeVisible();
  await expect(page.getByText('sub-01_task-tapping')).toBeVisible();

  await page.getByRole('button', { name: 'Show atom details for sub-01_task-tapping' }).click();
  await expect(page.locator('.atom-results-row')).toBeVisible();
  await expect(page.locator('.atom-result-card').filter({ hasText: 'channel_output' })).toBeVisible();
});

test('results tabs show their selected backend result panes', async ({ page }) => {
  await page.route(/^https?:\/\/[^/]+\/api\//, async (route) => {
    const request = route.request();
    const path = apiPath(route);
    if (path === '/api/projects' && request.method() === 'GET') return json(route, [project]);
    if (path === '/api/projects/p1/flow' && request.method() === 'GET') return json(route, { flow_id: 'flow-1', nodes: [], edges: [] });
    if (path === '/api/projects/p1/status') return json(route, { ...readiness, executed: true });
    if (['/api/atom-templates', '/api/flow-checklists', '/api/empty-marker-specs'].includes(path)) return json(route, []);
    if (path === '/api/example-flows') return json(route, [{ id: 'next-plan', label: 'Load a different plan' }]);
    if (path === '/api/example-flows/next-plan') return json(route, { flow_id: 'next-plan', flow_atoms: [], edges: [] });
    if (path === '/api/projects/p1/import-status') return json(route, { imported: false, read_only: false, quarantined_atoms: [] });
    if (path === '/api/projects/p1/attempts') {
      await new Promise((resolve) => setTimeout(resolve, 600));
      return json(route, [{
        attempt_id: 'attempt-1',
        project_id: 'p1',
        status: 'completed',
        created_at: '2026-07-18T10:00:00Z',
        started_at: '2026-07-18T10:00:00Z',
        completed_at: '2026-07-18T10:01:00Z',
        recovery_count: 0,
        cancel_requested: false,
        result: completedExecutionResult,
      }]);
    }
    if (path === '/api/projects/p1/progress') {
      return eventStream(route);
    }
    if (path === '/api/projects/p1/results/qc') {
      return json(route, {
        kind: 'qc',
        file_count: 1,
        files: [{ path: 'qc.json', data: { summaries: [{ metric: 'sci', value: 0.98 }] } }],
        figures: [{
          path: 'qc.svg',
          svg: '<svg xmlns="http://www.w3.org/2000/svg" OnLoad="window.__svgXss=1"><text ONCLICK="window.__svgXss=2">safe figure</text></svg>',
        }],
      });
    }
    if (path === '/api/projects/p1/results/channel') {
      return json(route, { kind: 'channel', file_count: 1, files: [{ path: 'channel.json', data: [{ channel: 'channel_0', beta: 1.2 }] }], figures: [] });
    }
    if (path === '/api/projects/p1/results/roi') {
      return json(route, { kind: 'roi', file_count: 0, files: [], figures: [] });
    }
    if (path === '/api/projects/p1/results/group') {
      return json(route, { kind: 'group', file_count: 1, files: [{ path: 'group.json', data: { summaries: [{ id_column: 'participant_id', group_column: 'sex' }] } }], figures: [] });
    }
    return json(route, {});
  });

  await page.goto('/projects/p1/results');
  await expect(page.getByRole('status').filter({ hasText: 'Loading saved runs' })).toBeVisible();
  await expect(page.getByText('No execution results yet', { exact: false })).toHaveCount(0);
  await expect(page.getByText('No artifacts generated yet.')).toHaveCount(0);
  await expect(page.getByText('Atom derivative locations')).toBeVisible();

  await page.getByRole('tab', { name: 'QC Results' }).click();
  await expect(page.getByRole('heading', { name: 'QC Results' })).toBeVisible();
  await expect(page.getByText('sci')).toBeVisible();
  await expect(page.getByText('safe figure')).toBeVisible();
  await expect(page.locator('.result-svg-frame [onload], .result-svg-frame [onclick]')).toHaveCount(0);
  expect(await page.evaluate(() => (window as Window & { __svgXss?: number }).__svgXss)).toBeUndefined();
  await expect(page.getByText('Atom derivative locations')).toHaveCount(0);

  await page.getByRole('tab', { name: 'QC Results' }).press('ArrowRight');
  await expect(page.getByRole('tab', { name: 'Channel' })).toHaveAttribute('aria-selected', 'true');

  await page.getByRole('tab', { name: 'ROI' }).click();
  await expect(page.getByRole('heading', { name: 'ROI Results' })).toBeVisible();
  await expect(page.getByText('No ROI results were saved for this run. ROI summaries require a channel-to-ROI mapping in the analysis plan.')).toBeVisible();
  await expect(page.getByRole('link', { name: 'Open Flow', exact: true })).toHaveAttribute('href', '/projects/p1/flow');

  await page.getByRole('tab', { name: 'Channel' }).click();
  await expect(page.getByRole('heading', { name: 'Channel Results' })).toBeVisible();
  await expect(page.getByText('channel_0')).toBeVisible();

  await page.getByRole('tab', { name: 'Group' }).click();
  await expect(page.getByRole('heading', { name: 'Group Summary' })).toBeVisible();
  await expect(page.getByText('participant_id')).toBeVisible();
  await expect(page.getByText('sex', { exact: true })).toBeVisible();

  await page.getByRole('button', { name: 'Navigate to Flow' }).click();
  await page.getByRole('button', { name: 'Load a different plan' }).click();
  await expect(page.getByText('Example flow loaded')).toBeVisible();
  await page.getByRole('button', { name: 'Navigate to Results' }).click();
  await expect(page.getByText('Execution attempt · attempt-1')).toBeVisible();
  await expect(page.getByText('Atom derivative locations')).toBeVisible();
  await page.getByRole('button', { name: 'Navigate to Runs' }).click();
  await expect(page.getByText('Attempt attempt-1 · completed')).toBeVisible();
  await page.reload();
  await expect(page.getByRole('status').filter({ hasText: 'Loading saved runs' })).toBeVisible();
  await expect(page.getByText('No runs yet.', { exact: true })).toHaveCount(0);
  await expect(page.getByText('Attempt attempt-1 · completed')).toBeVisible();
});

test('long results remain scrollable with a wheel and keyboard', async ({ page }) => {
  await page.setViewportSize({ width: 900, height: 680 });
  await installProjectApi(page, { value: { flow_id: 'flow-1', nodes: [], edges: [] } });
  await page.route('**/api/projects/p1/attempts', (route) => json(route, [{
    attempt_id: 'attempt-1',
    project_id: 'p1',
    status: 'completed',
    result: completedExecutionResult,
  }]));
  await page.route('**/api/projects/p1/results/channel**', (route) => json(route, {
    kind: 'channel',
    file_count: 1,
    files: [{
      path: 'channel-results.json',
      data: Array.from({ length: 120 }, (_, index) => ({
        channel: `channel_${index + 1}`,
        condition: 'Tapping',
        chromophore: 'HbO',
        beta: 0.12,
        standard_error: 0.01,
        statistic: 2.5,
        p_value: 0.01,
        correction: 'FDR',
        adjusted_p: 0.03,
        included: true,
      })),
    }],
    figures: [],
  }));

  await page.goto('/projects/p1/results');
  await page.getByRole('tab', { name: 'Channel' }).click();
  const panel = page.getByRole('tabpanel', { name: 'Channel' });
  const first = panel.getByText('channel_1', { exact: true });
  const last = panel.getByText('channel_100', { exact: true });
  const workspace = page.locator('.results-workspace');
  await expect(panel.getByText('Showing rows 1–100 of 120', { exact: false })).toBeVisible();
  await expect(first).toBeInViewport();
  await expect(last).not.toBeInViewport();

  const tableScroll = panel.getByRole('region', { name: 'Channel Results table' });
  const headingGeometry = () => tableScroll.evaluate((tableRegion) => {
    const toolbar = tableRegion.closest('.results-tabs')!.querySelector('.results-toolbar')!;
    const heading = tableRegion.querySelector('thead th:nth-child(5)')!.getBoundingClientRect();
    const cell = tableRegion.querySelector('tbody td:nth-child(5)')!.getBoundingClientRect();
    return {
      gap: Math.abs(heading.top - toolbar.getBoundingClientRect().bottom),
      alignment: Math.abs(heading.left - cell.left),
      headingX: heading.left,
    };
  });
  const initialHeading = await headingGeometry();
  expect(initialHeading.gap).toBeGreaterThan(1);
  await first.hover();
  await page.mouse.wheel(0, 420);
  await expect.poll(async () => (await headingGeometry()).gap).toBeLessThanOrEqual(1);
  await tableScroll.evaluate((element) => element.focus({ preventScroll: true }));
  await page.keyboard.press('ArrowRight');
  await expect.poll(async () => (await headingGeometry()).headingX).toBeLessThan(initialHeading.headingX);
  expect((await headingGeometry()).alignment).toBeLessThanOrEqual(1);
  expect((await headingGeometry()).gap).toBeLessThanOrEqual(1);
  await expect(panel.getByRole('columnheader')).toHaveCount(11);
  await page.keyboard.press('ArrowLeft');
  await expect.poll(() => tableScroll.evaluate((element) => element.scrollLeft)).toBe(0);

  await expect.poll(async () => {
    await page.mouse.wheel(0, 600);
    return workspace.evaluate((element) => element.scrollHeight - element.clientHeight - element.scrollTop);
  }, { intervals: [200] }).toBeLessThanOrEqual(2);
  await expect(last).toBeInViewport();
  const toolbarGap = () => page.locator('.results-toolbar').evaluate((toolbar) =>
    Math.abs(toolbar.getBoundingClientRect().top - toolbar.closest('.results-workspace')!.getBoundingClientRect().top));
  await expect.poll(toolbarGap).toBeLessThanOrEqual(1);
  const exportRun = page.getByRole('link', { name: 'Export this run' });
  await expect(exportRun).toBeInViewport();
  await expect(exportRun).toHaveAttribute('href', '/projects/p1/package?run_id=attempt-1');

  await panel.focus();
  await page.keyboard.press('Home');
  await expect.poll(() => workspace.evaluate((element) => element.scrollTop)).toBeLessThanOrEqual(1);
  await expect(first).toBeInViewport();
  await page.keyboard.press('End');
  await expect(last).toBeInViewport();

  expect(await tableScroll.evaluate((element) => element.scrollWidth > element.clientWidth)).toBe(true);
  await tableScroll.focus();
  await page.keyboard.press('ArrowRight');
  await expect.poll(() => tableScroll.evaluate((element) => element.scrollLeft)).toBeGreaterThan(0);
  expect(await workspace.evaluate((element) => element.scrollWidth)).toBe(await workspace.evaluate((element) => element.clientWidth));

  await expect(panel.getByRole('navigation', { name: 'Channel Results pages above table' })).toBeVisible();
  const pagination = panel.getByRole('navigation', { name: 'Channel Results pages', exact: true });
  await pagination.getByRole('button', { name: 'Next page' }).click();
  await expect(panel.getByRole('heading', { name: 'Channel Results' })).toBeFocused();
  await expect(panel.getByText('Showing rows 101–120 of 120', { exact: false })).toBeVisible();
  await expect(last).toHaveCount(0);
  await expect(panel.getByText('channel_120', { exact: true })).toBeAttached();
  await expect(pagination.getByRole('button', { name: 'Next page' })).toBeDisabled();

  await page.route('**/api/projects/p1/results/qc**', (route) => json(route, {
    kind: 'qc',
    file_count: 0,
    files: [],
    figures: ['recording-1.svg', 'recording-2.svg', 'recording-3.svg'].map((path) => ({
      path,
      svg: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 400"><rect width="600" height="400" fill="#2563eb"/></svg>',
    })),
  }));
  await page.getByRole('tab', { name: 'QC Results' }).click();
  const figurePanel = page.getByRole('tabpanel', { name: 'QC Results' });
  const firstFigure = figurePanel.getByText('recording-1.svg');
  const lastFigure = figurePanel.getByText('recording-3.svg');
  await expect(firstFigure).toBeInViewport();
  await expect(lastFigure).not.toBeInViewport();
  await figurePanel.focus();
  await page.keyboard.press('PageDown');
  await expect(firstFigure).not.toBeInViewport();
  await page.keyboard.press('End');
  await expect.poll(() => workspace.evaluate((element) => element.scrollHeight - element.clientHeight - element.scrollTop)).toBeLessThanOrEqual(2);
  await expect(figurePanel.locator('figure').last()).toBeInViewport();
  await expect.poll(toolbarGap).toBeLessThanOrEqual(1);
});

test('export package success shows the generated package path', async ({ page }) => {
  const nestedFile = `derivatives/${'long-recording-name-'.repeat(9)}results.json`;
  const downloadUrl = '/api/projects/p1/export-package/download?file=project%2Frevision-00000003%2Freproducibility_package%2Fp1.fnirsflow.zip';
  await page.route(/^https?:\/\/[^/]+\/api\//, async (route) => {
    const request = route.request();
    const path = apiPath(route);
    if (path === '/api/projects' && request.method() === 'GET') return json(route, [project]);
    if (path === '/api/projects/p1/flow' && request.method() === 'GET') return json(route, { flow_id: 'flow-1', nodes: [], edges: [] });
    if (path === '/api/projects/p1/status') return json(route, readiness);
    if (path === '/api/projects/p1/import-status') return json(route, { imported: false, read_only: false, quarantined_atoms: [] });
    if (path === '/api/projects/p1/attempts') return json(route, []);
    if (path === '/api/projects/p1/progress') return eventStream(route);
    if (path === '/api/package-profiles') {
      return json(route, [{
        profile_id: 'reproducibility_package',
        name: 'Reproducibility Package',
        description: 'Full package',
        include_patterns: ['plan.json', ...Array.from({ length: 7 }, (_, index) => `artifact-${index}.json`), nestedFile],
      }]);
    }
    if (path === '/api/projects/p1/export-package' && request.method() === 'POST') {
      return json(route, {
        package_path: '/tmp/p1.fnirsflow.zip',
        download_url: downloadUrl,
        size_bytes: 11264,
        profile: 'reproducibility_package',
        contents: ['plan.json', 'flow.json'],
      });
    }
    return json(route, {});
  });

  await page.goto('/projects/p1/package');
  await expect(page.getByRole('button', { name: 'Reproducibility Package' })).toHaveAttribute('aria-pressed', 'true');
  const expected = page.getByRole('region', { name: 'File patterns' });
  const excluded = page.getByRole('region', { name: 'Excluded files' });
  await expect(expected.getByText('plan.json', { exact: true })).toBeVisible();
  await expect(excluded.getByText('Raw data files')).toBeVisible();
  const excludedList = excluded.getByRole('list');
  expect(await excludedList.evaluate((list) => parseFloat(getComputedStyle(list).paddingInlineStart))).toBeGreaterThan(20);
  await expect(expected.getByText(nestedFile, { exact: true })).toBeHidden();
  await expected.getByText('Show 1 more pattern', { exact: true }).click();
  await expect(expected.getByText(nestedFile, { exact: true })).toBeVisible();
  expect(await expected.evaluate((panel) => panel.scrollWidth <= panel.clientWidth)).toBe(true);
  await page.getByRole('button', { name: 'Create ZIP' }).click();
  const receipt = page.getByRole('region', { name: 'Exported package', exact: true });
  await expect(receipt.getByRole('status').filter({ hasText: 'Package exported successfully!' })).toBeVisible();
  await expect(receipt.getByRole('button', { name: 'Copy package path' })).toBeVisible();
  await expect(page.getByText('/tmp/p1.fnirsflow.zip')).toBeVisible();
  await expect(page.getByText('11 KB')).toBeVisible();
  await expect(page.getByRole('link', { name: 'Download ZIP' })).toHaveAttribute('href', downloadUrl);
  await expect(page.getByRole('region', { name: 'Exported files' }).getByText('flow.json', { exact: true })).toBeVisible();
});

test('project history manages design branches and bundle recovery together', async ({ page }) => {
  let currentRevision = 3;
  let restoreRequests = 0;
  let branchName = 'main';
  let revisionLabel: string | null = null;
  const savedAt = '2026-07-14T08:00:00Z';
  const head = {
    commit_id: 'aaaaaaaa', message: 'Preprocessing design', parents: ['bbbbbbbb'],
    author: { display_name: 'Researcher' }, created_at: savedAt,
  };

  await page.route(/^https?:\/\/[^/]+\/api\//, async (route) => {
    const request = route.request();
    const path = apiPath(route);
    if (path === '/api/projects' && request.method() === 'GET') {
      return json(route, [{ ...project, revision: currentRevision }]);
    }
    if (path === '/api/projects/p1') return json(route, { ...project, revision: currentRevision });
    if (path === '/api/projects/p1/history') {
      return json(route, currentRevision === 5 ? { head: null, branches: [], dirty: false } : {
        head, dirty: false, branches: [{ name: branchName, is_current: true, commit_id: head.commit_id }],
      });
    }
    if (path === '/api/projects/p1/history/commits') {
      expect(new URL(request.url()).searchParams.get('branch')).toBe(branchName);
      return json(route, [head]);
    }
    if (path === '/api/projects/p1/history/branches' && request.method() === 'PATCH') {
      expect(request.postDataJSON()).toEqual({ name: 'main', new_name: 'feature/short-channel' });
      branchName = 'feature/short-channel';
      currentRevision = 4;
      return json(route, { name: branchName, is_current: true, commit_id: head.commit_id });
    }
    if (path === '/api/projects/p1/version-history' && request.method() === 'GET') {
      const reasons = ['flow_saved', 'design_branch_renamed', 'restored_revision_2'];
      return json(route, [
        ...reasons.slice(0, currentRevision - 2).map((reason, index) => ({
          revision: index + 3, saved_at: savedAt, reason, current: currentRevision === index + 3, path: '',
        })),
        { revision: 2, saved_at: savedAt, reason: 'flow_saved', current: false, path: '', label: revisionLabel },
      ].reverse());
    }
    if (path === '/api/projects/p1/version-history/2/label' && request.method() === 'PUT') {
      revisionLabel = request.postDataJSON().label;
      return json(route, { revision: 2, label: revisionLabel });
    }
    if (path === '/api/projects/p1/bundle/restore/2' && request.method() === 'POST') {
      restoreRequests += 1;
      currentRevision = 5;
      return json(route, { ...project, revision: currentRevision });
    }
    return json(route, {});
  });

  await page.goto('/projects');
  await page.getByRole('button', { name: /Browser Project/ }).click();
  await expect(page.getByRole('heading', { name: 'Project History' })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Design History' })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Bundle Recovery' })).toBeVisible();
  await expect(page.getByRole('list', { name: 'Commits on main' })).toContainText('Preprocessing design');
  await page.getByRole('button', { name: 'Rename branch main' }).click();
  await page.getByRole('textbox', { name: 'New branch name' }).fill('feature/short-channel');
  await page.getByRole('button', { name: 'Save name' }).click();
  await expect(page.getByRole('list', { name: 'Commits on feature/short-channel' })).toContainText('Preprocessing design');
  await expect(page.getByText('Verified .fnirsflow bundle · revision 4')).toBeVisible();

  const bundle = page.getByRole('list', { name: 'Bundle revisions' });
  const revisionTwo = bundle.locator(':scope > li').filter({ has: page.getByRole('button', { name: 'Restore revision 2' }) });
  await page.getByRole('button', { name: 'Descendants of revision 2' }).click();
  await expect(bundle.getByText('Revision 4', { exact: true })).toBeHidden();
  await page.getByRole('button', { name: 'Descendants of revision 2' }).click();
  await expect(revisionTwo.getByText('Revision 4', { exact: true })).toBeVisible();

  await page.getByRole('button', { name: 'Rename revision 2' }).click();
  await page.getByRole('textbox', { name: 'Revision name' }).fill('Preprocessing baseline');
  await page.getByRole('button', { name: 'Save name' }).click();
  await expect(revisionTwo.getByText('Preprocessing baseline')).toBeVisible();

  const restore = page.getByRole('button', { name: 'Restore revision 2' });
  await restore.click();
  await expect(page.getByRole('alertdialog', { name: 'Restore revision 2' })).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('alertdialog', { name: 'Restore revision 2' })).toHaveCount(0);
  await expect(restore).toBeFocused();
  await restore.click();
  expect(restoreRequests).toBe(0);

  await page.getByRole('button', { name: 'Confirm restore' }).click();
  await expect(page.getByText('Revision 2 restored as revision 5.')).toBeVisible();
  await expect(revisionTwo.getByText('Restored from revision 2')).toBeVisible();
  await expect(revisionTwo.getByText('Preprocessing baseline')).toBeVisible();
  await expect(page.getByText('Design history not initialized')).toBeVisible();
  await expect(page.getByText('Verified .fnirsflow bundle · revision 5')).toBeVisible();
  await expect.poll(() => restoreRequests).toBe(1);
});

test('AI draft review isolates, validates, confirms, and discards candidates', async ({ page }) => {
  const originalFlow = {
    flow_id: 'flow-1',
    nodes: [{
      id: 'filter-1', atom_type: 'filtering', operation: 'filtering', category: 'preprocessing',
      position: { x: 100, y: 100 }, config: { high_pass: 0.01 },
    }],
    edges: [],
  };
  const draftFlow = {
    flow_id: 'draft-task-1234',
    name: 'Browser Project AI Draft',
    description: 'Candidate task flow requiring human review.',
    nodes: [
      { id: 'n_optical_density', type: 'optical_density', category: 'preprocessing', position: { x: 100, y: 100 }, ports: [] },
      { id: 'n_design_matrix', type: 'design_matrix', category: 'design', position: { x: 300, y: 100 }, ports: [] },
    ],
    edges: [],
    metadata: {
      ai_generation: {
        generated_by: 'generative_ai', model: 'api_template', created_at: '2026-07-15T00:00:00Z',
        input_summary: 'Scenario: task, format: snirf', assumptions: ['Data format: snirf', 'Scenario: Task GLM'],
        requires_user_confirmation: ['filtering: confirm parameters', 'design_matrix: confirm parameters'],
        confirmed_parameters: [], confirmed_by: '', confirmed_at: '', not_used_for_execution: true,
      },
    },
  };
  const flowState: { value: Record<string, unknown> } = { value: originalFlow };
  let pendingDraft: typeof draftFlow | null = null;
  let confirmationBody: Record<string, unknown> | null = null;

  await page.route(/^https?:\/\/[^/]+\/api\//, async (route) => {
    const request = route.request();
    const path = apiPath(route);
    if (path === '/api/projects' && request.method() === 'GET') return json(route, [project]);
    if (path === '/api/atom-templates') return json(route, []);
    if (path === '/api/projects/p1/flow' && request.method() === 'GET') return json(route, flowState.value);
    if (path === '/api/projects/p1/status') return json(route, readiness);
    if (path === '/api/projects/p1/import-status') return json(route, { imported: false, read_only: false, quarantined_atoms: [] });
    if (path === '/api/projects/p1/attempts') return json(route, []);
    if (path === '/api/projects/p1/progress') return eventStream(route);
    if (path === '/api/projects/p1/ai/draft' && request.method() === 'GET') {
      return pendingDraft ? json(route, { status: 'draft_exists', draft: pendingDraft }) : json(route, { detail: 'No pending draft' }, 404);
    }
    if (path === '/api/projects/p1/ai/draft-flow' && request.method() === 'POST') {
      pendingDraft = structuredClone(draftFlow);
      return json(route, { status: 'draft_pending', flow_id: pendingDraft.flow_id });
    }
    if (path === '/api/projects/p1/ai/validate-draft' && request.method() === 'POST') {
      return json(route, {
        status: 'draft_validated', flow_id: draftFlow.flow_id, valid: true, errors: [], warnings: [],
        risks: [{
          risk_id: 'ai-confirm', code: 'AI_CONFIRMATION_REQUIRED', severity: 'fatal', domain: 'reproducibility',
          message: 'High-impact parameters require confirmation.', suggested_action: 'Review every item.',
        }],
        readiness: { status: 'Blocked', checks: [] },
      });
    }
    if (path === '/api/projects/p1/ai/confirm-draft' && request.method() === 'POST') {
      confirmationBody = request.postDataJSON();
      if (pendingDraft) {
        pendingDraft.metadata.ai_generation.confirmed_parameters = confirmationBody?.confirmed_parameters as string[];
        pendingDraft.metadata.ai_generation.confirmed_by = String(confirmationBody?.confirmed_by);
        flowState.value = pendingDraft;
        pendingDraft = null;
      }
      return json(route, { status: 'draft_confirmed', flow_id: draftFlow.flow_id, confirmed_count: 2 });
    }
    if (path === '/api/projects/p1/ai/draft' && request.method() === 'DELETE') {
      pendingDraft = null;
      return json(route, { status: 'draft_discarded' });
    }
    return json(route, {});
  });

  await page.goto('/projects/p1/flow');
  await page.getByRole('button', { name: 'AI Draft' }).click();
  await expect(page.getByRole('heading', { name: 'AI Draft Review' })).toBeVisible();
  await page.getByRole('button', { name: 'Generate draft' }).click();
  await expect(page.getByText('Candidate saved for review.')).toBeVisible();
  await expect(page.getByText('Candidate summary')).toBeVisible();
  expect(flowState.value.flow_id).toBe('flow-1');
  await page.getByRole('button', { name: 'Preview draft graph' }).click();
  await expect(page.getByText('Candidate preview · read only')).toBeVisible();
  expect(flowState.value.flow_id).toBe('flow-1');
  await page.getByRole('button', { name: 'Show current Flow' }).click();

  await page.getByRole('button', { name: 'Validate draft' }).click();
  await expect(page.getByText('AI_CONFIRMATION_REQUIRED')).toBeVisible();
  await expect(page.getByRole('status').filter({ hasText: 'Review required' })).toBeVisible();
  await page.getByRole('button', { name: 'Review draft', exact: true }).click();
  await expect(page.getByText('Diff from current flow')).toBeVisible();
  await page.getByRole('button', { name: 'Go to confirmations' }).click();
  await expect(page.getByRole('heading', { name: 'Human confirmations' })).toBeFocused();
  await expect(page.getByRole('heading', { name: 'Diff from current flow' })).toHaveCount(0);
  const confirmations = page.locator('.confirmation-item input[type="checkbox"]');
  await expect(confirmations).toHaveCount(2);
  await page.getByRole('button', { name: 'Next unchecked' }).click();
  await expect(confirmations.nth(0)).toBeFocused();
  await expect(confirmations.nth(0)).toBeInViewport();
  await confirmations.nth(0).check();
  await confirmations.nth(1).check();
  await page.getByLabel('Reviewer').fill('reviewer@example.org');
  await page.getByRole('button', { name: 'Apply reviewed draft' }).click();
  await expect(page.getByRole('alertdialog', { name: 'Apply AI draft' })).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('alertdialog', { name: 'Apply AI draft' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Apply reviewed draft' })).toBeFocused();
  await page.getByRole('button', { name: 'Apply reviewed draft' }).click();
  await page.getByRole('button', { name: 'Confirm apply' }).click();
  await expect(page.getByText('AI draft applied', { exact: true })).toBeVisible();
  expect(flowState.value.flow_id).toBe(draftFlow.flow_id);
  expect(confirmationBody?.confirmed_by).toBe('reviewer@example.org');
  expect(confirmationBody?.draft_id).toBe(draftFlow.flow_id);

  await page.getByRole('button', { name: 'Generate draft' }).click();
  await page.getByRole('button', { name: 'Discard' }).click();
  await expect(page.getByRole('alertdialog', { name: 'Discard AI draft' })).toBeVisible();
  await page.getByRole('button', { name: 'Confirm discard' }).click();
  await expect(page.getByText('Pending AI draft discarded. The current flow was not changed.')).toBeVisible();
  expect(pendingDraft).toBeNull();
  expect(flowState.value.flow_id).toBe(draftFlow.flow_id);
});

test('flow checklist recommends, builds, skips, persists, and links validation risks', async ({ page }) => {
  const taskGlmChecklist = {
    scenario_id: 'task_glm',
    label: 'Task GLM',
    description: 'Guided task GLM flow.',
    version: 'e2e',
    steps: [
      {
        slot_id: 'data_input',
        label: 'Data input',
        required: true,
        recommended_template_ids: ['dataset_discovery'],
        recommended_atom_types: ['dataset_discovery'],
        default_template_id: 'dataset_discovery',
        alternative_template_ids: [],
        input_requirements: [],
        depends_on: [],
        allow_empty_marker: false,
        category: 'data',
        guidance: 'Discover files.',
      },
      {
        slot_id: 'read_run',
        label: 'Read run',
        required: true,
        recommended_template_ids: ['read_run'],
        recommended_atom_types: ['read_run'],
        default_template_id: 'read_run',
        alternative_template_ids: [],
        input_requirements: ['DataManifest'],
        depends_on: ['data_input'],
        allow_empty_marker: false,
        category: 'data',
        guidance: 'Read runs.',
      },
      {
        slot_id: 'quality_control',
        label: 'Quality control',
        required: false,
        recommended_template_ids: ['qc_metrics', 'sci_check'],
        recommended_atom_types: ['signal_qc'],
        default_template_id: 'qc_metrics',
        alternative_template_ids: ['sci_check'],
        input_requirements: ['RawData'],
        depends_on: ['read_run'],
        allow_empty_marker: false,
        category: 'validation',
        guidance: 'Review quality.',
      },
      {
        slot_id: 'filtering',
        label: 'Filtering',
        required: false,
        recommended_template_ids: ['bandpass_filter'],
        recommended_atom_types: ['filter'],
        default_template_id: 'bandpass_filter',
        alternative_template_ids: [],
        input_requirements: ['RawData'],
        depends_on: ['read_run'],
        allow_empty_marker: true,
        category: 'preprocessing',
        guidance: 'Filter or mark as reviewed empty processing.',
      },
    ],
  };
  const mlChecklist = {
    ...taskGlmChecklist,
    scenario_id: 'ml_classification',
    label: 'ML Classification',
    description: 'Guided ML flow.',
    steps: [{
      ...taskGlmChecklist.steps[0],
      slot_id: 'model',
      label: 'Model',
      recommended_template_ids: ['ml_model'],
      recommended_atom_types: ['ml_classification'],
      default_template_id: 'ml_model',
      guidance: 'Train model.',
    }],
  };
  const summaries = [
    { scenario_id: 'task_glm', label: 'Task GLM', description: 'Guided task GLM flow.', version: 'e2e', step_count: 4 },
    { scenario_id: 'ml_classification', label: 'ML Classification', description: 'Guided ML flow.', version: 'e2e', step_count: 1 },
  ];
  const templates = [
    {
      id: 'dataset_discovery',
      atom_type: 'dataset_discovery',
      display_name: 'Dataset discovery',
      category: 'data',
      operation: 'dataset_discovery',
      description: 'Discover data',
      input_ports: [],
      output_ports: [{ name: 'manifest', schema: 'DataManifest', required: true }],
      evidence_refs: [],
    },
    {
      id: 'read_run',
      atom_type: 'read_run',
      display_name: 'Read run',
      category: 'data',
      operation: 'read_run',
      description: 'Read run',
      input_ports: [{ name: 'manifest', schema: 'DataManifest', required: true }],
      output_ports: [{ name: 'raw', schema: 'RawData', required: true }],
      evidence_refs: [],
    },
    {
      id: 'qc_metrics',
      atom_type: 'signal_qc',
      display_name: 'QC metrics',
      category: 'validation',
      operation: 'qc_metrics',
      description: 'QC',
      input_ports: [{ name: 'raw', schema: 'RawData', required: true }],
      output_ports: [{ name: 'qc', schema: 'QCReport', required: true }],
      evidence_refs: [],
    },
    {
      id: 'sci_check',
      atom_type: 'signal_qc',
      display_name: 'SCI check',
      category: 'validation',
      operation: 'sci_check',
      description: 'SCI',
      input_ports: [{ name: 'raw', schema: 'RawData', required: true }],
      output_ports: [{ name: 'sci', schema: 'FloatArray', required: true }],
      evidence_refs: [],
    },
    {
      id: 'ml_model',
      atom_type: 'ml_classification',
      display_name: 'ML model',
      category: 'analysis',
      operation: 'ml_model',
      description: 'ML',
      input_ports: [],
      output_ports: [],
      evidence_refs: [],
    },
  ];
  const emptySpecs = [{
    category: 'preprocessing',
    input_schema: 'RawData',
    output_schema: 'RawData',
    label: 'Empty preprocessing',
    atom_id: 'empty_preprocessing',
    template_id: 'empty_preprocessing',
  }];
  const flowState = {
    value: {
      flow_id: 'flow-1',
      nodes: [{
        id: 'model-1',
        atom_type: 'ml_classification',
        template_id: 'ml_model',
        operation: 'ml_model',
        category: 'analysis',
        position: { x: 50, y: 50 },
        ports: [],
      }],
      edges: [],
      metadata: {},
    } as Record<string, unknown>,
  };

  await page.route(/^https?:\/\/[^/]+\/api\//, async (route) => {
    const request = route.request();
    const path = apiPath(route);
    if (path === '/api/projects' && request.method() === 'GET') return json(route, [project]);
    if (path === '/api/projects/p1/flow' && request.method() === 'GET') return json(route, flowState.value);
    if (path === '/api/projects/p1/flow' && request.method() === 'PUT') {
      flowState.value = request.postDataJSON().flow;
      return json(route, { status: 'updated' });
    }
    if (path === '/api/projects/p1/status') return json(route, readiness);
    if (path === '/api/projects/p1/import-status') return json(route, { imported: false, read_only: false, quarantined_atoms: [] });
    if (path === '/api/projects/p1/attempts') return json(route, []);
    if (path === '/api/projects/p1/progress') return eventStream(route);
    if (path === '/api/atom-templates') return json(route, templates);
    if (path === '/api/empty-marker-specs') return json(route, emptySpecs);
    if (path === '/api/flow-checklists') return json(route, summaries);
    if (path === '/api/flow-checklists/task_glm') return json(route, taskGlmChecklist);
    if (path === '/api/flow-checklists/ml_classification') return json(route, mlChecklist);
    if (path === '/api/projects/p1/validate' && request.method() === 'POST') {
      return json(route, {
        is_valid: true,
        errors: [],
        warnings: [],
        risks: [{
          risk_id: 'checklist-empty-task_glm-filtering',
          code: 'CHECKLIST_STEP_EMPTY_MARKER',
          severity: 'low',
          domain: 'design',
          affected_object: 'checklist:filtering',
          message: "Checklist step 'Filtering' is marked as empty/no-op",
          suggested_action: 'Replace with real processing when available',
        }],
      });
    }
    return json(route, {});
  });

  await page.goto('/projects/p1/flow');
  await expect(page.getByLabel('Scenario')).toHaveText('ML Classification');
  await page.locator('.checklist-step').filter({ hasText: 'Model' }).click();
  await expect(page.locator('.atom-item.checklist-recommended')).toContainText('ML model');
  await expect(page.locator('.atom-item').filter({ hasText: 'ML model' })).toContainText('Best fit');
  await expect(page.getByLabel('Checklist progress')).toContainText('100%');

  await page.getByRole('button', { name: 'Save' }).click();
  await expect(page.getByText('Flow saved')).toBeVisible();
  expect((flowState.value.metadata as Record<string, any>).checklist.scenario_id).toBe('ml_classification');
  expect((flowState.value.metadata as Record<string, any>).checklist.recommendation_source).toBe('flow_atoms');

  await selectMenuOption(page, page.getByRole('combobox', { name: 'Scenario', exact: true }), 'task_glm');
  await expect(page.getByLabel('Checklist progress')).toContainText('0%');
  await expect(page.locator('.checklist-next-action')).toContainText('Next: Add Data input');
  await expect(page.locator('.checklist-step.priority')).toContainText('Data input');
  await page.locator('.checklist-step').filter({ hasText: 'Quality control' }).click();
  await expect(page.locator('.atom-item').filter({ hasText: 'QC metrics' })).toContainText('Best fit');
  await expect(page.locator('.atom-item').filter({ hasText: 'QC metrics' })).toContainText('Default for this step');
  await expect(page.locator('.atom-item').filter({ hasText: 'SCI check' })).toContainText('Recommended');
  await expect(page.locator('.atom-item').filter({ hasText: 'SCI check' })).toContainText('Matches this processing slot');
  await selectMenuOption(page, page.getByRole('combobox', { name: 'Quality control template', exact: true }), 'sci_check');
  await page.getByRole('button', { name: 'Add missing' }).click();
  await expect(page.locator('.checklist-preview')).toContainText('Add 3 atoms');
  await page.locator('.checklist-preview').getByRole('button', { name: 'Apply' }).click();
  await expect(page.getByRole('status').filter({ hasText: 'Connected 2 links' })).toBeVisible();
  await page.getByRole('button', { name: 'Add missing' }).click();
  await expect(page.locator('.checklist-preview')).toContainText('No new atoms are needed');
  await page.locator('.checklist-preview').getByRole('button', { name: 'Cancel' }).click();
  await selectMenuOption(page, page.getByRole('combobox', { name: 'Filtering skip reason', exact: true }), 'method_not_needed');
  await page.locator('.checklist-step').filter({ hasText: 'Filtering' }).getByRole('button', { name: 'Skip' }).click();
  await page.getByRole('button', { name: 'Save' }).click();
  await expect(page.getByText('Flow saved')).toBeVisible();

  const savedFlow = flowState.value as Record<string, any>;
  expect(savedFlow.metadata.checklist.scenario_id).toBe('task_glm');
  expect(savedFlow.metadata.checklist.choices.quality_control.template_id).toBe('sci_check');
  expect(savedFlow.metadata.checklist.choices.filtering.skipped).toBe(true);
  expect(savedFlow.metadata.checklist.choices.filtering.skip_reason).toBe('method_not_needed');
  expect(savedFlow.metadata.order_policy.allow_empty_edges).toBe(true);
  const emptyAtom = savedFlow.flow_atoms.find((node: Record<string, unknown>) => node.id === 'empty_preprocessing');
  expect(emptyAtom).toBeTruthy();
  expect(emptyAtom.metadata.skip_reason).toBe('method_not_needed');
  expect(savedFlow.edges.some((edge: Record<string, unknown>) => edge.source === 'dataset_discovery_2' && edge.target === 'read_run_3')).toBe(true);
  expect(savedFlow.edges.some((edge: Record<string, unknown>) => edge.source === 'read_run_3' && edge.target === 'sci_check_4')).toBe(true);

  await page.getByRole('button', { name: 'Validate' }).click();
  await expect(page.getByText('CHECKLIST_STEP_EMPTY_MARKER')).toBeVisible();
  await page.getByText("Checklist step 'Filtering' is marked as empty/no-op").click();
  await expect(page.locator('.checklist-step.selected')).toContainText('Filtering');

  const downloadPromise = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Report' }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toBe('task_glm_checklist_report.json');

  await page.getByRole('button', { name: 'Empty risk' }).click();
  await expect(page.getByRole('dialog', { name: 'Disable Empty risk' })).toContainText('Remove 1 empty atom');
  await page.getByRole('dialog', { name: 'Disable Empty risk' }).getByRole('button', { name: 'Apply' }).click();
  await page.getByRole('button', { name: 'Save' }).click();
  await expect(page.getByText('Flow saved')).toBeVisible();
  expect((flowState.value as Record<string, any>).metadata.order_policy.allow_empty_edges).toBe(false);
  expect((flowState.value as Record<string, any>).metadata.checklist.choices.filtering.skipped).toBeUndefined();
  expect((flowState.value as Record<string, any>).flow_atoms.some((node: Record<string, unknown>) => node.id === 'empty_preprocessing')).toBe(false);
});
