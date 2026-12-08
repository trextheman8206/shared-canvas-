// End-to-end smoke test: launches the real Electron app in a HIDDEN window (nothing shows on
// screen) against a local fixture "AI site", drives the UI and checks main-process state.
// Run after `npm run build`:  npm run e2e
import fs from 'node:fs';
import http from 'node:http';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { _electron as electron } from 'playwright-core';

const require = createRequire(import.meta.url);
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const outDir = path.join(root, 'tests', 'e2e', 'out');
fs.mkdirSync(outDir, { recursive: true });

/* ── Fixture "AI provider" ─────────────────────────────────────────── */

function page(title) {
  return `<!doctype html><html><head><meta charset="utf-8"><title>${title}</title>
<style>body{margin:0;font:15px system-ui;background:#f4f1ea;color:#222}main{padding:32px}textarea{width:90%;height:160px;font:14px monospace}</style>
</head><body><main><h1>${title}</h1><p>Fixture AI page served on 127.0.0.1.</p>
<textarea id="composer" autofocus placeholder="Message the fixture AI"></textarea></main></body></html>`;
}

const server = http.createServer((req, res) => {
  const url = new URL(req.url ?? '/', 'http://fixture');
  if (url.pathname === '/blocked') {
    res.writeHead(200, { 'content-type': 'text/html', 'x-frame-options': 'DENY' });
    res.end(page('Blocked'));
    return;
  }
  const headers = { 'content-type': 'text/html; charset=utf-8' };
  if (!/acc_test=/.test(req.headers.cookie ?? '')) {
    headers['set-cookie'] = `acc_test=${Math.random().toString(36).slice(2)}; Path=/; SameSite=Lax`;
  }
  res.writeHead(200, headers);
  res.end(page(url.pathname.startsWith('/chat/') ? `Chat ${url.pathname.slice(6)}` : 'Fixture Home'));
});
await new Promise((r) => server.listen(0, '127.0.0.1', r));
const port = server.address().port;
const base = `http://127.0.0.1:${port}`;

async function freePort() {
  const s = net.createServer();
  await new Promise((r) => s.listen(0, '127.0.0.1', r));
  const p = s.address().port;
  await new Promise((r) => s.close(r));
  return p;
}
const downPort = await freePort();

/* ── Harness ───────────────────────────────────────────────────────── */

