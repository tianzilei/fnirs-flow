import { spawn, spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, rmSync } from 'node:fs';
import { createServer } from 'node:net';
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
const providerServers = {};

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

async function unusedLocalPort() {
  const server = createServer();
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  const port = server.address().port;
  await new Promise(resolve => server.close(resolve));
  return String(port);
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
  async function launchBackend(directory, port) {
    mkdirSync(directory, { recursive: true });
    const backend = start(python, [
      path.join(repoRoot, 'cli.py'), 'webui', '--host', '127.0.0.1', '--port', port,
    ], {
      cwd: repoRoot,
      env: {
        FNIRS_ALLOWED_PATH_ROOTS: guidedData ? [repoRoot, guidedData].join(path.delimiter) : repoRoot,
        FNIRS_PROJECT_STORE_DIR: path.join(directory, 'real-api-projects'),
        FNIRS_LOCAL_ATOM_DIR: path.join(directory, 'local-atoms'),
        FNIRS_AI_CONFIG_PATH: path.join(directory, 'providers.json'),
        FNIRS_AI_ALLOW_LOOPBACK: '1',
        FNIRS_GUIDED_OPERATOR_NAME: '',
        FNIRS_GUIDED_OPERATOR_TOKEN: '',
      },
    });
    const url = `http://127.0.0.1:${port}`;
    await waitFor(`${url}/api/projects`, backend, 120_000);
    const registry = await (await fetch(`${url}/api/atom-registry-status`)).json();
    if (path.resolve(registry.local_atoms_dir) !== path.resolve(directory, 'local-atoms')) {
      throw new Error(`Unexpected backend at ${url}. Refusing to write to a different registry.`);
    }
    return url;
  }
  if (realE2E) {
    providerServers.chromium = await launchBackend(stateRoot, backendPort);
    // Provider tests replace the whole catalog. Each browser needs its own
    // server even when Playwright is launched with an explicit worker count.
    if (process.env.FNIRS_AI_PROVIDER_E2E === '1') {
      for (const browser of ['firefox', 'webkit']) {
        providerServers[browser] = await launchBackend(path.join(stateRoot, browser), await unusedLocalPort());
      }
    }
  }

  const playwrightBin = path.join(webuiRoot, 'node_modules', '@playwright', 'test', 'cli.js');
  const runner = start(process.execPath, [playwrightBin, 'test', ...process.argv.slice(2)], {
    env: {
      PLAYWRIGHT_EXTERNAL_SERVER: '1', FNIRS_PLAYWRIGHT_STATE_DIR: stateRoot, PLAYWRIGHT_PYTHON: python,
      FNIRS_PLAYWRIGHT_PROVIDER_SERVERS: JSON.stringify(providerServers),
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
