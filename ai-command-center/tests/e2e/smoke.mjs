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
<div id="answer"><p>The answer is <strong>forty-two</strong>.</p><pre><code>print("hi")</code></pre></div>
<textarea id="composer" autofocus placeholder="Message the fixture AI"></textarea></main>
<script>window.__keys = []; addEventListener('keydown', (e) => window.__keys.push((e.ctrlKey ? 'Ctrl+' : '') + e.code));</script>
</body></html>`;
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
  // A hidden window sometimes has no fresh frame to hand over; ask for a full repaint and retry once.
  // Screenshots are for people to look at, not assertions, so a missing one never fails the step.
  try {
    for (let attempt = 0; ; attempt++) {
      try {
        await app.evaluate(() => globalThis.__acc.win.webContents.invalidate());
        await win.screenshot({ path: path.join(outDir, `${name}.png`), timeout: 8_000 });
        break;
      } catch (err) {
        if (attempt === 1) {
          console.log(`        (screenshot ${name} skipped: ${String(err?.message ?? err).split('\n')[0]})`);
          break;
        }
      }
    }
  } finally {
    await win.evaluate(() => document.querySelectorAll('img[data-e2e]').forEach((i) => i.remove()));
  }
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

/* ── Stage 3 ───────────────────────────────────────────────────────── */

const selectIn = (id, selector) =>
  main(app, async (_e, a) => {
    const wc = globalThis.__acc.views.get(a.id).view.webContents;
    await wc.executeJavaScript(
      `(() => { const r = document.createRange(); r.selectNodeContents(document.querySelector(${JSON.stringify(a.selector)})); const s = getSelection(); s.removeAllRanges(); s.addRange(r); })()`,
    );
  }, { id, selector });
const keyInPage = (id, keyCode, modifiers) =>
  main(app, (_e, a) => {
    const wc = globalThis.__acc.views.get(a.id).view.webContents;
    wc.focus();
    wc.sendInputEvent({ type: 'keyDown', keyCode: a.keyCode, modifiers: a.modifiers });
    wc.sendInputEvent({ type: 'keyUp', keyCode: a.keyCode, modifiers: a.modifiers });
  }, { id, keyCode, modifiers });
let shortcutClip;

await step('Ctrl+Shift+S in a page saves the selection as a Markdown clip and puts the clipboard back', async () => {
  await win.locator(`[data-tab-id="${personalTabId}"]`).first().click();
  await until(() => main(app, (_e, id) => !!globalThis.__acc.views.get(id)?.attached, personalTabId), 'personal view live');
  const prior = await main(app, ({ clipboard }) => clipboard.readText());
  try {
    await main(app, async ({ clipboard }) => clipboard.writeText('what the user had copied'));
    await selectIn(personalTabId, '#answer');
    await keyInPage(personalTabId, 'S', ['control', 'shift']);
    shortcutClip = await until(async () => (await boot(win)).clips.find((c) => c.bodyText.includes('forty-two')), 'clip saved');
    assert(shortcutClip.captureMethod === 'shortcut' && shortcutClip.chatKey === `${base}/chat/abc`, JSON.stringify(shortcutClip));
    assert(shortcutClip.bodyMd?.includes('**forty-two**') && shortcutClip.bodyMd.includes('```'), `markdown: ${JSON.stringify(shortcutClip.bodyMd)}`);
    const after = await main(app, ({ clipboard }) => clipboard.readText());
    assert(after === 'what the user had copied', `clipboard not restored: ${JSON.stringify(after)}`);
  } finally {
    await main(app, async ({ clipboard }, text) => clipboard.writeText(text), prior);
  }
});

