// Smoke test for the PACKAGED app (apps/desktop/release/win-unpacked), after `npm run dist`.
// The fuses turn off --inspect, so instead of Playwright's Electron launcher this starts the real
// exe hidden (ACC_HIDDEN=1, nothing on screen) with Chromium's DevTools port and drives the shell
// over CDP. It also proves the fuses hold: NODE_OPTIONS, ELECTRON_RUN_AS_NODE, the developer
// switches and a tampered app.asar are all refused.
//   npm run e2e:packaged
import { spawn, execFileSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';

const require = createRequire(import.meta.url);
const { getCurrentFuseWire, FuseV1Options } = require('@electron/fuses');
const FuseState = { DISABLE: 48, ENABLE: 49 }; // ASCII '0' / '1' in the fuse wire (not exported by the package)
const asar = require('@electron/asar');

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const release = path.join(root, 'apps', 'desktop', 'release');
const unpacked = path.join(release, 'win-unpacked');
const exe = path.join(unpacked, 'AI Command Center.exe');
const outDir = path.join(root, 'tests', 'e2e', 'out');
fs.mkdirSync(outDir, { recursive: true });
if (!fs.existsSync(exe)) {
  console.error(`Missing ${exe}: run \`npm run dist\` first.`);
  process.exit(1);
}

/* ── Fixture "AI provider" and helpers ─────────────────────────────── */

const server = http.createServer((req, res) => {
  const headers = { 'content-type': 'text/html; charset=utf-8' };
  if (!/acc_test=/.test(req.headers.cookie ?? '')) headers['set-cookie'] = 'acc_test=1; Path=/; SameSite=Lax';
  res.writeHead(200, headers);
  res.end('<!doctype html><title>Fixture Home</title><h1>Fixture Home</h1><textarea autofocus></textarea>');
});
await new Promise((r) => server.listen(0, '127.0.0.1', r));
const base = `http://127.0.0.1:${server.address().port}`;

async function freePort() {
  const s = net.createServer();
  await new Promise((r) => s.listen(0, '127.0.0.1', r));
  const p = s.address().port;
  await new Promise((r) => s.close(r));
  return p;
}

const results = [];
async function step(name, fn) {
  try {
    await fn();
    results.push({ name, ok: true });
    console.log(`  PASS  ${name}`);
  } catch (err) {
    results.push({ name, ok: false, error: String(err?.message ?? err) });
    console.log(`  FAIL  ${name}\n        ${String(err?.message ?? err).split('\n')[0]}`);
  }
}
function assert(cond, msg) {
  if (!cond) throw new Error(msg);
}
async function until(fn, msg, timeout = 15_000) {
  const end = Date.now() + timeout;
  let last;
  while (Date.now() < end) {
    last = await fn().catch(() => null);
    if (last) return last;
    await new Promise((r) => setTimeout(r, 200));
  }
  throw new Error(`Timed out: ${msg} (last: ${JSON.stringify(last)})`);
}
const exited = (proc, ms) =>
  new Promise((resolve) => {
    if (proc.exitCode !== null) return resolve(proc.exitCode);
    const t = setTimeout(() => resolve(null), ms);
    proc.once('exit', (code) => {
      clearTimeout(t);
      resolve(code ?? -1);
    });
  });
/** Ends the process tree: a polite close first, then force. */
async function stop(proc) {
  if (!proc || proc.exitCode !== null) return;
  try { execFileSync('taskkill', ['/PID', String(proc.pid), '/T'], { stdio: 'ignore' }); } catch {}
  if ((await exited(proc, 5000)) === null) {
    try { execFileSync('taskkill', ['/PID', String(proc.pid), '/T', '/F'], { stdio: 'ignore' }); } catch {}
    await exited(proc, 5000);
  }
}

const temps = [];
const tempDir = (prefix) => {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
  temps.push(d);
  return d;
};
const procs = [];
function start(exePath, { env = {}, args = [] } = {}) {
  const proc = spawn(exePath, args, {
    env: { ...process.env, ACC_HIDDEN: '1', ...env },
    stdio: ['ignore', 'pipe', 'pipe'],
    windowsHide: true,
  });
  proc.output = '';
  proc.stdout.on('data', (d) => (proc.output += d));
  proc.stderr.on('data', (d) => (proc.output += d));
  procs.push(proc);
  return proc;
}

/* ── Scenario ──────────────────────────────────────────────────────── */

console.log(`Packaged app: ${exe}`);

await step('installer and app contents: one native module, no source maps, no dev packages', async () => {
  const setup = fs.readdirSync(release).find((n) => /^AI-Command-Center-Setup-.*\.exe$/.test(n));
  assert(setup, 'installer exe exists');
  const mb = fs.statSync(path.join(release, setup)).size / 1e6;
  assert(mb > 50 && mb < 250, `installer size ${mb.toFixed(1)} MB`);
  const files = asar.listPackage(path.join(unpacked, 'resources', 'app.asar')).map((f) => f.replaceAll('\\', '/'));
  for (const f of ['/dist/main.js', '/dist/preload.js', '/dist/shell/index.html', '/package.json']) assert(files.includes(f), `asar has ${f}`);
  assert(!files.some((f) => f.endsWith('.map')), 'no source maps');
  const pkgs = new Set(files.filter((f) => f.startsWith('/node_modules/')).map((f) => f.split('/')[2]));
  assert(pkgs.size === 1 && pkgs.has('better-sqlite3'), `node_modules in the asar: ${[...pkgs]}`);
  const prebuilds = fs.readdirSync(path.join(unpacked, 'resources', 'app.asar.unpacked', 'node_modules', 'better-sqlite3', 'prebuilds'));
  assert(prebuilds.includes('win32-x64.node') && !prebuilds.some((n) => /darwin|linux/.test(n)), `prebuilds: ${prebuilds}`);
});

await step('Electron fuses are set', async () => {
  const wire = await getCurrentFuseWire(exe);
  const want = {
    RunAsNode: FuseState.DISABLE,
    EnableCookieEncryption: FuseState.ENABLE,
    EnableNodeOptionsEnvironmentVariable: FuseState.DISABLE,
    EnableNodeCliInspectArguments: FuseState.DISABLE,
    EnableEmbeddedAsarIntegrityValidation: FuseState.ENABLE,
    OnlyLoadAppFromAsar: FuseState.ENABLE,
    LoadBrowserProcessSpecificV8Snapshot: FuseState.DISABLE,
    GrantFileProtocolExtraPrivileges: FuseState.DISABLE,
  };
  const wrong = Object.entries(want).filter(([k, v]) => wire[FuseV1Options[k]] !== v);
  assert(wrong.length === 0, `fuses not as configured: ${wrong.map(([k]) => `${k}=${wire[FuseV1Options[k]]}`).join(', ')}`);
});

const userData = tempDir('acc-pkg-');
const marker = path.join(userData, 'node-options-ran.txt');
const markerScript = path.join(tempDir('acc-pkg-script-'), 'mark.cjs');
fs.writeFileSync(markerScript, `require('fs').writeFileSync(${JSON.stringify(marker)}, 'ran');`);

const port = await freePort();
const app = start(exe, {
  args: [`--remote-debugging-port=${port}`],
  env: {
    ACC_USER_DATA: userData,
    // All three must be ignored by the packaged app.
    NODE_OPTIONS: `--require "${markerScript}"`,
    ACC_SHELL_URL: `${base}/not-the-shell`,
    ACC_TEST: '1',
  },
});
let browser;
let shell;

await step('boots hidden from the asar with a fresh database', async () => {
  browser = await until(() => chromium.connectOverCDP(`http://127.0.0.1:${port}`), 'DevTools port open', 30_000);
  shell = await until(async () => browser.contexts().flatMap((c) => c.pages()).find((p) => p.url().startsWith('app://shell/')), 'shell page');
  await shell.waitForSelector('[data-testid="app-shell"]', { timeout: 20_000 });
  const data = await shell.evaluate(() => window.acc.invoke('app.bootstrap'));
  assert(data.providers.filter((p) => p.kind === 'builtin').length === 8 && data.profiles.length === 2, 'seeded data');
  assert(fs.statSync(path.join(userData, 'acc.sqlite')).size > 0, 'database in ACC_USER_DATA');
  const info = await shell.evaluate(() => window.acc.invoke('data.info'));
  assert(info.userData === userData, `userData ${info.userData}`);
});

await step('NODE_OPTIONS, ACC_SHELL_URL and ACC_TEST are ignored', async () => {
  assert(!fs.existsSync(marker), 'NODE_OPTIONS --require ran');
  const pages = browser.contexts().flatMap((c) => c.pages()).map((p) => p.url());
  assert(!pages.some((u) => u.includes('not-the-shell')), `ACC_SHELL_URL honored: ${pages}`);
  const hits = await shell.evaluate(() => window.acc.invoke('search.query', { q: 'anything' }));
  assert(Array.isArray(hits), 'search works');
});

await step('opens an AI page in its own native view with its own cookie jar', async () => {
  await shell.click('[data-testid="rail-settings"]');
  await shell.fill('[data-testid="provider-name"]', 'Fixture');
  await shell.fill('[data-testid="provider-url"]', `${base}/`);
  await shell.click('[data-testid="provider-add"]');
  const fixture = await until(
    async () => (await shell.evaluate(() => window.acc.invoke('app.bootstrap'))).providers.find((p) => p.name === 'Fixture'),
    'provider added',
  );
  await shell.click('[data-testid="rail-new-session"]');
  await shell.click(`[data-testid="new-session-${fixture.slug}"]`);
  await until(async () => (await shell.locator('[data-testid="tab-row"]').first().textContent())?.includes('Fixture Home'), 'tab title');
  const page = await until(async () => browser.contexts().flatMap((c) => c.pages()).find((p) => p.url().startsWith(base)), 'provider page target');
  const cookie = await page.evaluate(() => document.cookie);
  assert(cookie.includes('acc_test=1'), `cookie: ${cookie}`);
  assert(fs.readdirSync(path.join(userData, 'Partitions')).some((n) => n.startsWith('acc-')), 'per-profile partition on disk');
});

await step('keyboard: Ctrl+K opens the palette, Esc closes it', async () => {
  await shell.bringToFront();
  await shell.keyboard.press('Control+KeyK');
  await shell.waitForSelector('[data-testid="command-palette"]', { timeout: 5000 });
  await shell.screenshot({ path: path.join(outDir, 'packaged.png') });
  await shell.keyboard.press('Escape');
  await until(async () => (await shell.locator('[data-testid="command-palette"]').count()) === 0, 'palette closed');
});

await step('Gemini opens inside the app, and no other browser starts', async () => {
  await shell.click('[data-testid="rail-new-session"]');
  await shell.click('[data-testid="new-session-gemini"]');
  await shell.waitForSelector('[data-testid="stage-0"]:is([data-stage="live"], [data-stage="loading"])', { timeout: 10_000 });
  await until(async () => browser.contexts().flatMap((c) => c.pages()).find((p) => p.url().includes('gemini.google.com')), 'Gemini page inside the app');
  await shell.waitForTimeout(1500);
  // Only browser processes count (this PowerShell's own command line contains the path too).
  const ps = `Get-CimInstance Win32_Process -Filter "Name='msedge.exe' OR Name='chrome.exe' OR Name='brave.exe'" | Where-Object { $_.CommandLine -like '*${path.join(userData, 'browser-profiles').replaceAll("'", "''")}*' } | Measure-Object | Select-Object -ExpandProperty Count`;
  const count = Number(execFileSync('powershell.exe', ['-NoProfile', '-Command', ps], { encoding: 'utf8' }).trim());
  assert(count === 0, `${count} browser process(es) started by a hidden run`);
});

await browser?.close().catch(() => undefined);
await stop(app);

await step('ELECTRON_RUN_AS_NODE is ignored (the exe never runs as plain Node)', async () => {
  const data = tempDir('acc-pkg-node-');
  const ranAsNode = path.join(data, 'ran-as-node.txt');
  const script = path.join(tempDir('acc-pkg-script-'), 'as-node.cjs');
  fs.writeFileSync(script, `require('fs').writeFileSync(${JSON.stringify(ranAsNode)}, 'ran');`);
  const proc = start(exe, { args: [script], env: { ELECTRON_RUN_AS_NODE: '1', ACC_USER_DATA: data } });
  // As Node it would write the file and exit at once; as the app it keeps running.
  await new Promise((r) => setTimeout(r, 5000));
  const ran = fs.existsSync(ranAsNode);
  const running = proc.exitCode === null;
  await stop(proc);
  assert(!ran && running, `ran as node: ${ran}, still running as the app: ${running}`);
});

await step('a tampered app.asar is refused at start', async () => {
  const copy = path.join(tempDir('acc-pkg-tamper-'), 'app');
  fs.cpSync(unpacked, copy, { recursive: true });
  const archive = path.join(copy, 'resources', 'app.asar');
  const bytes = fs.readFileSync(archive);
  const needle = Buffer.from('Shell not built.');
  const at = bytes.indexOf(needle);
  assert(at > 0 && bytes.indexOf(needle, at + 1) === -1, 'found one string to change in main.js');
  bytes[at + 4] = 'k'.charCodeAt(0); // "Shelk not built." is still valid JavaScript
  fs.writeFileSync(archive, bytes);
  const data = tempDir('acc-pkg-tamper-data-');
  const proc = start(path.join(copy, 'AI Command Center.exe'), { env: { ACC_USER_DATA: data } });
  const code = await exited(proc, 20_000);
  const db = fs.existsSync(path.join(data, 'acc.sqlite'));
  await stop(proc);
  assert(code !== null && code !== 0 && !db, `exit ${code}, database created: ${db}`);
});

/* ── Cleanup ───────────────────────────────────────────────────────── */

for (const p of procs) await stop(p);
server.close();
for (const d of temps) {
  try { fs.rmSync(d, { recursive: true, force: true, maxRetries: 5, retryDelay: 300 }); } catch {}
}
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} passed.`);
process.exit(failed.length ? 1 : 0);
