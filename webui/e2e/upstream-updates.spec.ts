import { readFileSync } from 'node:fs';
import { expect, test } from '@playwright/test';
import { installProjectApi } from './support/apiMocks.ts';

test('a stale Flow save keeps a downloadable draft until explicit reload', async ({ page }) => {
  const flowState = { value: { schema_version: '0.4.0', flow_id: 'draft', name: 'Local draft', flow_atoms: [], edges: [] } };
  await installProjectApi(page, flowState);
  let writes = 0;
  await page.route('**/api/projects/p1/flow', async (route) => {
    if (route.request().method() !== 'PUT') return route.fallback();
    ++writes;
    expect(route.request().headers()['if-match']).toBe('"mock-flow-version"');
    return route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({
      code: 'FLOW_VERSION_CONFLICT', message: 'The saved Flow changed', current_version: 'other-editor',
    }) });
  });
  await page.goto('/projects/p1/flow');
  await page.getByTitle('Save flow', { exact: true }).click();
  await expect(page.getByRole('alert').filter({ hasText: 'Your draft is preserved here' })).toBeVisible();
  const [download] = await Promise.all([
    page.waitForEvent('download'), page.getByRole('button', { name: 'Download draft', exact: true }).click(),
  ]);
  const draft = JSON.parse(readFileSync((await download.path())!, 'utf8'));
  expect(draft.name).toBe('Local draft');
  expect(writes).toBe(1);
  flowState.value = { ...flowState.value, name: 'Saved by another editor' };
  page.once('dialog', (dialog) => dialog.accept());
  await page.getByRole('button', { name: 'Reload saved Flow', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Reload saved Flow', exact: true })).toHaveCount(0);
  expect(writes).toBe(1);
});