await step('clips panel: tags and a note save, and the context-menu path focuses the note', async () => {
  await win.keyboard.press('Control+Shift+Digit3');
  const card = win.locator(`[data-clip-id="${shortcutClip.id}"]`);
  await card.click();
  await win.fill('[data-testid="clip-tags-input"]', 'answers, #demo');
  await win.locator('[data-testid="clip-tags-input"]').press('Enter');
  await win.fill('[data-testid="clip-note"]', 'verify with a second model');
  await win.locator('[data-testid="clip-tags-input"]').focus();
  await until(async () => {
    const c = (await boot(win)).clips.find((x) => x.id === shortcutClip.id);
    return c?.note === 'verify with a second model' && c.tags.join() === 'answers,demo';
  }, 'tags and note saved');
  await shot(win, '06-clips');
  // "Save selection to Clips with a note…" from the page's context menu runs this path.
  await selectIn(personalTabId, 'h1');
  await main(app, (_e, id) => globalThis.__acc.views.clipSelection(id, 'context-menu', true, ''), personalTabId);
  await until(async () => (await boot(win)).clips.some((c) => c.captureMethod === 'context-menu' && c.bodyText.startsWith('Chat abc')), 'context-menu clip');
  await until(async () => (await win.evaluate(() => document.activeElement?.getAttribute('data-testid'))) === 'clip-note', 'note editor focused');
});

await step('global search (Ctrl+Shift+F) finds notes and clips and opens the hit', async () => {
  await win.keyboard.press('Control+Shift+KeyF');
  await win.waitForSelector('[data-testid="command-palette"][data-mode="search"]');
  await win.fill('[data-testid="palette-input"]', 'grounding');
  await win.locator('[data-testid="search-hit"][data-kind="note"]').first().waitFor();
  await win.fill('[data-testid="palette-input"]', 'second model');
  await win.locator('[data-testid="search-hit"][data-kind="clip"]').first().waitFor();
  assert((await win.locator('[data-testid="search-hit"] mark').count()) >= 1, 'hits are highlighted');
  await win.screenshot({ path: path.join(outDir, '07-search.png') });
  await win.keyboard.press('Enter');
  await win.locator(`[data-clip-id="${shortcutClip.id}"] [data-testid="clip-note"]`).waitFor();
});

await step('folders: drag a tab in, collapse hides it from Alt+N, arrow keys expand it', async () => {
  await win.click('[data-testid="new-folder"]');
  await win.fill('[data-testid="folder-name-input"]', 'Research');
  await win.keyboard.press('Enter');
  const folderRow = win.locator('[data-testid="folder-row"]', { hasText: 'Research' });
  await folderRow.waitFor();
  await win.locator(`[data-tab-id="${workTabId}"]`).first().dragTo(folderRow);
  await until(async () => (await boot(win)).tabs.find((t) => t.id === workTabId)?.folderId, 'tab moved into the folder');
  await folderRow.click(); // collapse
  await until(async () => (await win.locator(`[data-tab-id="${workTabId}"]`).count()) === 0, 'collapsed folder hides its tab');
  assert((await win.locator(`[data-tab-id="${personalTabId}"]`).first().textContent()).includes('1'), 'loose tabs renumber from 1');
  await folderRow.focus();
  await win.keyboard.press('ArrowRight');
  await until(async () => (await folderRow.getAttribute('aria-expanded')) === 'true', 'ArrowRight expands');
  await win.keyboard.press('ArrowDown');
  assert((await win.evaluate(() => document.activeElement?.getAttribute('data-tab-id'))) === workTabId, 'ArrowDown moves into the folder');
  await shot(win, '08-folders');
});

await step('favorites: star a session, its tile brings that session back', async () => {
  const row = win.locator(`[data-tab-id="${personalTabId}"]`).first();
  await row.hover();
  await row.getByRole('button', { name: 'Add this session to favorites' }).click();
  const tile = win.locator('[data-testid="favorite-tile"]');
  await tile.first().waitFor();
  await win.locator(`[data-tab-id="${workTabId}"]`).first().click();
  await until(() => main(app, (_e, id) => globalThis.__acc.views.slotState()['pane-0'] === id, workTabId), 'work tab shown');
  await tile.first().click();
  await until(() => main(app, (_e, id) => globalThis.__acc.views.slotState()['pane-0'] === id, personalTabId), 'favorite opened the personal session');
});

