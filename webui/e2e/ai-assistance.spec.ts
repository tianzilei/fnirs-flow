import { expect, test } from '@playwright/test';
import { installProjectApi, json, project } from './support/apiMocks.ts';
import { selectMenuOption } from './support/selectMenu.ts';

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('fnirs-flow-ai-selection', JSON.stringify({
    state: { settings: { mode: 'openai-compatible', provider_id: 'test', model: 'test-model' } },
    version: 0,
  })));
});

test('AI metadata mapping resolves an ambiguous group before filling the import form', async ({ page }) => {
  await installProjectApi(page, { value: { flow_id: 'flow-1', flow_atoms: [], edges: [] } });
  await page.route('**/api/projects', (route) => json(route, [{ ...project, data_root: '/study' }]));
  await page.route('**/api/projects/p1', (route) => json(route, { ...project, data_root: '/study' }));
  let imported = false;
  await page.route('**/api/projects/p1/participant-table', (route) => {
    imported = route.request().method() === 'POST';
    return json(route, {}, 404);
  });
  await page.route('**/api/projects/p1/ai/participant-mapping', (route) => {
    expect(route.request().postDataJSON()).toMatchObject({
      path: 'participants.tsv', grouping_intent: 'Group by cohort or diagnosis.',
    });
    return json(route, {
      column_map: { id_column: 'subject_id', group_column: null, label_column: 'outcome' },
      group_candidates: ['cohort', 'diagnosis'],
      explanation: 'Both headers describe possible groups.',
      questions: ['Which grouping column should this study use?'],
    });
  });

  await page.goto('/projects/p1/data');
  await page.getByRole('button', { name: 'Participants' }).click();
  await page.getByText('AI-assisted metadata import', { exact: true }).click();
  await page.getByLabel('How should participants be grouped?').fill('Group by cohort or diagnosis.');
  await expect(page.getByRole('button', { name: 'Suggest column mapping' })).toBeDisabled();
  await page.getByRole('checkbox', { name: /Share column names/ }).check();
  await page.getByRole('button', { name: 'Suggest column mapping' }).click();
  await expect(page.getByText('Which grouping column should this study use?')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Use ID and label only' })).toBeDisabled();
  await selectMenuOption(page, page.getByRole('combobox', { name: 'Choose a grouping column' }), 'cohort');
  await expect(page.getByLabel('ID column', { exact: true })).toHaveValue('participant_id');
  await page.getByRole('button', { name: 'Use suggested mapping' }).click();
  await expect(page.getByLabel('ID column', { exact: true })).toHaveValue('subject_id');
  await expect(page.getByLabel('Group column')).toHaveValue('cohort');
  expect(imported).toBe(false);
});

test('AI Atom advice previews parameter changes and applies only after confirmation', async ({ page }) => {
  const flowState = {
    value: {
      flow_id: 'flow-1',
      flow_atoms: [{
        id: 'filter-1', template_id: 'bandpass_filter', atom_type: 'filtering', operation: 'bandpass',
        category: 'preprocessing', position: { x: 100, y: 100 }, config: { l_freq: 0.01, h_freq: 0.2 },
      }],
      edges: [],
    },
  };
  await installProjectApi(page, flowState);
  // Enum choices and defaults change which fields are eligible for advice.
  // Hold the catalog until the inspector has opened.
  let releaseCatalog!: () => void;
  const catalog = new Promise<void>(resolve => { releaseCatalog = resolve; });
  await page.route(/\/api\/atom-templates\?include_legacy=true$/, async route => {
    await catalog;
    await route.fallback();
  });
  await page.route('**/api/projects/p1/ai/atom-parameters', (route) => {
    expect(route.request().postDataJSON()).toMatchObject({
      template_id: 'bandpass_filter', current_values: { l_freq: 0.01, h_freq: 0.2 }, sampling_rate_hz: 10,
    });
    return json(route, {
      parameters: { h_freq: 0.12 }, explanation: 'Use the proposed upper cutoff.', questions: [], warnings: [],
    });
  });

  await page.goto('/projects/p1/flow');
  try {
    await page.getByRole('button', { name: /preprocessing bandpass/ }).click();
    await expect(page.getByRole('button', { name: 'Close inspector' })).toBeVisible();
    await expect(page.getByText('AI parameter suggestions', { exact: true })).toHaveCount(0);
  } finally {
    releaseCatalog();
  }
  await page.getByText('AI parameter suggestions', { exact: true }).click();
  const disclosure = page.getByText('Requesting suggestions sends');
  await expect(disclosure).toBeVisible();
  await expect(disclosure).toContainText('eligible parameter values');
  await expect(disclosure).toContainText('any sampling rate you enter to test');
  await page.getByLabel('Measured sampling rate in Hz').fill('10');
  await page.getByRole('button', { name: 'Suggest parameters' }).click();
  await expect(page.getByText('Use the proposed upper cutoff.')).toBeVisible();
  await expect(page.locator('.webui-ai-result del')).toHaveText('0.2');
  expect(flowState.value.flow_atoms[0].config.h_freq).toBe(0.2);
  await page.getByRole('button', { name: 'Apply parameter changes' }).click();
  await expect(page.getByText('Parameters updated in the Flow editor.')).toBeVisible();
  expect(flowState.value.flow_atoms[0].config.h_freq).toBe(0.2);
  await page.getByRole('button', { name: 'Save', exact: true }).click();
  await expect(page.getByText('Flow saved')).toBeVisible();
  expect(flowState.value.flow_atoms[0].config.h_freq).toBe(0.12);
});
