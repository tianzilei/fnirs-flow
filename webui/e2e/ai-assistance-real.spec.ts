import { once } from 'node:events';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { join } from 'node:path';
import { expect } from '@playwright/test';
import { test } from './support/localApi.ts';
import AxeBuilder from '@axe-core/playwright';

const origin = `http://127.0.0.1:${process.env.FNIRS_PLAYWRIGHT_BACKEND_PORT ?? '8000'}`;

test.use({
  baseURL: async ({}, use, info) => {
    const servers = JSON.parse(process.env.FNIRS_PLAYWRIGHT_PROVIDER_SERVERS ?? '{}');
    await use(servers[info.project.name] ?? origin);
  },
});

test('packaged AI Assist connects to a local provider, preserves a draft on failure and applies a reviewed change', async ({ page, localApi }) => {
  test.skip(process.env.FNIRS_AI_PROVIDER_E2E !== '1', 'Set FNIRS_AI_PROVIDER_E2E=1 to run against the packaged WebUI.');
  test.setTimeout(80000);
  const token = 'loopback-test-key';
  const model = 'loopback-test-model';
  const state = await mkdtemp(join(process.env.FNIRS_PLAYWRIGHT_STATE_DIR!, 'provider-data-'));
  await writeFile(join(state, 'participants.tsv'), 'subject_id\tcohort\nsub-01\tfixture-only-group\n');
  const calls: Array<{ auth: string | undefined; path: string | undefined; model: string; input: string }> = [];
  const provider = createServer(async (request, response) => {
    const chunks: Buffer[] = [];
    for await (const chunk of request) chunks.push(chunk);
    const body = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    const input = body.messages.at(-1).content as string;
    calls.push({ auth: request.headers.authorization, path: request.url, model: body.model, input });
    if (request.method !== 'POST' || request.url !== '/v1/chat/completions'
        || request.headers.authorization !== `Bearer ${token}` || body.model !== model) {
      response.writeHead(401).end();
      return;
    }
    let content = 'OK';
    if (input !== 'Reply with OK.') {
      const context = JSON.parse(input);
      if (context.grouping_intent) {
        content = JSON.stringify({
          column_map: { id_column: 'subject_id', group_column: 'cohort', label_column: null },
          explanation: 'Use the cohort header.', questions: [],
        });
      } else if (context.sampling_rate_hz) {
        content = JSON.stringify({
          parameters: { h_freq: 0.12 }, explanation: 'Use the lower upper cutoff.', questions: [],
        });
      } else if (context.research_intent === 'Malformed response') {
        content = 'Invalid completion';
      } else {
        content = JSON.stringify({
          overrides: {
            n_filtering: { fir_design: 'firwin2' },
            n_bad_channel_detection: { snr_threshold: 2.5 },
            n_beer_lambert_law: { ppf: 5.5 },
            n_short_channel_regression: { short_channel_threshold: 0.02 },
          },
          assumptions: [], review_items: [],
        });
      }
    }
    response.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify({
      choices: [{ message: { content } }], usage: { total_tokens: 17 },
    }));
  });
  provider.listen(0, '127.0.0.1');
  await once(provider, 'listening');
  const address = provider.address();
  expect(address).not.toBeNull();
  if (address === null || typeof address === 'string') throw new Error('The provider did not bind a TCP port.');

  try {
    const projectResponse = await localApi.post('/api/projects', { data: { name: 'Local provider review', data_root: state } });
    expect(projectResponse.ok()).toBe(true);
    const { id } = await projectResponse.json();
    const project = `/projects/${id}`;
    const draftUrl = `/api${project}/ai/draft`;
    await page.goto(`${project}/flow`);
    await page.getByRole('button', { name: 'AI Settings', exact: true }).click();
    const settings = page.getByRole('dialog', { name: 'AI Settings' });
    const oldCatalog = await (await localApi.get('/api/ai/provider')).json();
    const stageProvider = async () => {
      const chooseFile = page.waitForEvent('filechooser');
      await settings.getByRole('button', { name: 'Choose JSON' }).click();
      await (await chooseFile).setFiles({
        name: 'providers.json', mimeType: 'application/json',
        buffer: Buffer.from(JSON.stringify({ providers: [{
          id: 'loopback', endpoint: `http://127.0.0.1:${address.port}/v1`, api_key: token, models: [model],
        }] })),
      });
      await expect(settings.getByText('Ready to save providers.json')).toBeVisible();
    };
    await stageProvider();
    await expect(settings.getByRole('button', { name: 'Test endpoint' })).toBeDisabled();
    await settings.getByRole('button', { name: 'Cancel' }).click();
    expect(await (await localApi.get('/api/ai/provider')).json()).toEqual(oldCatalog);
    await page.getByRole('button', { name: 'AI Settings', exact: true }).click();
    await stageProvider();
    await settings.getByRole('button', { name: 'Save settings' }).click();
    await page.getByRole('button', { name: 'AI Settings', exact: true }).click();
    await settings.getByRole('button', { name: 'Test endpoint' }).click();
    await expect(settings.getByRole('status').filter({ hasText: 'Endpoint connected' })).toContainText(model);
    await settings.getByRole('button', { name: 'Save settings' }).click();
    await page.getByRole('button', { name: 'AI Assist', exact: true }).click();
    const panel = page.getByRole('complementary', { name: 'AI Draft Review' });
    await panel.getByLabel('Planned conditions').fill('Left, Control');
    await panel.getByRole('button', { name: 'Generate draft', exact: true }).click();
    await expect(panel.getByText('Draft saved for review.')).toBeVisible();
    const draftAccessibility = await new AxeBuilder({ page }).include('.ai-draft-panel')
      .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']).analyze();
    expect(draftAccessibility.violations).toEqual([]);
    const { draft } = await (await localApi.get(draftUrl)).json();
    expect(draft.metadata.ai_generation.settings).toMatchObject({
      provider_id: 'loopback', provider_status: 'connected', usage: { total_tokens: 17 },
    });
    expect(draft.flow_atoms.find((atom: { id: string }) => atom.id === 'n_filtering').config.fir_design).toBe('firwin2');

    await panel.getByRole('button', { name: /^1 Generate$/ }).click();
    await panel.getByLabel('Analysis intent').fill('Malformed response');
    await panel.getByRole('button', { name: 'Replace pending draft' }).click();
    await expect(panel.getByRole('alert').filter({ hasText: 'AI_PROVIDER_REQUEST_FAILED' })).toBeVisible();
    expect((await (await localApi.get(draftUrl)).json()).draft.flow_id).toBe(draft.flow_id);

    await panel.getByRole('button', { name: /^2 Validate$/ }).click();
    await panel.getByRole('button', { name: 'Validate draft', exact: true }).click();
    await expect(panel.getByText(/0 errors ·/)).toBeVisible();
    await panel.getByRole('button', { name: /^3 Review$/ }).click();
    const confirmations = panel.locator('.confirmation-item input[type="checkbox"]');
    const proposedFilter = panel.getByRole('table', { name: 'Changed parameters' })
      .getByRole('row').filter({ hasText: 'fir_design' });
    await expect(proposedFilter.getByRole('cell').nth(1)).toHaveText('"firwin2"');
    await confirmations.first().waitFor();
    await expect(panel.getByRole('checkbox', { name: 'Confirm n_beer_lambert_law.ppf = 5.5 (was 6.0)' })).toBeVisible();
    await expect(panel.getByRole('checkbox', {
      name: 'Confirm n_short_channel_regression.short_channel_threshold = 0.02 m (was 0.01 m)',
    })).toBeVisible();
    for (const checkbox of await confirmations.all()) await checkbox.check();
    await panel.getByLabel('Reviewer').fill('Local browser acceptance');
    const snrReview = panel.getByRole('checkbox', { name: 'Confirm n_bad_channel_detection.snr_threshold = 2.5 (was 2.0)' });
    await snrReview.uncheck();
    await expect(panel.getByRole('button', { name: 'Apply reviewed draft' })).toBeDisabled();
    await snrReview.check();
    await panel.getByRole('button', { name: 'Apply reviewed draft' }).click();
    await panel.getByRole('button', { name: 'Confirm apply' }).click();
    await expect(page.getByText('AI draft applied', { exact: true })).toBeVisible();
    const saved = await (await localApi.get(`/api${project}/flow`)).json();
    expect(saved.flow_id).toBe(draft.flow_id);
    expect(saved.metadata.ai_generation.confirmed_flow_sha256).toMatch(/^[a-f0-9]{64}$/);

    await page.goto(`${project}/data`);
    await page.getByRole('button', { name: /Participants/ }).click();
    await page.getByText('AI-assisted metadata import', { exact: true }).click();
    await page.getByLabel('How should participants be grouped?').fill('Use cohort for grouping');
    await page.getByRole('checkbox', { name: /Share column names/ }).check();
    await page.getByRole('button', { name: 'Suggest column mapping' }).click();
    await page.getByLabel('Reviewer').fill('Local browser acceptance');
    await page.getByRole('button', { name: 'Use suggested mapping' }).click();
    await expect(page.getByLabel('Group column', { exact: true })).toHaveValue('cohort');
    const tableImport = page.waitForResponse((response) => response.request().method() === 'POST'
      && new URL(response.url()).pathname === `/api${project}/participant-table`);
    await page.getByRole('button', { name: 'Import table', exact: true }).click();
    expect((await (await tableImport).json()).manifest.ai_assistance.applied.group_column).toBe('cohort');

    await page.goto(`${project}/flow`);
    await page.locator('.react-flow__node[data-id="n_filtering"]').click();
    await page.getByText('AI parameter suggestions', { exact: true }).click();
    await page.getByLabel('Measured sampling rate in Hz').fill('10');
    await page.getByRole('button', { name: 'Suggest parameters' }).click();
    await page.getByLabel('Reviewer').fill('Local browser acceptance');
    await page.getByRole('button', { name: 'Apply parameter changes' }).click();
    await expect(page.getByText('Parameters updated in the Flow editor.')).toBeVisible();
    const readCutoff = async () => {
      const flow = await (await localApi.get(`/api${project}/flow`)).json();
      return flow.flow_atoms.find((atom: { id: string }) => atom.id === 'n_filtering').config.h_freq;
    };
    expect(await readCutoff()).toBe(0.2);
    await page.getByRole('button', { name: 'Save', exact: true }).click();
    await expect(page.getByText('Flow saved')).toBeVisible();
    expect(await readCutoff()).toBe(0.12);
    const updated = await (await localApi.get(`/api${project}/flow`)).json();
    const filter = updated.flow_atoms.find((atom: { id: string }) => atom.id === 'n_filtering');
    expect(filter.metadata.ai_parameter_sources.h_freq.applied.h_freq).toBe(0.12);
    const blocked = await localApi.post(`/api${project}/compile`);
    expect(blocked.status()).toBe(422);
    expect((await blocked.json()).detail.message).toContain('recorded AI draft approval');
    await page.getByRole('button', { name: 'AI Assist', exact: true }).click();
    await panel.getByRole('button', { name: 'Review saved parameters', exact: true }).click();
    await expect(panel.getByText('Draft saved for review.')).toBeVisible();
    await panel.getByRole('button', { name: 'Validate draft', exact: true }).click();
    await expect(panel.getByRole('status').filter({ hasText: 'Review required' })).toBeVisible();
    await panel.getByRole('button', { name: /^3 Review$/ }).click();
    const savedCutoff = panel.getByRole('table', { name: 'Unchanged parameters' })
      .getByRole('row').filter({ hasText: 'h_freq' });
    await expect(savedCutoff.getByRole('cell').nth(1)).toHaveText('0.12');
    for (const checkbox of await confirmations.all()) await checkbox.check();
    await panel.getByLabel('Reviewer').fill('Local browser acceptance');
    await panel.getByRole('button', { name: 'Apply reviewed draft' }).click();
    await panel.getByRole('button', { name: 'Confirm apply' }).click();
    await expect(page.getByText('AI draft applied', { exact: true })).toBeVisible();
    expect(await readCutoff()).toBe(0.12);
    const validation = await localApi.post(`/api${project}/validate`);
    expect((await validation.json()).is_valid).toBe(true);
    expect(calls).toHaveLength(5);
    expect(calls.map(({ auth, path, model }) => ({ auth, path, model }))).toEqual(Array.from({ length: 5 }, () => ({
      auth: `Bearer ${token}`, path: '/v1/chat/completions', model,
    })));
    expect(JSON.parse(calls[3].input)).toEqual({
      columns: ['subject_id', 'cohort'], grouping_intent: 'Use cohort for grouping',
    });
    expect(await page.evaluate(() => localStorage.getItem('fnirs-flow-ai-selection'))).not.toContain(token);
  } finally {
    await rm(state, { recursive: true, force: true });
    await new Promise<void>((resolve, reject) => provider.close(error => error ? reject(error) : resolve()));
  }
});
