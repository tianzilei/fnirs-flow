import { expect, test, type Page } from '@playwright/test';
import { completedExecutionResult, installProjectApi, json } from './support/apiMocks.ts';

async function openQc(page: Page, files: { path: string; data: Record<string, unknown> }[]) {
  await installProjectApi(page, { value: { flow_id: 'flow-1', nodes: [], edges: [] } });
  await page.route('**/api/projects/p1/attempts', route => json(route, [{
    project_id: 'p1', attempt_id: 'attempt-1', created_at: '2026-12-12T04:19:00Z',
    status: 'completed', result: completedExecutionResult,
  }]));
  await page.route('**/api/projects/p1/results/qc**', route => json(route, {
    kind: 'qc', file_count: files.length, files,
  }));
  await page.goto('/projects/p1/results');
  await page.getByRole('tab', { name: 'QC Results' }).click();
  return page.getByRole('region', { name: 'QC Results table' });
}

test('QC keeps long arrays out of the summary and shows the saved values by original channel index', async ({ page }) => {
  await page.setViewportSize({ width: 900, height: 570 });
  const sci = Array.from({ length: 56 }, (_, i) => i / 56);
  const mask = sci.map((_, i) => i === 3 || i === 55);
  const summary = await openQc(page, [
    { path: 'sub-01/qc.json', data: { sci_mean: 0.484, sci_values: sci, bad_channel_mask: mask } },
    { path: 'sub-02/qc.json', data: { sci_mean: 0.99, sci_values: [0.98, 1], bad_channel_mask: [false, false] } },
  ]);
  await expect(summary.getByRole('columnheader')).toHaveText(['file', 'Channel QC', 'sci_mean']);
  await expect(summary.getByText('0.48', { exact: true })).toHaveAttribute('title', '0.484');
  await expect(summary).toContainText('2 flagged');
  await expect(summary).not.toContainText(String(sci[3]));
  const view = summary.getByRole('button', { name: 'View 56 channels for sub-01/qc.json' });
  await view.press('Enter');
  const dialog = page.getByRole('dialog', { name: 'Channel QC' });
  await expect(dialog).toHaveAccessibleDescription('sub-01/qc.json');
  await expect(dialog.getByRole('columnheader')).toHaveText(['Channel index', 'sci_values', 'bad_channel_mask']);
  const rows = dialog.locator('tbody tr');
  await expect(rows).toHaveCount(56);
  await expect(rows.first().getByRole('cell')).toHaveText(['0.00', 'false']);
  await rows.last().scrollIntoViewIfNeeded();
  await expect(rows.last()).toBeInViewport();
  await expect(dialog.getByRole('columnheader').first()).toBeInViewport();
  const filter = dialog.getByRole('checkbox', { name: 'Flagged only' });
  const filterTop = (await filter.boundingBox())!.y;
  await filter.check();
  await expect(dialog.getByRole('status')).toContainText('Showing 2 of 56');
  expect((await filter.boundingBox())!.y).toBeCloseTo(filterTop, 0);
  await expect(dialog.getByRole('rowheader')).toHaveText(['3', '55']);
  await expect(rows.first().getByRole('cell')).toHaveText(['0.05', 'true']);
  await expect(rows.first().locator('code')).toHaveAttribute('title', String(sci[3]));
  await expect(rows.last().getByRole('cell')).toHaveText(['0.98', 'true']);
  await expect(rows.last().locator('code')).toHaveAttribute('title', String(sci[55]));
  await filter.uncheck();
  await expect(rows).toHaveCount(56);
  await expect(rows.first()).toBeInViewport();
  await filter.check();
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(view).toBeFocused();

  const other = summary.getByRole('button', { name: 'View 2 channels for sub-02/qc.json' });
  await other.click();
  await expect(dialog).toHaveAccessibleDescription('sub-02/qc.json');
  await expect(filter).not.toBeChecked();
  await expect(filter).toBeDisabled();
  await expect(rows).toHaveCount(2);
  await expect(rows.first().getByRole('cell')).toHaveText(['0.98', 'false']);
  await dialog.getByRole('button', { name: 'Close channel QC' }).click();
  await expect(other).toBeFocused();
});

test('QC preserves missing values and unequal lengths without inventing channel flags', async ({ page }) => {
  const summary = await openQc(page, [
    { path: 'partial.json', data: { summaries: [{ sci_values: [null, 0.75], bad_channel_mask: [true, false, true] }] } },
    { path: 'sci-only.json', data: { sci_values: [0.5] } },
    { path: 'empty.json', data: { sci_values: [], bad_channel_mask: [] } },
  ]);
  await expect(summary.getByRole('button')).toHaveCount(2);
  await summary.getByRole('button', { name: 'View 3 channels for partial.json' }).click();
  const dialog = page.getByRole('dialog', { name: 'Channel QC' });
  await expect(dialog.getByRole('cell')).toHaveText(['—', 'true', '0.75', 'false', '—', 'true']);
  await dialog.getByRole('checkbox').check();
  await expect(dialog.getByRole('rowheader')).toHaveText(['0', '2']);
  await page.keyboard.press('Escape');
  await summary.getByRole('button', { name: 'View 1 channel for sci-only.json' }).click();
  await expect(dialog.getByRole('checkbox')).toHaveCount(0);
  await expect(dialog.getByRole('cell')).toHaveText(['0.50', '—']);
});
