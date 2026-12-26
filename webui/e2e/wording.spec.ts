import { expect, test } from '@playwright/test';
import { installProjectApi, json } from './support/apiMocks.ts';

const flow = (id: string) => ({ flow_id: id, flow_atoms: [], edges: [] });

test('a slow project lookup cannot discard a Data workspace selection', async ({ page }) => {
  await installProjectApi(page, { value: flow('saved') });
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  await page.route('**/api/projects', async route => {
    await pending;
    await route.fallback();
  });
  try {
    await page.goto('/projects/p1/data');
    await expect(page.getByText('Opening project…', { exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: /Participants/ })).toHaveCount(0);
  } finally {
    release();
  }
  const participants = page.getByRole('button', { name: /Participants/ });
  await participants.click();
  await expect(participants).toHaveAttribute('aria-current', 'step');
});

test('Runs asks before trusting an atom and explains why execution is disabled', async ({ page }) => {
  await installProjectApi(page, { value: flow('saved') });
  let requests = 0;
  await page.route('**/api/projects/p1/import-status', (route) => json(route, {
    imported: true, read_only: true, quarantined_atoms: requests ? [] : ['training'],
  }));
  await page.route('**/api/projects/p1/trust-atom/training', (route) => {
    expect(route.request().method()).toBe('POST');
    requests++;
    return json(route, { status: 'trusted' });
  });
  await page.goto('/projects/p1/runs');
  const runs = page.locator('.run-monitor');
  const trigger = runs.getByRole('button', { name: 'Review trust for training' });
  await expect(trigger).toBeVisible();
  await expect(runs.getByRole('button', { name: 'Run analysis', exact: true })).toBeDisabled();
  await expect(runs).toContainText('Review quarantined atoms');
  await trigger.click();
  const dialog = page.getByRole('dialog', { name: 'Allow “training” to run in “Browser Project”?' });
  await expect(dialog).toContainText('allows it to run');
  await page.keyboard.press('Escape');
  await expect(trigger).toBeFocused();
  expect(requests).toBe(0);
  await trigger.click();
  await dialog.getByRole('button', { name: 'Confirm trust' }).click();
  await expect(trigger).toHaveCount(0);
  expect(requests).toBe(1);
});

test('a fatal adapter risk blocks validation without an AI label or a missing node link', async ({ page }) => {
  await installProjectApi(page, { value: flow('saved') });
  await page.route('**/api/projects/p1/validate', (route) => json(route, {
    is_valid: false, errors: [], warnings: [],
    risks: [{ severity: 'fatal', domain: 'adapter', message: 'Adapter failed for training', affected_object: 'edge:1' }],
  }));
  await page.goto('/projects/p1/checks');
  await page.getByRole('button', { name: 'Run validation' }).click();
  const notification = page.locator('.flow-toolbar').getByRole('status');
  await expect(notification).toContainText('Validation blocked');
  await expect(notification).toContainText('1 fatal risk');
  await expect(page.getByText('1 issue needs attention')).toBeVisible();
  await expect(page.getByText('Adapter compatibility')).toBeVisible();
  await expect(page.locator('.validation-results')).not.toContainText('AI Review');
  await expect(page.getByRole('button', { name: 'Open node' })).toHaveCount(0);
});