await step('rebinding: new key works in the shell and in pages, conflicts are caught, keys can go to pages', async () => {
  await win.click('[data-testid="rail-settings"]');
  const row = win.locator('[data-testid="shortcut-split.toggle"]');
  await row.locator('[data-testid="shortcut-change"]').click();
  await win.keyboard.press('Control+Shift+KeyY');
  await until(async () => (await boot(win)).settings.shortcuts.overrides['split.toggle']?.[0] === 'Mod+Shift+KeyY', 'override saved');
  // Taking a key another shortcut uses asks first, and the palette doesn't open while recording.
  await row.locator('[data-testid="shortcut-change"]').click();
  await win.keyboard.press('Control+KeyK');
  await win.waitForSelector('[data-testid="shortcut-conflict"]');
  assert((await win.locator('[data-testid="command-palette"]').count()) === 0, 'palette must not open while recording');
  await row.getByRole('button', { name: 'Cancel' }).click();
  const splitOn = async () => (await win.locator('[data-testid="split-toggle"]').getAttribute('aria-pressed')) === 'true';
  const before = await splitOn();
  await win.keyboard.press('Control+Backslash');
  await win.waitForTimeout(200);
  assert((await splitOn()) === before, 'the old key no longer toggles split');
  await win.click('[data-testid="pane-header-0"]').catch(() => undefined);
  await win.locator(`[data-tab-id="${personalTabId}"]`).first().click();
  await keyInPage(personalTabId, 'Y', ['control', 'shift']);
  await until(async () => (await splitOn()) !== before, 'the new key works inside the AI page');
  if (await splitOn()) await win.keyboard.press('Control+Shift+KeyY');
  // Hand Ctrl+K to AI pages: the page gets it, the palette stays shut; the always-on key still works.
  await win.click('[data-testid="rail-settings"]');
  await win.locator('[data-testid="shortcut-palette.open"]').getByRole('checkbox').check();
  await until(async () => (await boot(win)).settings.shortcuts.passthrough.includes('palette.open'), 'passthrough saved');
  await win.locator(`[data-tab-id="${personalTabId}"]`).first().click();
  await until(() => main(app, (_e, id) => globalThis.__acc.views.slotState()['pane-0'] === id, personalTabId), 'personal tab shown');
  await keyInPage(personalTabId, 'K', ['control']);
  const keys = await until(
    () => main(app, (_e, id) => globalThis.__acc.views.get(id).view.webContents.executeJavaScript('window.__keys.includes("Ctrl+KeyK")'), personalTabId),
    'page received Ctrl+K',
  );
  assert(keys && (await win.locator('[data-testid="command-palette"]').count()) === 0, 'palette stayed shut');
  await keyInPage(personalTabId, 'K', ['control', 'shift']);
  await win.waitForSelector('[data-testid="command-palette"]');
  await win.keyboard.press('Escape');
  await win.click('[data-testid="rail-settings"]');
  await win.click('[data-testid="shortcuts-reset-all"]');
  await until(async () => {
    const s = (await boot(win)).settings.shortcuts;
    return Object.keys(s.overrides).length === 0 && s.passthrough.length === 0;
  }, 'shortcuts reset');
});

