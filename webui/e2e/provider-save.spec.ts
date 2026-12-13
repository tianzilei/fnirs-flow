import { expect, test } from '@playwright/test';
import { installProjectApi, json } from './support/apiMocks.ts';

test('AI settings stay open until the saved provider is selected locally', async ({ page }) => {
  const catalog = { providers: [{
    id: 'test-provider', name: 'Provider', endpoint: 'https://example.invalid/v1',
    models: [{ id: 'test-model', name: 'Example', timeout_seconds: 60, temperature: 0, max_tokens: 64 }],
  }] };
  await installProjectApi(page, { value: { schema_version: '0.4.0', flow_id: 'draft', flow_atoms: [], edges: [] } });
  let release!: () => void;
  let committed = false;
  const hold = new Promise<void>(resolve => { release = resolve; });
  await page.route('**/api/ai/provider/preview', route => json(route, catalog));
  await page.route('**/api/ai/provider', async route => {
    if (route.request().method() === 'GET') return json(route, committed ? catalog : { providers: [] });
    committed = true;
    await hold;
    await json(route, catalog);
  });
  await page.goto('/projects/p1/data');
  await page.getByRole('button', { name: 'AI Settings', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'AI Settings', exact: true });
  await expect(dialog.getByRole('button', { name: 'Choose JSON' })).toBeEnabled();
  await dialog.locator('input[type=file]').setInputFiles({
    name: 'example.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(catalog)),
  });
  await expect(dialog.getByText('Ready to save example.json', { exact: true })).toBeVisible();
  await dialog.getByRole('button', { name: 'Save settings' }).click();
  try {
    await expect.poll(() => committed).toBe(true);
    await expect(dialog.getByRole('button', { name: 'Cancel', exact: true })).toBeDisabled();
    await expect(dialog.getByRole('button', { name: 'Close AI Settings' })).toBeDisabled();
  } finally {
    release();
  }
  await expect(dialog).toBeHidden();
  await expect.poll(() => page.evaluate(() => localStorage.getItem('fnirs-flow-ai-selection'))).toContain('test-provider');
});