test('cancelling example replacement leaves the draft unsaved across pages', async ({ page }) => {
  const saved = { value: flow('saved') };
  await installProjectApi(page, saved, [
    { id: 'one', label: 'First plan', flow: flow('example1') },
    { id: 'two', label: 'Second plan', flow: flow('example2') },
  ]);
  await page.route('**/api/flow-checklists', (route) => json(route, []));
  await page.route('**/api/empty-marker-specs', (route) => json(route, []));
  await page.route('**/api/projects/p1/ai/draft', (route) => json(route, {}, 404));
  let replacements = 0;
  await page.route('**/api/example-flows/two', (route) => {
    replacements++;
    return json(route, flow('example2'));
  });
  await page.goto('/projects/p1/flow');
  await page.getByRole('button', { name: 'Load First plan' }).click();
  await expect(page.getByRole('button', { name: 'Save and validate Flow' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Save and compile Flow' })).toBeVisible();
  await page.getByRole('button', { name: 'Load Second plan…' }).click();
  const dialog = page.getByRole('dialog', { name: 'Replace the current draft with “Second plan”?' });
  await expect(dialog.getByRole('button', { name: 'Download draft' })).toBeVisible();
  await dialog.getByRole('button', { name: 'Cancel' }).click();
  await page.getByRole('button', { name: 'Navigate to Compile' }).click();
  await expect(page.locator('.readiness-checklist')).toContainText('Unsaved changes');
  await expect(page.locator('.readiness-checklist')).not.toContainText('Current Flow saved');
  expect(replacements).toBe(0);
  expect(saved.value.flow_id).toBe('saved');
});

test('participant readiness directs a zero match to review IDs', async ({ page }) => {
  await installProjectApi(page, { value: flow('saved') });
  await page.route('**/api/projects/p1/participant-table', (route) => json(route, {
    columns: [{ name: 'id', unique_count: 1, missing_count: 0, type: 'string' }],
    rows: 1, preview_rows: [{ id: 'sub-01' }], manifest: { size_bytes: 17 }, column_role_map: { id_column: 'id' },
    validation_report: {
      errors: [], warnings: [],
      join_preview: { join_policy: 'by_subject', matched_subjects: [], unmatched_results: ['sub-02'],
        excluded_subjects: [], duplicate_ids: [], metadata_without_data: ['sub-01'] },
    },
  }));
  await page.goto('/projects/p1/data');
  await page.getByRole('button', { name: /Participants/ }).click();
  await page.getByLabel('Table path', { exact: true }).fill('participants.tsv');
  await page.getByRole('button', { name: 'Import table' }).click();
  await expect(page.getByText('Matched participants', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: /Ready/ }).click();
  await expect(page.getByText('No participants matched')).toBeVisible();
  await page.getByRole('button', { name: 'Review matches' }).click();
  await expect(page.getByText('Matched participants', { exact: true })).toBeVisible();
});

test('System distinguishes a server error from an unreachable service', async ({ page }) => {
  await installProjectApi(page, { value: flow('saved') });
  await page.route('**/api/health', (route) => json(route, {}, 503));
  await page.route('**/api/backends', (route) => json(route, {}, 503));
  await page.goto('/system');
  await expect(page.getByText('API responded')).toBeVisible();
  await expect(page.getByText(/server returned an error \(503\)/)).toBeVisible();
  await expect(page.getByText(/Could not load the execution backends/)).toBeVisible();
  await page.route('**/api/health', (route) => route.abort());
  await page.reload();
  await expect(page.getByText('No connection', { exact: true })).toBeVisible();
  await expect(page.getByText(/Cannot reach the server/)).toBeVisible();
});

test('Guide separates excluded labels from conditions in the saved model', async ({ page }) => {
  await installProjectApi(page, { value: flow('saved') });
  await page.route('**/api/projects/p1/guided-task?*', (route) => json(route, {
    active: true, diagnostics: [], revision: 3, record_id: 'rec1', records: [{ record_id: 'rec1' }],
    selection: { record_id: 'rec1', positive: 'tap', negative: 'control', short_channel: 'apply' },
    raw_event_counts: { tap: 1, control: 1, rest: 4 }, event_counts: { tap: 1, control: 1 },
    excluded_conditions: { rest: 'excluded' }, short_channels: 1, short_distance_mm: 8,
  }));
  await page.route('**/api/projects/p1/guided-task/previews', (route) => json(route, []));
  await page.route('**/api/projects/p1/guided-task/confirmation', (route) => json(route, { revision: 3 }));
  await page.route('**/api/projects/p1/guided-task/plan', (route) => json(route, {
    plan_id: 'saved', revision: 3, conditions: ['tap', 'control'], contrasts: [],
    preview_record_id: 'rec1', formal_record_ids: ['rec1'], records: { rec1: { excluded_conditions: { rest: 'policy' } } },
    effective_parameters: { design_matrix: { excluded_event_conditions: ['rest'] } },
  }));
  await page.goto('/projects/p1/task');
  await expect(page.getByText('tap, control', { exact: true })).toBeVisible();
  await expect(page.getByText('Excluded conditions: rest', { exact: true })).toBeVisible();
  await expect(page.getByText('Full analysis includes 1 recording.')).toBeVisible();
  await expect(page.getByText('1 wavelength-specific channel below 8 mm.')).toBeVisible();
  await page.getByLabel('Condition of interest', { exact: true }).click();
  await expect(page.getByRole('option', { name: 'tap (1 event)' })).toBeVisible();
  await expect(page.getByRole('option', { name: /rest/ })).toHaveCount(0);
});

test('Export distinguishes a project run from a guided batch and preserves both IDs', async ({ page }) => {
  await installProjectApi(page, { value: flow('saved') });
  const run = (id: string, scope: string, count: number) => ({
    attempt_id: id, submission_scope: scope, status: 'completed', completed_at: '2026-09-12T12:15:00Z',
    result: { total_runs: count, successful: count, failed: 0, failure_ids: [], runs: [] },
  });
  await page.route('**/api/package-profiles', (route) => json(route, []));
  await page.route('**/api/projects/p1/attempts', (route) => json(route, [
    run('project-123', 'project', 1), run('guided-456', 'formal:preview', 2),
  ]));
  await page.goto('/projects/p1/package');
  const scope = page.getByRole('combobox', { name: 'Export scope' });
  await scope.click();
  const project = page.getByRole('option', { name: /Project run · .+ · 1 recording · project-123/ });
  await expect(page.getByRole('option', { name: /Guided analysis · .+ · 2 recordings · guided-456/ })).toBeVisible();
  await project.click();
  await expect(scope).toContainText('Project run');
  await expect(page.getByText('Run ID project-123', { exact: true })).toBeVisible();
});

test('stale saved plans leave discovery and task repair available', async ({ page }) => {
  await installProjectApi(page, { value: flow('saved') });
  await page.route('**/api/projects/p1/guided-task?*', route => json(route, {
    active: true, diagnostics: [], revision: 3, record_id: 'rec1', records: [{ record_id: 'rec1' }],
    selection: { record_id: 'rec1', positive: 'tap', negative: 'control', short_channel: 'apply' },
    raw_event_counts: { tap: 1, control: 1 }, event_counts: { tap: 1, control: 1 },
    excluded_conditions: {}, short_channels: 1, short_distance_mm: 8,
  }));
  await page.route('**/api/projects/p1/guided-task/previews', route => json(route, []));
  await page.route('**/api/projects/p1/guided-task/confirmation', route => json(route, { revision: 3 }));
  await page.route('**/api/projects/p1/guided-task/plan', route => json(route, {
    detail: { code: 'TASK_CONFIRMATION_STALE', message: 'Changed inputs' },
  }, 409));
  await page.goto('/projects/p1/task');
  await expect(page.getByText(/The saved plan is out of date/)).toBeVisible();
  await expect(page.getByRole('button', { name: 'Find recordings', exact: true })).toBeEnabled();
  await expect(page.getByRole('button', { name: 'Save and check task' })).toBeEnabled();
});
