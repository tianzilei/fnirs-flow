import { readFile } from 'node:fs/promises';
import { expect, test } from '@playwright/test';
import { completedExecutionResult, installProjectApi, json } from './support/apiMocks.ts';
import { selectMenuOption } from './support/selectMenu.ts';

test('export displays and saves the selected plain text without interpreting markup', async ({ page }) => {
  await installProjectApi(page, { value: { flow_id: 'flow-1', nodes: [], edges: [] } });
  const report = 'fNIRS analysis methods\n\nTDDR (Fishburn et al., 2019).\n\n<b>Task</b> **test** × 2\n';
  const plan = 'Planned fNIRS analysis\n\nBand-pass filter 0.01–0.2 Hz.\n';
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: async (text: string) => { document.body.dataset.clipboard = text; } },
    });
  });
  await page.route('**/api/package-profiles', route => json(route, []));
  await page.route('**/api/projects/p1/attempts', route => json(route, ['attempt-1', 'older', 'partial'].map(attempt_id => ({
    attempt_id, project_id: 'p1', status: attempt_id === 'partial' ? 'partial' : 'completed', result: { ...completedExecutionResult, attempt_id },
  }))));
  await page.route('**/api/projects/p1/export-package/preview', route => json(route, {
    project_id: 'p1', snapshot_id: 'snapshot-1', review_id: 'a'.repeat(64), contents: ['methods.txt'],
  }));
  await page.route('**/api/projects/p1/results/methods**', route => {
    const id = new URL(route.request().url()).searchParams.get('run_id');
    const files = id === 'older' ? [] : [{ path: 'methods.txt', data: id ? report : plan }];
    return json(route, { kind: 'methods', file_count: files.length, files });
  });
  await page.goto('/projects/p1/package?run_id=attempt-1');
  const panel = page.getByRole('region', { name: 'Methods and references' });
  const preview = panel.getByRole('region', { name: 'Methods text' });
  await expect(preview).toHaveText(report);
  await expect(preview.locator('b, strong')).toHaveCount(0);
  await panel.getByRole('button', { name: 'Copy text' }).click();
  expect(await page.locator('body').getAttribute('data-clipboard')).toBe(report);
  const download = page.waitForEvent('download');
  await panel.getByRole('button', { name: 'Download TXT' }).click();
  const txt = await download;
  expect(txt.suggestedFilename()).toBe('methods.txt');
  expect(await readFile(await txt.path(), 'utf8')).toBe(report);
  const scope = page.getByLabel('Export scope');
  await selectMenuOption(page, scope, 'older');
  await expect(panel).toContainText('no saved methods report');
  await expect(preview).toHaveCount(0);
  await selectMenuOption(page, scope, 'partial');
  await expect(preview).toHaveText(report);
  await expect(page.getByRole('button', { name: 'Create ZIP' })).toBeDisabled();
  await expect(panel.getByRole('button', { name: 'Download TXT' })).toBeEnabled();
  await selectMenuOption(page, scope, '');
  await expect(preview).toHaveText(plan);
  await page.setViewportSize({ width: 900, height: 820 });
  expect(await panel.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
});