const results = [];
async function step(name, fn) {
  const t0 = Date.now();
  try {
    await fn();
    results.push({ name, ok: true, ms: Date.now() - t0 });
    console.log(`  PASS  ${name}`);
  } catch (err) {
    results.push({ name, ok: false, ms: Date.now() - t0, error: String(err?.message ?? err) });
    console.log(`  FAIL  ${name}\n        ${String(err?.message ?? err).split('\n')[0]}`);
  }
}
function assert(cond, msg) {
  if (!cond) throw new Error(msg);
}
async function until(fn, msg, timeout = 10_000) {
  const end = Date.now() + timeout;
  let last;
  while (Date.now() < end) {
    last = await fn();
    if (last) return last;
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error(`Timed out: ${msg} (last: ${JSON.stringify(last)})`);
}

const userData = fs.mkdtempSync(path.join(os.tmpdir(), 'acc-e2e-'));
const consoleErrors = [];

async function launch() {
  const app = await electron.launch({
    executablePath: require('electron'),
    args: [path.join(root, 'apps', 'desktop')],
    env: { ...process.env, ACC_HIDDEN: '1', ACC_TEST: '1', ACC_USER_DATA: userData },
  });
  const win = await app.firstWindow();
  win.on('console', (m) => {
    if (m.type() === 'error') consoleErrors.push(m.text());
  });
  win.on('pageerror', (e) => consoleErrors.push(String(e)));
  await win.waitForSelector('[data-testid="app-shell"]', { timeout: 20_000 });
  return { app, win };
}

const main = (app, fn, arg) => app.evaluate(fn, arg);
/** Text of all toasts on screen (an exiting toast can overlap the next one for a moment). */
const toasts = async (win) => (await win.locator('[data-testid="toast"]').allTextContents()).join(' | ');
const boot = (win) => win.evaluate(() => window.acc.invoke('app.bootstrap'));

/** Composite screenshot: the shell plus what each native view shows, painted into the slots. */
async function shot(win, name) {
  const snaps = await win.evaluate(() => window.acc.invoke('view.captureSlots'));
  await win.evaluate((s) => {
    for (const [slot, url] of Object.entries(s)) {
      const el = document.querySelector(`[data-testid="slot-${slot}"]`);
      if (!el || !url) continue;
      const img = document.createElement('img');
      img.src = url;
      img.dataset.e2e = '1';
      img.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;object-fit:cover;object-position:left top;z-index:5';
      el.appendChild(img);
    }
  }, snaps);
  await win.waitForTimeout(150);
  await win.screenshot({ path: path.join(outDir, `${name}.png`) });
  await win.evaluate(() => document.querySelectorAll('img[data-e2e]').forEach((i) => i.remove()));
}

/* ── Scenario ──────────────────────────────────────────────────────── */

console.log(`Fixture on ${base}; user data in ${userData}`);
let { app, win } = await launch();
let fixture;
let personalTabId;
let workTabId;

await step('boots with 8 built-in providers, 2 profiles, 1 space', async () => {
  const data = await boot(win);
  assert(data.providers.filter((p) => p.kind === 'builtin').length === 8, 'expected 8 built-ins');
  assert(data.profiles.length === 2 && data.spaces.length === 1, 'expected Personal/Work + Home');
  assert((await win.locator('[data-testid="page-new-session"]').count()) === 1, 'new-session page should show on first run');
});

await step('preflight classifies XFO-blocked and unreachable URLs', async () => {
  const blocked = await win.evaluate((u) => window.acc.invoke('preflight.run', { url: u }), `${base}/blocked`);
  assert(blocked.reachable && blocked.status === 200 && blocked.frameable === false && blocked.xFrameOptions === 'DENY', JSON.stringify(blocked));
  const down = await win.evaluate((u) => window.acc.invoke('preflight.run', { url: u }), `http://127.0.0.1:${downPort}/`);
  assert(!down.reachable && down.error === 'ECONNREFUSED', JSON.stringify(down));
});

await step('adds custom providers through Settings (with preflight)', async () => {
  await win.click('[data-testid="rail-settings"]');
  await win.fill('[data-testid="provider-name"]', 'Fixture');
  await win.fill('[data-testid="provider-url"]', `${base}/`);
  await win.click('[data-testid="provider-add"]');
  await until(async () => (await toasts(win)).includes('HTTP 200'), 'toast with HTTP 200');
  await win.fill('[data-testid="provider-name"]', 'Local Down');
  await win.fill('[data-testid="provider-url"]', `http://127.0.0.1:${downPort}/`);
  await win.click('[data-testid="provider-add"]');
  await until(async () => (await toasts(win)).includes('reachable'), 'unreachable toast');
  const data = await boot(win);
  fixture = data.providers.find((p) => p.name === 'Fixture');
  assert(fixture?.lastPreflight?.reachable && fixture.lastPreflight.frameable, 'fixture preflight');
});

await step('opens a session: native view attached over the slot', async () => {
  await win.click('[data-testid="rail-new-session"]');
  await win.click(`[data-testid="new-session-${fixture.slug}"]`);
  await until(async () => (await win.locator('[data-testid="tab-row"]').first().textContent())?.includes('Fixture Home'), 'tab title');
  personalTabId = await win.locator('[data-testid="tab-row"]').first().getAttribute('data-tab-id');
  const state = await until(
    () =>
      main(app, (_e, id) => {
        const mv = globalThis.__acc.views.get(id);
        return mv?.attached ? { url: mv.view.webContents.getURL(), bounds: mv.view.getBounds(), slot: mv.slot } : null;
      }, personalTabId),
    'view attached',
  );
  const box = await win.locator('[data-testid="slot-pane-0"]').boundingBox();
  assert(state.slot === 'pane-0' && state.url.startsWith(base), JSON.stringify(state));
  assert(Math.abs(state.bounds.x - box.x) <= 1 && Math.abs(state.bounds.width - box.width) <= 1, `bounds ${JSON.stringify(state.bounds)} vs ${JSON.stringify(box)}`);
  await shot(win, '01-session');
});

await step('title/URL updates flow back and Ctrl+D pins the chat', async () => {
  await main(app, (_e, a) => globalThis.__acc.views.get(a.id).view.webContents.loadURL(a.url), { id: personalTabId, url: `${base}/chat/abc` });
  await until(async () => (await win.locator(`[data-tab-id="${personalTabId}"]`).first().textContent())?.includes('Chat abc'), 'title Chat abc');
  await win.keyboard.press('Control+KeyD');
  await until(async () => (await win.locator('[data-testid="pinned-row"]').count()) === 1, 'pinned row');
});

await step('composer pastes a rendered prompt into the focused field (no Enter)', async () => {
  await win.keyboard.press('Control+Period');
  await win.waitForSelector('[data-testid="right-drawer"]');
  await win.fill('[data-testid="composer-body"]', 'Hello {{name|world}}, line two');
  await win.click('[data-testid="composer-dispatch"]');
  await until(async () => (await toasts(win)).includes('Pasted into'), 'paste toast');
  const value = await until(
    () => main(app, (_e, id) => globalThis.__acc.views.get(id).view.webContents.executeJavaScript('document.querySelector("#composer").value'), personalTabId),
    'textarea value',
  );
  assert(value === 'Hello world, line two', `textarea had ${JSON.stringify(value)}`);
  const data = await boot(win);
  assert(data.history[0]?.action === 'dispatched' && data.history[0].targets[0]?.result === 'pasted', JSON.stringify(data.history[0]));
});

await step('a second profile gets its own cookie jar', async () => {
  await win.click('[data-testid="rail-new-session"]');
  await win.getByRole('button', { name: 'Work', exact: true }).click();
  await win.click(`[data-testid="new-session-${fixture.slug}"]`);
  await until(async () => (await win.locator('[data-testid="tab-row"]').count()) === 2, 'two tabs');
  workTabId = await win.locator('[data-testid="tab-row"]').nth(1).getAttribute('data-tab-id');
  await until(() => main(app, (_e, id) => !!globalThis.__acc.views.get(id)?.attached, workTabId), 'work view attached');
  const jars = await main(app, async ({ session }, ids) => {
    const out = [];
    for (const id of ids) {
      const mv = globalThis.__acc.views.get(id);
      const cookies = await session.fromPartition(mv.partition).cookies.get({ name: 'acc_test' });
      out.push({ partition: mv.partition, values: cookies.map((c) => c.value) });
    }
    return out;
  }, [personalTabId, workTabId]);
  assert(jars[0].partition !== jars[1].partition, 'partitions should differ');
  assert(jars[0].values.length === 1 && jars[1].values.length === 1 && jars[0].values[0] !== jars[1].values[0], JSON.stringify(jars));
});

await step('split view shows two native views side by side', async () => {
  await win.keyboard.press('Control+Backslash');
  const slots = await until(
    () =>
      main(app, () => {
        const s = globalThis.__acc.views.slotState();
        if (!s['pane-0'] || !s['pane-1']) return null;
        const b = (id) => globalThis.__acc.views.get(id)?.view?.getBounds();
        const left = b(s['pane-0']);
        const right = b(s['pane-1']);
        // Side by side, not overlapping.
        return left && right && right.x >= left.x + left.width - 1 ? { left, right } : null;
      }),
    'two views side by side',
  );
  const box1 = await win.locator('[data-testid="slot-pane-1"]').boundingBox();
  assert(Math.abs(slots.right.x - box1.x) <= 1 && Math.abs(slots.right.width - box1.width) <= 1, `right bounds ${JSON.stringify(slots.right)} vs ${JSON.stringify(box1)}`);
  await shot(win, '02-split');
});

await step('command palette swaps native views for snapshots and back', async () => {
  await win.keyboard.press('Control+KeyK');
  await win.waitForSelector('[data-testid="command-palette"]');
  await until(() => main(app, () => globalThis.__acc.views.areViewsVisible() === false), 'views hidden under overlay');
  await win.fill('[data-testid="palette-input"]', 'split');
  await win.screenshot({ path: path.join(outDir, '03-palette.png') });
  await win.keyboard.press('Escape');
  await until(() => main(app, () => globalThis.__acc.views.areViewsVisible() === true), 'views visible again');
});

await step('reserved shortcuts work while a provider page has focus', async () => {
  await main(app, () => {
    const id = globalThis.__acc.views.slotState()['pane-0'];
    const wc = globalThis.__acc.views.get(id).view.webContents;
    wc.focus();
    wc.sendInputEvent({ type: 'keyDown', keyCode: 'K', modifiers: ['control'] });
    wc.sendInputEvent({ type: 'keyUp', keyCode: 'K', modifiers: ['control'] });
  });
  await win.waitForSelector('[data-testid="command-palette"]', { timeout: 5000 });
  await win.keyboard.press('Escape');
  await until(() => main(app, () => globalThis.__acc.views.areViewsVisible() === true), 'views visible again');
  // A normal key still reaches the page.
  const typed = await main(app, async () => {
    const id = globalThis.__acc.views.slotState()['pane-0'];
    const wc = globalThis.__acc.views.get(id).view.webContents;
    wc.focus(); // closing the palette returned focus to the shell
    await wc.executeJavaScript('document.querySelector("#composer").value = ""; document.querySelector("#composer").focus()');
    wc.sendInputEvent({ type: 'keyDown', keyCode: 'Q' });
    wc.sendInputEvent({ type: 'char', keyCode: 'q' });
    wc.sendInputEvent({ type: 'keyUp', keyCode: 'Q' });
    await new Promise((r) => setTimeout(r, 200));
    return wc.executeJavaScript('document.querySelector("#composer").value');
  });
  assert(typed === 'q', `page should receive normal keys, got ${JSON.stringify(typed)}`);
});

await step('hibernate and wake keep the chat URL', async () => {
  await win.click('[data-testid="pane-header-0"]');
  const leftId = await main(app, () => globalThis.__acc.views.slotState()['pane-0']);
  await win.keyboard.press('Control+Shift+KeyH');
  await win.waitForSelector('[data-testid="hibernated-card"]');
  const gone = await main(app, (_e, id) => globalThis.__acc.views.get(id).view === null, leftId);
  assert(gone, 'webContents should be closed');
  await win.click('[data-testid="wake-button"]');
  const url = await until(
    () => main(app, (_e, id) => globalThis.__acc.views.get(id)?.view?.webContents.getURL() || null, leftId),
    'woken view URL',
  );
  const expected = leftId === personalTabId ? `${base}/chat/abc` : `${base}/`;
  assert(url === expected, `woke at ${url}, expected ${expected}`);
});

await step('memory guard hibernates the least recently used background tab', async () => {
  await win.keyboard.press('Control+Backslash'); // close split: right pane's tab goes to the background
  await win.evaluate(() => window.acc.invoke('settings.update', { hibernation: { maxLiveViews: 1 } }));
  const hibernated = await until(async () => {
    const ids = await main(app, () => globalThis.__acc.guard.run({ graceMs: 0, inputGraceMs: 0 }));
    return ids.length ? ids : null;
  }, 'guard picks a tab');
  await until(async () => (await win.locator(`[data-tab-id="${hibernated[0]}"]`).first().getAttribute('data-state')) === 'hibernated', 'row shows hibernated');
  await win.evaluate(() => window.acc.invoke('settings.update', { hibernation: { maxLiveViews: 4 } }));
});

await step('fallback cards: unreachable local server and external provider', async () => {
  const data = await boot(win);
  const down = data.providers.find((p) => p.name === 'Local Down');
  const chai = data.providers.find((p) => p.slug === 'chai');
  await win.click('[data-testid="rail-new-session"]');
  await win.click(`[data-testid="new-session-${down.slug}"]`);
  const card = win.locator('[data-testid="fallback-card"]');
  await card.waitFor();
  assert((await card.getAttribute('data-kind')) === 'load-failed', 'load-failed card');
  assert((await card.textContent()).includes('Is the local AI server running?'), 'loopback hint');
  await shot(win, '04-fallback');
  // Start the "local AI server": the automatic retry should bring the page back on its own.
  const late = http.createServer((_req, res) => {
    res.writeHead(200, { 'content-type': 'text/html' });
    res.end(page('Local AI is up'));
  });
  await new Promise((r) => late.listen(downPort, '127.0.0.1', r));
  await until(async () => (await win.locator('[data-testid="stage-0"]').getAttribute('data-stage')) === 'live', 'auto-retry recovers', 20_000);
  late.close();
  await win.click('[data-testid="rail-new-session"]');
  await win.click(`[data-testid="new-session-${chai.slug}"]`);
  await until(async () => (await card.getAttribute('data-kind')) === 'external', 'external card');
});

await step('close and reopen a tab', async () => {
  const before = await win.locator('[data-testid="tab-row"]').count();
  await win.keyboard.press('Control+KeyW');
  await until(async () => (await win.locator('[data-testid="tab-row"]').count()) === before - 1, 'tab closed');
  await win.keyboard.press('Control+Shift+KeyT');
  await until(async () => (await win.locator('[data-testid="tab-row"]').count()) === before, 'tab reopened');
});

await step('context note attaches to the focused chat and saves', async () => {
  await win.locator(`[data-tab-id="${personalTabId}"]`).first().click();
  await win.keyboard.press('Control+Shift+Digit2');
  await win.click('[data-testid="new-note"]');
  await win.fill('[data-testid="note-body"]', '# Findings\n- grounding test');
  await until(async () => {
    const data = await boot(win);
    return data.notes.find((n) => n.bodyMd.includes('grounding test') && n.scope === 'chat' && n.chatKey === `${base}/chat/abc`);
  }, 'note saved with chat key');
  const hits = await main(app, () => globalThis.__acc.repo.search('grounding'));
  assert(hits.some((h) => h.kind === 'note'), `FTS search: ${JSON.stringify(hits)}`);
  await shot(win, '05-notes');
});

await step('layout, tabs, pins and notes survive a restart', async () => {
  await win.waitForTimeout(800); // let debounced layout writes land
  await app.close();
  ({ app, win } = await launch());
  const data = await boot(win);
  assert(data.tabs.length >= 3 && data.pinnedChats.length === 1 && data.notes.length === 1, JSON.stringify({ t: data.tabs.length, p: data.pinnedChats.length, n: data.notes.length }));
  assert((await win.locator('[data-testid="right-drawer"]').count()) === 1, 'drawer stays open after restart');
  await until(async () => (await win.locator('[data-testid="tab-row"][data-state="active"]').count()) >= 1, 'a pane tab wakes on start');
});

await step('no renderer console errors', async () => {
  const relevant = consoleErrors.filter((e) => !/ERR_CONNECTION_REFUSED|Failed to load resource/.test(e));
  assert(relevant.length === 0, relevant.join('\n'));
});

await app.close().catch(() => undefined);
server.close();
fs.rmSync(userData, { recursive: true, force: true });

const failed = results.filter((r) => !r.ok);
fs.writeFileSync(path.join(outDir, 'results.json'), JSON.stringify(results, null, 2));
console.log(`\n${results.length - failed.length}/${results.length} passed. Screenshots in ${outDir}`);
process.exit(failed.length ? 1 : 0);
