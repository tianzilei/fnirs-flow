import { spawn, spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, rmSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const webuiRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const repoRoot = path.resolve(webuiRoot, '..');
const guidedData = process.env.FNIRS_GUIDED_TEST_DATA;
const backendPort = process.env.FNIRS_PLAYWRIGHT_BACKEND_PORT ?? '8000';
const backendUrl = `http://127.0.0.1:${backendPort}`;
const realE2E = process.env.FNIRS_REAL_E2E === '1' || process.env.FNIRS_AI_PROVIDER_E2E === '1' || Boolean(guidedData);
const stateRoot = path.join(webuiRoot, '.e2e-state', `run-${process.pid}-${Date.now()}`);
const children = [];

function start(command, args, options = {}) {
  const child = spawn(command, args, {
    cwd: options.cwd ?? webuiRoot,
    env: { ...process.env, ...options.env },
    stdio: 'inherit',
    detached: process.platform !== 'win32',
    windowsHide: true,
  });
  children.push(child);
  return child;
}

function stopTree(child) {
  if (!child.pid || child.exitCode !== null) return;
  if (process.platform === 'win32') {
    spawnSync('taskkill', ['/pid', String(child.pid), '/t', '/f'], { stdio: 'ignore', windowsHide: true });
  } else {
    try { process.kill(-child.pid, 'SIGTERM'); } catch { /* already stopped */ }
  }
}

function cleanup() {
  for (const child of [...children].reverse()) stopTree(child);
}

async function waitFor(url, child, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (child.exitCode !== null) throw new Error(`${url} server exited with code ${child.exitCode}`);
    try {
      const response = await fetch(url);
      if (response.ok) return;
    } catch { /* server is still starting */ }
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  throw new Error(`Timed out waiting for ${url}`);
}

process.once('SIGINT', () => { cleanup(); process.exit(130); });
process.once('SIGTERM', () => { cleanup(); process.exit(143); });
process.once('exit', cleanup);

let exitCode = 1;
try {
  const frontend = start(process.execPath, [
    './node_modules/vite/bin/vite.js', '--host', '127.0.0.1', '--port', '4173', '--strictPort',
  ], { env: { FNIRS_WEBUI_API_TARGET: backendUrl } });
  await waitFor('http://127.0.0.1:4173', frontend, 30_000);

  const defaultPython = process.platform === 'win32'
    ? path.join(repoRoot, '.venv', 'Scripts', 'python.exe')
    : path.join(repoRoot, '.venv', 'bin', 'python');
  const python = process.env.PLAYWRIGHT_PYTHON || (existsSync(defaultPython) ? defaultPython : 'python');
  if (realE2E) {
    mkdirSync(stateRoot, { recursive: true });
    const backend = start(python, [
      path.join(repoRoot, 'cli.py'), 'webui', '--host', '127.0.0.1', '--port', backendPort,
    ], {
      cwd: repoRoot,
      env: {
        FNIRS_ALLOWED_PATH_ROOTS: guidedData ? [repoRoot, guidedData].join(path.delimiter) : repoRoot,
        FNIRS_PROJECT_STORE_DIR: path.join(stateRoot, 'real-api-projects'),
        FNIRS_LOCAL_ATOM_DIR: path.join(stateRoot, 'local-atoms'),
        FNIRS_AI_CONFIG_PATH: path.join(stateRoot, 'providers.json'),
        FNIRS_AI_ALLOW_LOOPBACK: '1',
        FNIRS_GUIDED_OPERATOR_NAME: '',
        FNIRS_GUIDED_OPERATOR_TOKEN: '',
      },
    });
    await waitFor(`${backendUrl}/api/projects`, backend, 120_000);
  }

  const playwrightBin = path.join(webuiRoot, 'node_modules', '@playwright', 'test', 'cli.js');
  const runner = start(process.execPath, [playwrightBin, 'test', ...process.argv.slice(2)], {
    env: {
      PLAYWRIGHT_EXTERNAL_SERVER: '1', FNIRS_PLAYWRIGHT_STATE_DIR: stateRoot, PLAYWRIGHT_PYTHON: python,
    },
  });
  exitCode = await new Promise((resolve, reject) => {
    runner.once('error', reject);
    runner.once('exit', (code, signal) => resolve(code ?? (signal ? 1 : 0)));
  });
} catch (error) {
  console.error(error instanceof Error ? error.message : error);
} finally {
  cleanup();
  if (realE2E) {
    try {
      rmSync(stateRoot, {
        recursive: true,
        force: true,
        maxRetries: 5,
        retryDelay: 100,
      });
    } catch (error) {
      console.warn(`Unable to remove E2E state directory ${stateRoot}:`, error);
    }
  }
}

process.exit(exitCode);