await step('export JSON + Markdown, back up, import merges a deleted note back', async () => {
  const dataDir = path.join(userData, 'e2e-data');
  fs.mkdirSync(dataDir, { recursive: true });
  // System dialogs answer from a queue the test fills.
  await main(app, ({ dialog }) => {
    globalThis.__answers = [];
    const next = () => globalThis.__answers.shift() ?? null;
    dialog.showSaveDialog = async () => {
      const p = next();
      return p ? { canceled: false, filePath: p } : { canceled: true, filePath: '' };
    };
    dialog.showOpenDialog = async () => {
      const p = next();
      return p ? { canceled: false, filePaths: [p] } : { canceled: true, filePaths: [] };
    };
  });
  const answer = (p) => main(app, (_e, v) => globalThis.__answers.push(v), p);

  await win.click('[data-testid="rail-settings"]');
  const jsonFile = path.join(dataDir, 'export.json');
  await answer(jsonFile);
  await win.click('[data-testid="export-json"]');
  const doc = await until(() => {
    try {
      return JSON.parse(fs.readFileSync(jsonFile, 'utf8')); // may still be being written
    } catch {
      return null;
    }
  }, 'json written');
  assert(doc.format === 'ai-command-center-export' && doc.version === 1, 'format header');
  assert(doc.data.clips.length >= 2 && doc.data.notes.length === 1 && doc.data.folders.length === 1, 'contents');
  assert(!JSON.stringify(doc).includes('acc_test'), 'no cookies in the export');

  await answer(dataDir);
  await win.click('[data-testid="export-markdown"]');
  // README.md is written last, so its presence means the export is complete.
  const mdRoot = await until(
    () => fs.readdirSync(dataDir).find((n) => n.startsWith('ai-command-center-export-') && fs.existsSync(path.join(dataDir, n, 'README.md'))),
    'markdown export finished',
  );
  const walk = (d) => fs.readdirSync(d, { withFileTypes: true }).flatMap((e) => (e.isDirectory() ? walk(path.join(d, e.name)) : [path.join(d, e.name)]));
  const files = walk(path.join(dataDir, mdRoot)).map((f) => ({ rel: path.relative(path.join(dataDir, mdRoot), f).replaceAll('\\', '/'), text: fs.readFileSync(f, 'utf8') }));
  assert(files.some((f) => f.rel.startsWith('notes/chats/') && f.text.includes('grounding test') && f.text.startsWith('---\nid: ')), 'note file');
  assert(files.some((f) => /^clips\/\d{4}-\d{2}\//.test(f.rel) && f.text.includes('**forty-two**')), 'clip file');
  assert(files.filter((f) => f.rel.startsWith('prompts/')).length === 3, 'prompt files');

  const backupDir = path.join(dataDir, 'backups');
  await answer(backupDir); // first backup asks for a folder
  await win.click('[data-testid="backup-now"]');
  await until(async () => (await win.locator('[data-testid="last-backup"]').textContent())?.includes('never') === false, 'last backup shown');
  const backups = fs.readdirSync(backupDir).filter((n) => /^acc-\d{8}-\d{6}\.sqlite$/.test(n));
  assert(backups.length === 1, `backups: ${backups}`);
  assert((await boot(win)).settings.backup.dir === backupDir, 'backup folder remembered');

  const note = (await boot(win)).notes[0];
  await win.evaluate((id) => window.acc.invoke('notes.delete', { id }), note.id);
  await answer(jsonFile);
  await win.click('[data-testid="import-json"]');
  await until(async () => (await toasts(win)).includes('Imported:'), 'import toast');
  assert((await boot(win)).notes.some((n) => n.id === note.id), 'note is back after import');
});

await step('restore from a backup replaces the data after confirming, then the app restarts', async () => {
  const before = (await boot(win)).clips.length;
  for (const c of (await boot(win)).clips) await win.evaluate((id) => window.acc.invoke('clips.delete', { id }), c.id);
  assert((await boot(win)).clips.length === 0, 'clips deleted');
  const backupDir = path.join(userData, 'e2e-data', 'backups');
  const file = path.join(backupDir, fs.readdirSync(backupDir).find((n) => n.endsWith('.sqlite')));
  await main(app, (_e, f) => globalThis.__answers.push(f), file);
  await win.click('[data-testid="restore-backup"]');
  const dialogText = await win.getByRole('dialog').textContent();
  assert(dialogText.includes(`${before} clip(s)`), `dialog shows what's in the backup: ${dialogText}`);
  const exited = new Promise((r) => app.process().once('exit', r));
  await win.click('[data-testid="confirm-button"]');
  await Promise.race([exited, new Promise((_, rej) => setTimeout(() => rej(new Error('app did not exit')), 10_000))]);
  ({ app, win } = await launch());
  const data = await boot(win);
  assert(data.clips.length === before, `clips restored: ${data.clips.length} of ${before}`);
  assert(fs.readdirSync(path.join(userData, 'backups')).some((n) => n.startsWith('before-restore-')), 'safety copy kept');
});

await step('sign-in refused: the AI moves to a real browser window, and the composer copies for it', async () => {
  // Nothing may open on screen: record browser launches instead of starting Edge.
  await main(app, () => {
    const b = globalThis.__acc.browser;
    globalThis.__launches = [];
    b.spawn = (exe, args) => globalThis.__launches.push({ exe, args });
  });
  const launches = () => main(app, () => globalThis.__launches);
  const original = await main(app, ({ clipboard }) => clipboard.readText());
  try {
    // Teach the fixture site a refusal page, the way Google's lands on /v3/signin/rejected.
    await main(app, (_e, id) => {
      const { sqlite } = globalThis.__acc;
      const caps = JSON.parse(sqlite.prepare('select capabilities from providers where id = ?').get(id).capabilities);
      caps.authBlockedPatterns = ['/signin/rejected$'];
      sqlite.prepare('update providers set capabilities = ? where id = ?').run(JSON.stringify(caps), id);
    }, fixture.id);

    const newTab = async (label) => {
      const before = new Set((await boot(win)).tabs.map((t) => t.id));
      await win.click('[data-testid="rail-new-session"]');
      await win.click(`[data-testid="new-session-${fixture.slug}"]`);
      return until(async () => (await boot(win)).tabs.find((t) => !before.has(t.id)), label);
    };
    const tab = await newTab('new fixture tab');
    await until(() => main(app, (_e, id) => !!globalThis.__acc.views.get(id)?.view, tab.id), 'view live in the app');
    await main(app, (_e, a) => globalThis.__acc.views.get(a.id).view.webContents.loadURL(a.url), { id: tab.id, url: `${base}/v3/signin/rejected` });
    await win.waitForSelector('[data-testid="fallback-card"][data-kind="auth-blocked"]');
    await win.click('[data-testid="auth-use-browser"]');

    const first = await until(async () => (await launches())[0], 'browser launched');
    const dataDirArg = `--user-data-dir=${path.join(userData, 'browser-profiles', `acc-${tab.profileId}`)}`;
    assert(first.args.includes(dataDirArg), `profile's own browser data: ${first.args}`);
    assert(first.args.includes(`--app=${base}/`), `refusal page swapped for the home page: ${first.args}`);
    assert(first.args.includes('--no-first-run') && first.args.some((a) => a.startsWith('--window-size=')), `app window args: ${first.args}`);
    assert(fs.existsSync(dataDirArg.slice('--user-data-dir='.length)), 'browser data folder created');
    await win.waitForSelector('[data-testid="stage-0"][data-stage="browser"]');
    assert((await boot(win)).providers.find((p) => p.id === fixture.id).capabilityOverride?.embedMode === 'browser', 'remembered for this AI');

    // A new session for it opens straight in the browser, with no view inside the app.
    const second = await newTab('browser-mode tab');
    await until(async () => (await launches()).length === 2, 'second launch');
    await win.waitForTimeout(500);
    assert(!(await main(app, (_e, id) => !!globalThis.__acc.views.get(id)?.view, second.id)), 'no in-app view for a browser-mode tab');
    await win.click('[data-testid="browser-open"]');
    await until(async () => (await launches()).length === 3, 'open again from the card');

    // The composer can't paste into another app's window, so it copies the prompt instead.
    await win.click('[data-testid="drawer-tab-composer"]');
    await win.fill('[data-testid="composer-body"]', 'Prompt for the browser window');
    await win.click('[data-testid="composer-dispatch"]');
    await until(async () => (await toasts(win)).includes('paste it in its'), 'copied toast');
    assert((await main(app, ({ clipboard }) => clipboard.readText())) === 'Prompt for the browser window', 'prompt on the clipboard');

    // And back inside the app.
    await win.click('[data-testid="browser-use-app"]');
    await until(() => main(app, (_e, id) => !!globalThis.__acc.views.get(id)?.view, second.id), 'back to a view in the app');
    for (const t of [tab, second]) {
      await win.locator(`[data-tab-id="${t.id}"]`).first().click();
      await win.keyboard.press('Control+KeyW');
      await until(async () => (await win.locator(`[data-tab-id="${t.id}"]`).count()) === 0, 'tab closed');
    }
  } finally {
    await main(app, ({ clipboard }, text) => clipboard.writeText(text), original);
  }
});

await step('layout, tabs, pins and notes survive a restart', async () => {
  // The restored backup was taken with Settings open; show a chat so the restart has one to wake.
  await win.locator('[data-testid="tab-row"]:visible').first().click();
  await until(async () => (await win.locator('[data-testid="tab-row"][data-state="active"]').count()) >= 1, 'a tab shows before restart');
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
