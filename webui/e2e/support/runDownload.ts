import { execFile } from 'node:child_process';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { expect, type Page, type TestInfo } from '@playwright/test';

const execute = promisify(execFile);
const repoRoot = fileURLToPath(new URL('../../../', import.meta.url));

export async function expectVerifiedRunDownload(
  page: Page,
  testInfo: TestInfo,
  exported: { package_path: string; project_id: string; run_id: string; snapshot_id: string; verified: boolean },
  expected: {
    projectId: string; runId: string; snapshotId: string; records: string[];
    approval?: { confirmationId: string; executionPlanSha256: string };
  },
  download = () => page.getByRole('link', { name: 'Download ZIP', exact: true }).click(),
) {
  expect(exported).toMatchObject({
    project_id: expected.projectId, run_id: expected.runId, snapshot_id: expected.snapshotId, verified: true,
  });
  const downloading = page.waitForEvent('download');
  await download();
  const downloaded = testInfo.outputPath('downloaded-run.fnirsflow.zip');
  await (await downloading).saveAs(downloaded);
  const approval = expected.approval;
  const verification = execute(process.env.PLAYWRIGHT_PYTHON ?? 'python', [
    '-m', 'tools.release.verify_harness_trial', '--harness-exit-code', '0',
    '--project-store', join(process.env.FNIRS_PLAYWRIGHT_STATE_DIR!, 'real-api-projects'),
    '--project-id', expected.projectId, '--run-id', expected.runId, '--snapshot-id', expected.snapshotId,
    '--confirmation-id', approval?.confirmationId ?? '0'.repeat(64),
    ...(approval ? ['--execution-plan-sha256', approval.executionPlanSha256] : []),
    ...expected.records.flatMap(record => ['--record-id', record]),
    '--published-zip', exported.package_path, '--downloaded-zip', downloaded,
  ], { cwd: repoRoot, timeout: 20000 });
  if (approval) {
    const { stdout } = await verification;
    expect(JSON.parse(stdout)).toMatchObject({
      verified: true, confirmation_id: approval.confirmationId, execution_plan_sha256: approval.executionPlanSha256,
    });
  } else {
    await expect(verification).rejects.toThrow(/committed job is not a Guided Task formal run/);
  }
}
