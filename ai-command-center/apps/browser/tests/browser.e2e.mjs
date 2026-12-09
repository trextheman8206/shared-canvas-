import { spawn } from 'node:child_process';
// End-to-end test for AI Command Center Browser: the real Chromium build (headless, so nothing
// shows on screen) with the built extension, against a local fixture "AI site".
// Run after `npm run build -w @acc/browser`:  npm run e2e -w @acc/browser
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';

const here = path.dirname(fileURLToPath(import.meta.url));
const appDir = path.resolve(here, '..');
const extDir = path.join(appDir, 'dist', 'extension');
const chromiumDir = fs.readdirSync(path.join(appDir, '.chromium')).sort().pop();
const exe = process.env.ACC_CHROMIUM ?? path.join(appDir, '.chromium', chromiumDir ?? '', 'chrome-win', 'chrome.exe');
const EXT_ID = 'adkclcpjhikhcjohjlbkjcokimnebhgo';
const outDir = path.join(appDir, 'tests', 'out');
fs.mkdirSync(outDir, { recursive: true });
if (!fs.existsSync(path.join(extDir, 'manifest.json'))) throw new Error('Build the extension first (npm run build -w @acc/browser).');
// The ad blocker, as the app ships it (scripts/fetch-ublock.mjs).
const ublockDir = path.join(appDir, 'release', 'app', 'ublock');
const extDirs = fs.existsSync(path.join(ublockDir, 'manifest.json')) ? `${extDir},${ublockDir}` : extDir;
if (!fs.existsSync(exe)) throw new Error(`Chromium not found at ${exe} (npm run fetch-chromium -w @acc/browser).`);

const cloudDirs = [fs.mkdtempSync(path.join(os.tmpdir(), 'acc-cloud-a-')), fs.mkdtempSync(path.join(os.tmpdir(), 'acc-cloud-b-'))]; // pretend cloud accounts
const oneDrives = [fs.mkdtempSync(path.join(os.tmpdir(), 'acc-od-a-')), fs.mkdtempSync(path.join(os.tmpdir(), 'acc-od-b-'))]; // two pretend OneDrive accounts
/* ── Fixture AI site ─────────────────────────────────────────────── */
const page = (title) => `<!doctype html><html><head><meta charset="utf-8"><title>${title}</title></head><body>
<main><h1>${title}</h1><div id="answer"><p>The answer is <strong>forty-two</strong>.</p><pre><code>print("hi")</code></pre></div>
<textarea id="composer" placeholder="Message the fixture AI"></textarea></main>
<script>window.__enter = 0; addEventListener('keydown', (e) => { if (e.key === 'Enter') window.__enter++; });</script></body></html>`;
const signinPage = (title, field) => `<!doctype html><html><head><meta charset="utf-8"><title>${title}</title></head><body>
<form id="f"><h1>${title}</h1>${field}<button>Continue</button></form>
<script>window.__submits = 0; document.getElementById('f').addEventListener('submit', (e) => { e.preventDefault(); window.__submits++; });</script></body></html>`;
const server = http.createServer((req, res) => {
  res.setHeader('content-type', 'text/html; charset=utf-8');
  if (req.url === '/signin') return res.end(signinPage('Log in', '<input type="email" name="email" placeholder="Email address">'));
  if (req.url === '/verify') return res.end(signinPage('Enter your code', '<input name="code" autocomplete="one-time-code" inputmode="numeric">'));
  // A pretend sign-in: an http-only session cookie plus something in local storage.
  if (req.url?.startsWith('/login/')) {
    const who = req.url.slice(7);
    res.setHeader('set-cookie', `who=${who}; Path=/; HttpOnly`);
    return res.end(`<!doctype html><title>Signed in</title><script>localStorage.setItem('pref', '${who}-pref')</script>`);
  }
  if (req.url === '/ads') return res.end(`<!doctype html><title>Ads test</title><h1>Page with ads</h1>
<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js"></script>
<img src="https://ad.doubleclick.net/ddm/ad/banner.gif" alt="">`);  if (req.url === '/ai-form') return res.end(signinPage('AI form', '<input type="email" name="email" placeholder="Email address">'));
  if (req.url === '/pw') return res.end(signinPage('Password', '<input type="password" name="pw" placeholder="Password">'));  if (req.url === '/thread') {
    return res.end(`<!doctype html><title>Thread about tea</title><main>
<div data-message-author-role="user"><p>How do I brew green tea?</p></div>
<div data-message-author-role="assistant"><p>Use water at <strong>80°C</strong> for two minutes.</p></div>
<div data-message-author-role="user"><p>And black tea?</p></div>
<div data-message-author-role="assistant"><ul><li>Boiling water</li><li>Four minutes</li></ul></div>
</main>`);
  }  if (req.url === '/account') {
    const who = /(?:^|; )who=([^;]+)/.exec(req.headers.cookie ?? '')?.[1] ?? 'signed out';
    return res.end(`<!doctype html><title>Account</title><h1 id="who">${who}</h1><p id="pref"></p><script>document.getElementById('pref').textContent = localStorage.getItem('pref') || 'none'</script>`);
  }
  res.end(page(req.url?.startsWith('/chat/') ? `Chat ${req.url.slice(6)}` : 'Fixture Home'));
});
await new Promise((r) => server.listen(0, '127.0.0.1', r));
const base = `http://127.0.0.1:${server.address().port}`;

/* ── Harness ─────────────────────────────────────────────────────── */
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
const assert = (c, m) => {
  if (!c) throw new Error(m);
};
async function until(fn, msg, timeout = 10_000) {
  const end = Date.now() + timeout;
  let last;
  while (Date.now() < end) {
    last = await fn().catch(() => null);
    if (last) return last;
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error(`Timed out: ${msg} (last: ${JSON.stringify(last)})`);
}

const userData = fs.mkdtempSync(path.join(os.tmpdir(), 'acc-browser-e2e-'));

/* ── Stand-in Quiet Post (native messaging host), registered only for this run ── */
// Its own name, so the test never touches the real Quiet Post registration (com.quietpost.signin).
const HOST_NAME = 'com.quietpost.signin.e2e';
const HOST_KEY = `HKCU\\Software\\Chromium\\NativeMessagingHosts\\${HOST_NAME}`;
const hostDir = fs.mkdtempSync(path.join(os.tmpdir(), 'acc-qp-host-'));
const qpState = path.join(hostDir, 'state.json');
fs.writeFileSync(qpState, JSON.stringify({ addresses: ['tman@tar2077.test', 'second@tar2077.test'], messages: [] }));
fs.writeFileSync(path.join(hostDir, 'host.cmd'), `@echo off\r\n"${process.execPath}" "${path.join(here, 'fake-quietpost-host.mjs')}" %*\r\n`);
fs.writeFileSync(
  path.join(hostDir, 'host.json'),
  JSON.stringify({ name: HOST_NAME, description: 'test', path: path.join(hostDir, 'host.cmd'), type: 'stdio', allowed_origins: [`chrome-extension://${EXT_ID}/`] }),
);
let previousHost = null;
try {
  previousHost = execFileSync('reg', ['query', HOST_KEY, '/ve'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).match(/REG_SZ\s+(.+)/)?.[1]?.trim() ?? null;
} catch {
  previousHost = null;
}
execFileSync('reg', ['add', HOST_KEY, '/ve', '/t', 'REG_SZ', '/d', path.join(hostDir, 'host.json'), '/f'], { stdio: 'ignore' });

/* ── The real launcher as the accounts helper, also under a test-only name ── */
const ACCOUNTS_HOST = 'com.aicommandcenter.browser.e2e';
const ACCOUNTS_KEY = `HKCU\\Software\\Chromium\\NativeMessagingHosts\\${ACCOUNTS_HOST}`;
const releaseApp = path.join(appDir, 'release', 'app');
const launcherExe = path.join(releaseApp, 'AI Command Center Browser.exe');
const haveLauncher = fs.existsSync(launcherExe);
// "Open in another account" starts the launcher's Chromium: point it at the one under test.
const chromiumLink = path.join(releaseApp, 'chromium');
if (haveLauncher && !fs.existsSync(chromiumLink)) execFileSync('cmd', ['/c', 'mklink', '/J', chromiumLink, path.dirname(exe)], { stdio: 'ignore' });
if (haveLauncher) {
  fs.writeFileSync(
    path.join(hostDir, 'accounts.json'),
    JSON.stringify({ name: ACCOUNTS_HOST, description: 'test', path: launcherExe, type: 'stdio', allowed_origins: [`chrome-extension://${EXT_ID}/`] }),
  );
  execFileSync('reg', ['add', ACCOUNTS_KEY, '/ve', '/t', 'REG_SZ', '/d', path.join(hostDir, 'accounts.json'), '/f'], { stdio: 'ignore' });
}
const restoreHost = () => {
  if (previousHost) execFileSync('reg', ['add', HOST_KEY, '/ve', '/t', 'REG_SZ', '/d', previousHost, '/f'], { stdio: 'ignore' });
  else execFileSync('reg', ['delete', HOST_KEY, '/f'], { stdio: 'ignore' });
  if (haveLauncher) {
    try {
      execFileSync('reg', ['delete', ACCOUNTS_KEY, '/f'], { stdio: 'ignore' });
    } catch {}
    // Remove only the link, never what it points at.
    if (fs.existsSync(chromiumLink) && fs.lstatSync(chromiumLink).isSymbolicLink()) execFileSync('cmd', ['/c', 'rmdir', chromiumLink], { stdio: 'ignore' });
  }
};

const ctx = await chromium.launchPersistentContext(userData, {
  executablePath: exe,
  headless: true,
  acceptDownloads: true,
  viewport: { width: 1280, height: 860 },
  env: { ...process.env, QP_FAKE_STATE: qpState, ACC_BROWSER_USER_DATA: userData, ACC_TEST_OPEN_LOG: path.join(hostDir, 'opened.txt'), ACC_TEST_CLOUD_DIRS: [...cloudDirs, ...oneDrives.map((d) => `onedrive=${d}`)].join(';'), ACC_TEST_BROWSERS: `edge|Microsoft Edge|${process.env.ComSpec};firefox-test|Firefox|${process.env.ComSpec}` },
  args: [`--disable-extensions-except=${extDirs}`, `--load-extension=${extDirs}`, '--no-default-browser-check'],
});
const errors = [];
const watch = (p) => {
  p.on('pageerror', (e) => errors.push(`${p.url()}: ${e}`));
  p.on('console', (m) => m.type() === 'error' && p.url().startsWith('chrome-extension://') && errors.push(`${p.url()}: ${m.text()}`));
};
ctx.on('page', watch);
let sw = ctx.serviceWorkers().find((w) => w.url().includes(EXT_ID));
const store = (key) => sw.evaluate((k) => chrome.storage.local.get(k).then((v) => v[k]), key);
const ext = (file) => `chrome-extension://${EXT_ID}/${file}`;

console.log(`Chromium: ${exe}\nFixture on ${base}`);

await step('Chromium loads the built-in extension with its fixed id, and starter prompts are there', async () => {
  sw ??= await ctx.waitForEvent('serviceworker', { timeout: 15_000 });
  // Talk to the stand-in Quiet Post, not the real one.
  await sw.evaluate(
    (hosts) => chrome.storage.local.get('settings').then((v) => chrome.storage.local.set({ settings: { ...(v.settings ?? {}), quietpostHost: hosts[0], accountsHost: hosts[1] } })),
    [HOST_NAME, ACCOUNTS_HOST],
  );
  assert(sw.url() === ext('background.js'), sw.url());
  const templates = await until(() => store('templates'), 'starter prompts');
  assert(templates.length === 3, `templates: ${templates.length}`);
});

await step('it is a real Chromium: no Electron in its identity, Google sign-in page opens', async () => {
  const p = await ctx.newPage();
  await p.goto('https://accounts.google.com/', { waitUntil: 'domcontentloaded', timeout: 30_000 });
  const ua = await p.evaluate(() => navigator.userAgent);
  const brands = await p.evaluate(() => navigator.userAgentData.brands.map((b) => b.brand));
  assert(!/Electron/i.test(ua) && brands.includes('Chromium'), `${ua} ${brands}`);
  assert(/Sign in/i.test(await p.title()), await p.title());
  await p.close();
});

await step('the new tab page is ours: search box and AI tiles', async () => {
  const p = await ctx.newPage();
  await p.goto('chrome://newtab/');
  await p.waitForSelector('[data-testid="newtab-search"]', { timeout: 10_000 });
  assert((await p.locator('[data-testid^="newtab-ai-"]').count()) >= 8, 'AI tiles');
  await p.screenshot({ path: path.join(outDir, '01-newtab.png') });
  await p.fill('[data-testid="newtab-search"]', `${base}/chat/abc`);
  await p.keyboard.press('Enter');
  await until(async () => p.url() === `${base}/chat/abc`, 'address opened in the same tab');
  await p.close();
});

const fixture = await ctx.newPage();
await fixture.goto(`${base}/chat/abc`);
await fixture.bringToFront();
const panel = await ctx.newPage();
await panel.goto(ext('sidepanel.html'));
await panel.waitForSelector('[data-testid="home"]');

await step('add your own AI with the "+" bubble; the panel knows which page and AI you are on', async () => {
  await panel.click('[data-testid="add-ai-tile"]');
  await panel.fill('[data-testid="add-ai-name"]', 'Fixture');
  await panel.waitForSelector('text=isn\'t in my list');
  await panel.fill('[data-testid="add-ai-address"]', base); // on this computer: added without a check
  await panel.click('[data-testid="add-ai-check"]');
  await until(async () => (await store('customProviders'))?.length === 1, 'custom AI saved');
  await panel.waitForSelector('[data-testid="ai-tile-' + (await store('customProviders'))[0].slug + '"]');
  const card = await until(async () => (await panel.locator('[data-testid="current-page"]').textContent())?.includes('Fixture') && panel.locator('[data-testid="current-page"]').textContent(), 'current page card');
  assert(card.includes('Chat abc'), card);
  await panel.screenshot({ path: path.join(outDir, '02-panel-home.png') });
});

await step('composer pastes a filled-in prompt into the page and never presses Enter', async () => {
  await panel.click('[data-testid="tab-composer"]');
  await panel.fill('[data-testid="composer-body"]', 'Hello {{name|world}}, line two');
  await panel.click('[data-testid="composer-paste"]');
  const value = await until(() => fixture.evaluate(() => document.querySelector('#composer').value || null), 'text in the page');
  assert(value === 'Hello world, line two', value);
  assert((await fixture.evaluate(() => window.__enter)) === 0, 'Enter was pressed');
  const history = await until(() => store('history'), 'history');
  assert(history[0].body === 'Hello world, line two' && history[0].action === 'dispatched', JSON.stringify(history[0]));
});

await step('saving a selection makes a Markdown clip from the right AI; tags and note save', async () => {
  await fixture.evaluate(() => {
    const r = document.createRange();
    r.selectNodeContents(document.querySelector('#answer'));
    getSelection().removeAllRanges();
    getSelection().addRange(r);
  });
  const tabId = await sw.evaluate((u) => chrome.tabs.query({ url: `${u}/*` }).then((t) => t[0].id), base);
  const clip = await sw.evaluate((id) => globalThis.__accSaveClip(id), tabId);
  assert(clip && clip.bodyMd?.includes('**forty-two**') && clip.bodyMd.includes('```'), JSON.stringify(clip));
  const custom = (await store('customProviders'))[0];
  assert(clip.sourceProviderId === custom.id && clip.sourceTitle === 'Chat abc', JSON.stringify(clip));
  await panel.click('[data-testid="tab-clips"]');
  const card = panel.locator('[data-testid="clip-card"]').first();
  await card.waitFor();
  await card.locator('[data-testid="clip-tags"]').fill('answers, Demo');
  await card.locator('[data-testid="clip-tags"]').press('Enter');
  await card.locator('[data-testid="clip-note"]').fill('verify with a second model');
  await panel.click('[data-testid="tab-clips"]'); // blur saves the note
  const saved = await until(async () => {
    const c = (await store('clips'))[0];
    return c.tags.join() === 'answers,demo' && c.note === 'verify with a second model' && c;
  }, 'tags and note saved');
  assert(saved, 'saved');
  await panel.screenshot({ path: path.join(outDir, '03-clips.png') });
});

await step('a note is kept with this chat, and the chat can be pinned', async () => {
  await panel.click('[data-testid="tab-notes"]');
  await panel.click('[data-testid="note-new"]');
  await panel.fill('[data-testid="note-title"]', 'grounding test');
  await panel.fill('[data-testid="note-body"]', 'Remember to **cite** sources.');
  const note = await until(async () => (await store('notes'))?.find((n) => n.title === 'grounding test' && n.bodyMd.includes('cite')), 'note saved');
  assert(note.chatKey === `${base}/chat/abc` && note.scope === 'chat', JSON.stringify(note));
  await panel.click('[data-testid="tab-home"]');
  await panel.click('[data-testid="pin-chat"]');
  const pins = await until(async () => (await store('pinned'))?.length === 1 && store('pinned'), 'pinned');
  assert(pins[0].url === `${base}/chat/abc`, JSON.stringify(pins));
});

await step('search finds notes, clips and prompts', async () => {
  await panel.click('[data-testid="tab-search"]');
  await panel.fill('[data-testid="search-input"]', 'forty');
  await panel.waitForSelector('[data-testid="search-hit"][data-kind="clip"]');
  await panel.fill('[data-testid="search-input"]', 'grounding');
  await panel.waitForSelector('[data-testid="search-hit"][data-kind="note"]');
  await panel.fill('[data-testid="search-input"]', 'code review');
  await panel.waitForSelector('[data-testid="search-hit"][data-kind="prompt"]');
  await panel.locator('[data-testid="search-hit"][data-kind="prompt"]').first().click();
  await until(async () => (await panel.locator('[data-testid="composer-body"]').inputValue()).startsWith('Review this'), 'prompt opened in the composer');
});

await step('export, then import a desktop-app export (notes, clips, prompts come over)', async () => {
  await panel.click('[data-testid="tab-settings"]');
  const [download] = await Promise.all([panel.waitForEvent('download'), panel.click('[data-testid="export-json"]')]);
  const file = path.join(outDir, 'export.json');
  await download.saveAs(file);
  const doc = JSON.parse(fs.readFileSync(file, 'utf8'));
  assert(doc.format === 'ai-command-center-export' && doc.data.clips.length === 1 && doc.data.notes.length === 1, 'export contents');

  const desktop = {
    format: 'ai-command-center-export',
    version: 1,
    exportedAt: Date.now(),
    data: {
      providers: [{ id: '01DESKTOPCLAUDE', slug: 'claude', kind: 'builtin', homeUrl: 'https://claude.ai/new' }],
      notes: [{ id: '01DESKTOPNOTE', title: 'from the desktop app', bodyMd: 'hello', scope: 'chat', providerId: '01DESKTOPCLAUDE', chatKey: 'https://claude.ai/chat/x', tags: [], archived: false, createdAt: 1, updatedAt: 2 }],
      clips: [{ id: '01DESKTOPCLIP', bodyText: 'desktop clip', bodyMd: null, sourceProviderId: '01DESKTOPCLAUDE', sourceUrl: 'https://claude.ai/chat/x', tags: ['old'], note: null, favorite: true, createdAt: 1, updatedAt: 2 }],
      promptTemplates: [],
      promptHistory: [],
      pinnedChats: [{ id: '01DESKTOPPIN', providerId: '01DESKTOPCLAUDE', url: 'https://claude.ai/chat/x', title: 'Old chat', createdAt: 1 }],
    },
  };
  const importFile = path.join(outDir, 'desktop-export.json');
  fs.writeFileSync(importFile, JSON.stringify(desktop));
  await panel.setInputFiles('[data-testid="import-file"]', importFile);
  await until(async () => (await panel.locator('[data-testid="toast"]').textContent())?.includes('Imported'), 'import toast');
  const notes = await store('notes');
  const clips = await store('clips');
  assert(notes.some((n) => n.id === '01DESKTOPNOTE' && n.providerId === 'claude'), 'desktop note with its AI mapped');
  assert(clips.some((c) => c.id === '01DESKTOPCLIP' && c.sourceProviderId === 'claude' && c.favorite), 'desktop clip');
  assert((await store('pinned')).some((p) => p.url === 'https://claude.ai/chat/x'), 'desktop pin');
});

await step('sign in with Quiet Post: fills your address, shows the code Quiet Post got, pastes it (never submits)', async () => {
  await fixture.goto(`${base}/signin`);
  await fixture.bringToFront();
  await panel.click('[data-testid="tab-home"]');
  const card = panel.locator('[data-testid="qp-card"]');
  await card.waitFor({ timeout: 10_000 });
  await card.locator('[data-testid="qp-fill-email"]').click();
  await until(async () => (await fixture.inputValue('input[type="email"]')) === 'tman@tar2077.test', 'address filled in');
  await card.locator('[data-testid="qp-watching"]').waitFor();
  // The site emails a code; Quiet Post receives it.
  fs.writeFileSync(
    qpState,
    JSON.stringify({
      addresses: ['tman@tar2077.test', 'second@tar2077.test'],
      messages: [{ id: 'm1', from: 'Fixture <no-reply@fixture.test>', to: 'tman@tar2077.test', subject: 'Your login code', receivedAt: Date.now(), codes: ['482913'], links: [] }],
    }),
  );
  await fixture.goto(`${base}/verify`);
  await fixture.bringToFront();
  await until(async () => (await card.locator('[data-testid="qp-code"]').first().textContent())?.trim() === '482913', 'code shown in the panel', 15_000);
  await panel.screenshot({ path: path.join(outDir, '05-quietpost.png') });
  await card.locator('[data-testid="qp-paste-code"]').first().click();
  await until(async () => (await fixture.inputValue('input[name="code"]')) === '482913', 'code pasted into the page');
  assert((await fixture.evaluate(() => window.__submits)) === 0, 'the form was submitted for the user');
  await panel.click('[data-testid="tab-settings"]');
  await until(async () => (await panel.locator('[data-testid="qp-status"]').textContent())?.includes('connected (tman@tar2077.test'), 'Settings shows Quiet Post connected');
  // Quiet Post's real helper takes seconds to start: the panel must reuse one connection for all its checks.
  const starts = fs.readFileSync(`${qpState}.starts`, 'utf8').length;
  assert(starts === 1, `Quiet Post helper started ${starts} times for one panel`);
});

const fixtureTabs = () => sw.evaluate((u) => chrome.tabs.query({}).then((t) => t.filter((x) => (x.url ?? '').startsWith(u)).map((x) => ({ id: x.id, active: x.active }))), base);

await step('an AI button switches to that AI when it is already open (Ctrl+click opens another)', async () => {
  const slug = (await store('customProviders'))[0].slug;
  await fixture.goto(`${base}/chat/abc`);
  const before = await fixtureTabs();
  await panel.bringToFront();
  await panel.click('[data-testid="tab-home"]');
  await panel.click(`[data-testid="ai-tile-${slug}"]`);
  await until(async () => (await fixtureTabs()).some((t) => t.active), 'switched to the open fixture tab');
  assert((await fixtureTabs()).length === before.length, 'no second tab for the same AI');
  await panel.bringToFront();
  await panel.click(`[data-testid="ai-tile-${slug}"]`, { modifiers: ['Control'] });
  await until(async () => (await fixtureTabs()).length === before.length + 1, 'Ctrl+click opened another');
  const extra = (await fixtureTabs()).map((t) => t.id).filter((id) => !before.some((b) => b.id === id));
  await sw.evaluate((ids) => chrome.tabs.remove(ids), extra);
});

await step('save a whole chat as Markdown, and carry it into another AI (pasted, never sent)', async () => {
  const other = `http://localhost:${server.address().port}/`;
  await panel.bringToFront();
  await panel.click('[data-testid="add-ai-tile"]');
  await panel.fill('[data-testid="add-ai-name"]', 'Fixture B');
  await panel.fill('[data-testid="add-ai-address"]', other);
  await panel.click('[data-testid="add-ai-check"]');
  const b = await until(async () => (await store('customProviders')).find((c) => c.name === 'Fixture B'), 'second AI added');
  await fixture.bringToFront();
  await panel.bringToFront();
  const tools = panel.locator('[data-testid="chat-tools"]');
  await tools.waitFor();
  const [download] = await Promise.all([panel.waitForEvent('download'), tools.locator('[data-testid="chat-save"]').click()]);
  const md = fs.readFileSync(await download.path(), 'utf8');
  assert(md.startsWith('# Chat abc') && md.includes('**forty-two**') && md.includes('print("hi")'), md.slice(0, 300));
  await tools.locator('[data-testid="chat-target"]').selectOption(b.id);
  await tools.locator('[data-testid="chat-carry"]').click();
  const target = await until(async () => ctx.pages().find((p) => p.url().startsWith(other)), 'other AI opened');
  const pasted = await until(() => target.evaluate(() => document.querySelector('#composer')?.value || null), 'chat pasted into the other AI', 30_000);
  assert(pasted.startsWith('Here is a conversation I had with Fixture') && pasted.includes('**forty-two**'), pasted.slice(0, 200));
  assert((await target.evaluate(() => window.__enter)) === 0, 'Enter was pressed');
  await target.close();
});

await step('every Quiet Post address shows up, and you pick which one sign-ins use', async () => {
  await panel.click('[data-testid="tab-settings"]');
  await until(async () => (await panel.locator('[data-testid="qp-addresses"] input[type="radio"]').count()) === 2, 'both addresses listed');
  await panel.locator('[data-testid="qp-addresses"] label', { hasText: 'second@tar2077.test' }).locator('input').click();
  await until(async () => (await store('settings')).quietpostEmail === 'second@tar2077.test', 'choice saved');
  await fixture.goto(`${base}/signin`);
  await fixture.bringToFront();
  await panel.bringToFront();
  await panel.click('[data-testid="tab-home"]');
  const card = panel.locator('[data-testid="qp-card"]');
  await card.waitFor();
  assert((await card.locator('[data-testid="qp-address-pick"]').inputValue()) === 'second@tar2077.test', 'picker shows the choice');
  await card.locator('[data-testid="qp-fill-email"]').click();
  await until(async () => (await fixture.inputValue('input[type="email"]')) === 'second@tar2077.test', 'chosen address filled in');
});

await step('profiles (Settings): Main is there; add one (its own profile), rename it, and a page opens in it', async () => {
  assert(haveLauncher, 'build the launcher first (npm run package -w @acc/browser)');
  await panel.click('[data-testid="tab-settings"]');
  await until(async () => (await panel.locator('[data-testid="account-row"]').count()) >= 1, 'accounts listed', 30_000);
  assert((await panel.locator('[data-testid="account-row"][data-dir="Default"]').textContent()).includes('Main'), 'Main account');
  await panel.fill('[data-testid="account-new-name"]', 'Work');
  await panel.click('[data-testid="account-add"]');
  const stored = () => JSON.parse(fs.readFileSync(path.join(userData, 'acc-accounts.json'), 'utf8')).accounts;
  await until(async () => stored().some((a) => a.dir === 'Profile 2' && a.name === 'Work'), 'account saved');
  // Adding also asks the launcher to open a window in it (headless Chromium can't take that hand-off;
  // a real window opening in another account is checked on a hidden desktop instead).
  const opened = path.join(hostDir, 'opened.txt');
  await until(async () => fs.existsSync(opened) && fs.readFileSync(opened, 'utf8').startsWith('Profile 2\t'), 'launcher asked to open the new account');
  await panel.locator('[data-testid="account-row"][data-dir="Profile 2"] button[title="Rename"]').click();
  await panel.fill('[data-testid="account-rename-input"]', 'Work 2');
  await panel.press('[data-testid="account-rename-input"]', 'Enter');
  await until(async () => stored().some((a) => a.dir === 'Profile 2' && a.name === 'Work 2'), 'renamed');
});

await step('several accounts on one site, in the same tab: add a second sign-in, switch back and forth', async () => {
  const acct = await ctx.newPage();
  await acct.goto(`${base}/login/alice`);
  await acct.goto(`${base}/account`);
  assert((await acct.textContent('#who')) === 'alice' && (await acct.textContent('#pref')) === 'alice-pref', 'signed in as alice');
  await acct.bringToFront();
  await panel.bringToFront();
  await panel.reload();
  const pick = panel.locator('[data-testid="site-account"]');
  await until(async () => (await pick.locator('option').allTextContents()).some((o) => o.includes('Add another')), 'account picker for this site');
  await pick.selectOption('__add__');
  await until(async () => (await acct.textContent('#who').catch(() => '')) === 'signed out', 'this tab is signed out for the new account', 20_000).catch(async (err) => {
    throw new Error(` | panel says:  | picker: `);
  });
  assert((await acct.textContent('#pref')) === 'none', 'its local storage was put aside too');
  await acct.goto(`${base}/login/bob`);
  await acct.goto(`${base}/account`);
  assert((await acct.textContent('#who')) === 'bob', 'signed in as bob');
  await panel.bringToFront();
  const slots = await pick.locator('option').evaluateAll((os) => os.map((o) => [o.value, o.textContent]));
  const id = (name) => slots.find(([, t]) => t === name)?.[0];
  assert(id('Account 1') && id('Account 2'), JSON.stringify(slots));
  await pick.selectOption(id('Account 1'));
  await until(async () => (await acct.textContent('#who').catch(() => '')) === 'alice', 'switched back to alice in the same tab', 20_000).catch(async (err) => { throw new Error(`${err.message} | panel says: ${await panel.locator('[data-testid="toast"]').textContent().catch(() => '(no message)')}`); });
  assert((await acct.textContent('#pref')) === 'alice-pref', 'alice local storage back');
  await pick.selectOption(id('Account 2'));
  await until(async () => (await acct.textContent('#who').catch(() => '')) === 'bob', 'and to bob again', 20_000).catch(async (err) => { throw new Error(`${err.message} | panel says: ${await panel.locator('[data-testid="toast"]').textContent().catch(() => '(no message)')}`); });
  // The saved sign-ins are encrypted by Windows on disk, and never kept in the extension's storage.
  const dir = path.join(userData, 'acc-sessions');
  const raw = fs.readdirSync(dir).map((f) => fs.readFileSync(path.join(dir, f), 'latin1')).join('');
  assert(fs.readdirSync(dir).length >= 2 && !raw.includes('alice') && !raw.includes('bob'), 'sessions are encrypted');
  const local = JSON.stringify(await sw.evaluate(() => chrome.storage.local.get(null)));
  assert(!local.includes('alice-pref') && !local.includes('who='), 'no sign-in data in extension storage');
  await acct.close();
});

await step('move the panel: left/right is saved and the browser is asked to restart', async () => {
  const ui = () => (fs.existsSync(path.join(userData, 'acc-ui.json')) ? JSON.parse(fs.readFileSync(path.join(userData, 'acc-ui.json'), 'utf8')).panelSide : null);
  const opened = () => fs.readFileSync(path.join(hostDir, 'opened.txt'), 'utf8');
  await panel.click('[data-testid="tab-settings"]');
  await panel.waitForSelector('[data-testid="panel-side-left"]:not([disabled])');
  await panel.click('[data-testid="panel-side-left"]');
  await until(async () => ui() === 'left' && opened().includes('restart\tleft'), 'left saved, restart asked');
  await panel.click('[data-testid="tab-home"]');
  await panel.reload();
  await panel.click('[data-testid="panel-move"]');
  await panel.click('[data-testid="panel-move-confirm"]');
  await until(async () => ui() === 'right' && opened().includes('restart\tright'), 'moved back to the right from the top button');
});

await step('"+" bubble: type an AI\'s name and it is added at once; Arena is built in', async () => {
  await panel.click('[data-testid="tab-home"]');
  await panel.waitForSelector('[data-testid="ai-tile-arena"]');
  await panel.click('[data-testid="add-ai-tile"]');
  await panel.fill('[data-testid="add-ai-name"]', 'arena');
  await panel.locator('[data-testid="add-ai-hit"]', { hasText: 'Arena' }).getByText('In your AIs').waitFor();
  await panel.fill('[data-testid="add-ai-name"]', 'canva');
  await panel.locator('[data-testid="add-ai-hit"]', { hasText: 'Canva' }).locator('[data-testid="add-ai-pick"]').click();
  await until(async () => (await store('customProviders')).some((c) => c.name === 'Canva' && c.homeUrl === 'https://www.canva.com/'), 'Canva saved');
  await panel.waitForSelector('[data-testid="ai-tile-canva"]');
  // The new tab page has the bubble too.
  const p = await ctx.newPage();
  await p.goto('chrome://newtab/');
  await p.waitForSelector('[data-testid="newtab-ai-canva"]');
  await p.click('[data-testid="add-ai-tile"]');
  await p.fill('[data-testid="add-ai-name"]', 'suno');
  await p.keyboard.press('Enter');
  await until(async () => (await store('customProviders')).some((c) => c.name === 'Suno'), 'Suno added from the new tab page (Enter takes the first match)');
  await p.waitForSelector('[data-testid="newtab-ai-suno"]');
  await p.screenshot({ path: path.join(outDir, '05-newtab-add-ai.png') });
  await p.close();
  await panel.screenshot({ path: path.join(outDir, '06-panel-header.png') });
});

await step('datasets: a chat becomes training data (who said what), downloadable as JSONL', async () => {
  const thread = await ctx.newPage();
  await thread.goto(`${base}/thread`);
  await panel.click('[data-testid="tab-home"]');
  await until(async () => {
    await thread.bringToFront();
    await panel.bringToFront();
    const card = panel.locator('[data-testid="current-page"]');
    return (await card.count()) > 0 && (await card.textContent()).includes('Thread about tea');
  }, 'panel on the thread', 20_000);
  await panel.fill('[data-testid="dataset-name"]', 'tea-set');
  await panel.click('[data-testid="chat-dataset"]');
  const item = await until(async () => (await store('datasets'))?.find((d) => d.dataset === 'tea-set'), 'chat added to the dataset');
  assert(item.messages.map((m) => m.role).join(',') === 'user,assistant,user,assistant', JSON.stringify(item.messages));
  assert(item.messages[1].content.includes('**80°C**') && item.messages[3].content.includes('Four minutes'), JSON.stringify(item.messages));
  await panel.click('[data-testid="tab-datasets"]');
  await panel.waitForSelector('[data-testid="dataset-row"]');
  const [download] = await Promise.all([panel.waitForEvent('download'), panel.click('[data-testid="dataset-download"]')]);
  const lines = fs.readFileSync(await download.path(), 'utf8').trim().split('\n').map((l) => JSON.parse(l));
  assert(lines.length === 1 && lines[0].messages.length === 4 && lines[0].messages[0].content === 'How do I brew green tea?', JSON.stringify(lines));
  await thread.close();
});

await step('cloud pool: accounts biggest first, a dataset saved to the first with room, found by cloud search', async () => {
  await panel.click('[data-testid="tab-settings"]');
  await until(async () => (await panel.locator('[data-testid="cloud-account"]').count()) === 4, 'all pretend cloud accounts listed');
  await panel.click('[data-testid="tab-home"]');
  await until(async () => (await panel.locator('[data-testid="cloud-tile"]').count()) === 4, 'a tile per cloud under the AIs', 20_000);
  assert((await panel.locator('[data-testid="cloud-tile-add"]').count()) === 1, 'and a + tile to add one');
  await panel.locator('[data-testid="cloud-tiles"]').screenshot({ path: path.join(outDir, '07-cloud-tiles.png') });
  await panel.click('[data-testid="tab-settings"]');
  await panel.click('[data-testid="cloud-add-mega"]');
  await panel.locator('[data-testid="mega-form"]').waitFor(); // Mega: email + password typed by you (no app sign-in page)
  assert((await panel.getAttribute('[data-testid="mega-pass"]', 'type')) === 'password', 'password field is hidden');
  await panel.locator('[data-testid="mega-form"]').getByRole('button', { name: 'Cancel' }).click();
  await panel.click('[data-testid="tab-datasets"]');
  await panel.click('[data-testid="dataset-cloud"]');
  const saved = path.join(cloudDirs[0], 'AI Command Center', 'Datasets', 'tea-set.jsonl');
  await until(async () => fs.existsSync(saved), 'dataset saved in the first account');
  assert(JSON.parse(fs.readFileSync(saved, 'utf8').trim()).messages.length === 4, 'saved JSONL');
  await panel.click('[data-testid="tab-search"]');
  await panel.fill('[data-testid="search-input"]', 'tea-set');
  await panel.click('[data-testid="cloud-search-go"]');
  await until(async () => (await panel.locator('[data-testid="cloud-hit"]').count()) >= 1, 'found in the cloud search');
  assert((await panel.locator('[data-testid="cloud-hit"]').first().textContent()).includes('Datasets/tea-set.jsonl'), 'hit shows its path');
});

await step('each cloud tile keeps its own sign-in: two OneDrive accounts open as alice and bob, kept separate', async () => {
  await sw.evaluate(async (url) => {
    const { settings } = await chrome.storage.local.get('settings');
    await chrome.storage.local.set({ settings: { ...settings, testCloudSites: { onedrive: url } } });
  }, `${base}/account`);
  await panel.click('[data-testid="tab-home"]');
  const tile = (n) => panel.locator('[data-testid="cloud-tile"]', { hasText: n });
  await until(async () => (await tile('OneDrive 3').count()) === 1 && (await tile('OneDrive 4').count()) === 1, 'two OneDrive tiles');
  const shows = (who) => until(async () => {
    const pages = ctx.pages().filter((pg) => pg.url() === `${base}/account`);
    for (const pg of pages) if ((await pg.textContent('#who').catch(() => '')) !== who) return null;
    return pages.length ? pages : null;
  }, `the OneDrive site signed in as ${who}`, 20_000);
  await tile('OneDrive 3').click();
  await panel.locator('[data-testid="signin-chooser"]').waitFor();
  await panel.locator('[data-testid="signin-pick"]', { hasText: 'Account 1' }).click();
  await shows('alice');
  await panel.bringToFront();
  await tile('OneDrive 4').click();
  await panel.locator('[data-testid="signin-pick"]', { hasText: 'Account 2' }).click();
  await shows('bob');
  await panel.bringToFront();
  await tile('OneDrive 3').click(); // remembered: no question, switches back by itself
  await shows('alice');
  assert((await panel.locator('[data-testid="signin-chooser"]').count()) === 0, 'asked only once');
  for (const pg of ctx.pages().filter((p) => p.url() === `${base}/account`)) await pg.close();
});
await step('AIs with several accounts get a tile per account; each opens with its own sign-in', async () => {
  await panel.click('[data-testid="tab-home"]');
  const tile = (n) => panel.locator('[data-testid="ai-account-tile"]', { hasText: 'Fixture' }).filter({ hasText: n });
  await until(async () => (await tile('Account 1').count()) >= 1 && (await tile('Account 2').count()) >= 1, 'Fixture · Account 1 and · Account 2 tiles');
  const active = async () => {
    const all = (await sw.evaluate(() => chrome.storage.local.get('siteAccounts'))).siteAccounts['127.0.0.1'];
    return all.slots.find((s) => s.id === all.active)?.name;
  };
  await tile('Account 2').first().click();
  await until(async () => (await active()) === 'Account 2', 'switched to Account 2');
  await panel.bringToFront();
  await tile('Account 1').first().click();
  await until(async () => (await active()) === 'Account 1', 'and back to Account 1');
});
await step('downloads move to the cloud pool when that is on', async () => {
  await panel.click('[data-testid="tab-settings"]');
  await panel.click('[data-testid="cloud-downloads"]');
  await until(async () => (await store('settings')).cloudDownloads === true, 'setting saved');
  await panel.click('[data-testid="tab-datasets"]');
  await panel.click('[data-testid="dataset-download"]');
  const dir = path.join(cloudDirs[0], 'AI Command Center', 'Downloads');
  await until(async () => fs.existsSync(dir) && fs.readdirSync(dir).length >= 1, 'download moved into the pool', 30_000);
  const moved = await until(async () => { const m = await sw.evaluate(() => chrome.storage.local.get('lastCloudMove')); return m.lastCloudMove ? m : null; }, 'move recorded');
  assert(moved.lastCloudMove?.account && !fs.existsSync(moved.lastCloudMove.file), JSON.stringify(moved));
  await panel.click('[data-testid="tab-settings"]');
  await panel.click('[data-testid="cloud-downloads"]');
});
await step('AI control: an AI tool (MCP) lists tabs, opens a page, reads it, types and clicks; never passwords; off means off', async () => {
  const launcherExe = path.join(appDir, 'release', 'app', 'AI Command Center Browser.exe');
  await sw.evaluate(async () => {
    const { settings } = await chrome.storage.local.get('settings');
    await chrome.storage.local.set({ settings: { ...settings, aiControl: true } });
  });
  await until(async () => (await sw.evaluate(() => chrome.storage.local.get('aiControlLive'))).aiControlLive === true, 'bridge connected');
  const mcp = spawn(launcherExe, ['--mcp'], { env: { ...process.env, ACC_BROWSER_USER_DATA: userData } });
  let out = '';
  const waiting = new Map();
  mcp.stdout.on('data', (d) => {
    out += d.toString();
    let i;
    while ((i = out.indexOf('\n')) >= 0) {
      const line = out.slice(0, i).trim();
      out = out.slice(i + 1);
      if (!line) continue;
      const msg = JSON.parse(line);
      waiting.get(msg.id)?.(msg);
    }
  });
  let nextId = 1;
  const rpc = (method, params) => new Promise((resolve, reject) => {
    const id = nextId++;
    const timer = setTimeout(() => reject(new Error(`no answer to ${method}`)), 60_000);
    waiting.set(id, (m) => { clearTimeout(timer); resolve(m); });
    mcp.stdin.write(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n');
  });
  const tool = async (name, args = {}) => (await rpc('tools/call', { name, arguments: args })).result;
  const text = (r) => r.content.map((c) => c.text ?? '').join('');
  try {
    const init = await rpc('initialize', { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'test', version: '1' } });
    assert(init.result.serverInfo.name === 'ai-command-center-browser', JSON.stringify(init));
    mcp.stdin.write(JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized' }) + '\n');
    const names = (await rpc('tools/list', {})).result.tools.map((x) => x.name);
    assert(['list_tabs', 'open_url', 'read_page', 'click', 'type', 'screenshot'].every((n) => names.includes(n)), names.join(','));
    const tabsText = text(await tool('list_tabs'));
    assert(tabsText.includes(base), tabsText);
    const opened = await tool('open_url', { url: `${base}/ai-form`, new_tab: true });
    assert(!opened.isError && text(opened).includes('/ai-form'), text(opened));
    const tabId = Number(/\(tab (\d+)\)/.exec(text(opened))?.[1]);
    const signin = await until(async () => ctx.pages().find((p) => p.url() === `${base}/ai-form`), 'the page opened by the AI');
    const page1 = text(await tool('read_page', { tab_id: tabId }));
    const emailRef = /\[(\d+)\] input email/.exec(page1)?.[1];
    const buttonRef = /\[(\d+)\] button "Continue"/.exec(page1)?.[1];
    assert(emailRef && buttonRef, page1);
    assert(!(await tool('type', { ref: Number(emailRef), text: 'robot@tar2077.test', tab_id: tabId })).isError, 'typed');
    assert((await signin.inputValue('input[type="email"]')) === 'robot@tar2077.test', 'the text is in the field');
    assert(!(await tool('click', { ref: Number(buttonRef), tab_id: tabId })).isError, 'clicked');
    assert((await signin.evaluate(() => window.__submits)) === 1, 'the click reached the page');
    const shot = await tool('screenshot', { tab_id: tabId });
    // Pictures need Chromium's all-sites access, which only you can grant (the switch asks): without it, a clear answer.
    assert((shot.content[0].type === 'image' && shot.content[0].data.length > 1000) || (shot.isError && text(shot).includes('all sites')), JSON.stringify(shot).slice(0, 300));
    await tool('open_url', { url: `${base}/pw` });
    const pwRef = /\[(\d+)\] input password/.exec(text(await tool('read_page')))?.[1];
    const refused = await tool('type', { ref: Number(pwRef), text: 'hunter2' });
    assert(refused.isError && text(refused).includes('password'), text(refused));
    assert((await signin.inputValue('input[type="password"]')) === '', 'nothing typed into the password field');
    await sw.evaluate(async () => {
      const { settings } = await chrome.storage.local.get('settings');
      await chrome.storage.local.set({ settings: { ...settings, aiControl: false } });
    });
    await until(async () => (await sw.evaluate(() => chrome.storage.local.get('aiControlLive'))).aiControlLive === false, 'bridge closed');
    const off = await tool('list_tabs');
    assert(off.isError && text(off).includes('switch on'), text(off));
    const logged = (await sw.evaluate(() => chrome.storage.local.get('aiControlLog'))).aiControlLog;
    assert(logged.some((l) => l.tool === 'type' && !l.ok), 'the refused try is in the log');
    await signin.close();
  } finally {
    mcp.kill();
  }
});
await step('export a dataset as files for NotebookLM (TXT, Downloads) and Recall (PDF, clouds), sized for each', async () => {
  await panel.click('[data-testid="tab-datasets"]');
  const row = panel.locator('[data-testid="dataset-row"]', { hasText: 'tea-set' });
  await row.locator('[data-testid="dataset-export"]').click();
  const box = row.locator('[data-testid="export-box"]');
  await box.locator('[data-testid="export-target"]').selectOption('notebooklm');
  assert((await box.locator('[data-testid="export-words"]').inputValue()) === '100000', 'NotebookLM suggestion');
  assert((await box.locator('[data-testid="export-plan"]').textContent()).includes('1 file'), 'plan says one file');
  await box.locator('[data-testid="export-format"]').selectOption('txt');
  const since = new Date(Date.now() - 1000).toISOString();
  await box.locator('[data-testid="export-go"]').click();
  // (The test browser saves downloads under random names, so look for the newest finished one.)
  const txt = await until(async () => (await sw.evaluate((s) => chrome.downloads.search({ startedAfter: s, state: 'complete', orderBy: ['-startTime'] }), since))[0], 'TXT downloaded');
  const text = fs.readFileSync(txt.filename, 'utf8');
  assert(text.startsWith('tea-set') && text.includes('You:') && text.includes('How do I brew green tea?') && !text.includes('**'), text.slice(0, 300));
  await box.locator('[data-testid="export-target"]').selectOption('recall');
  assert((await box.locator('[data-testid="export-words"]').inputValue()) === '20000', 'Recall suggestion');
  await box.locator('[data-testid="export-format"]').selectOption('pdf');
  await box.locator('[data-testid="export-dest"]').selectOption('cloud');
  await box.locator('[data-testid="export-go"]').click();
  const pdf = path.join(cloudDirs[0], 'AI Command Center', 'Exports', 'tea-set', 'tea-set for Recall.pdf');
  await until(async () => fs.existsSync(pdf) && fs.statSync(pdf).size > 1000, 'PDF made and saved to the clouds', 120_000);
  assert(fs.readFileSync(pdf).subarray(0, 5).toString() === '%PDF-', 'a real PDF');
});

await step('import whole chat histories (ChatGPT export, Claude Code session) with their code; code goes to the Code Hub', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'acc-import-'));
  const gpt = [{
    title: 'Build a parser', create_time: 1765000000, current_node: 'c', conversation_id: 'abc-123',
    mapping: {
      r: { parent: null, message: null },
      a: { parent: 'r', message: { author: { role: 'user' }, content: { content_type: 'text', parts: ['Write a tokenizer in Python'] } } },
      b: { parent: 'a', message: { author: { role: 'assistant' }, content: { content_type: 'text', parts: ['Here it is:\n\n```python\ndef tokenize(s):\n    return s.split()\n```'] } } },
      c: { parent: 'b', message: { author: { role: 'assistant' }, recipient: 'canmore.create_textdoc', content: { content_type: 'text', text: JSON.stringify({ name: 'lexer', content: 'class Lexer:\n    pass\n' }) } } },
    },
  }];
  fs.writeFileSync(path.join(dir, 'conversations.json'), JSON.stringify(gpt));
  const session = [
    { type: 'summary', summary: 'Command center architecture' },
    { type: 'user', timestamp: '2026-12-08T10:00:00Z', message: { role: 'user', content: 'Make the launcher' } },
    { type: 'assistant', timestamp: '2026-12-08T10:00:05Z', message: { role: 'assistant', content: [{ type: 'text', text: 'Writing it now.' }, { type: 'tool_use', name: 'Write', input: { file_path: 'C:/x/Launcher.cs', content: 'static class Launcher {\n  static void Main() {}\n}' } }] } },
    { type: 'user', message: { role: 'user', content: [{ type: 'tool_result', content: 'ok' }] } },
  ].map((l) => JSON.stringify(l)).join('\n');
  fs.writeFileSync(path.join(dir, 'session.jsonl'), session);
  await panel.click('[data-testid="tab-datasets"]');
  await panel.setInputFiles('[data-testid="import-file"]', path.join(dir, 'conversations.json'));
  const chat = await until(async () => (await store('datasets')).find((d) => d.dataset === 'ChatGPT history'), 'ChatGPT history imported');
  assert(chat.url === 'https://chatgpt.com/c/abc-123' && chat.messages.length === 3, JSON.stringify(chat));
  assert(chat.messages[1].content.includes('def tokenize') && chat.messages[2].content.includes('class Lexer'), 'code and canvas kept');
  await panel.setInputFiles('[data-testid="import-file"]', path.join(dir, 'session.jsonl'));
  const cc = await until(async () => (await store('datasets')).find((d) => d.dataset === 'Claude Code history'), 'Claude Code session imported');
  assert(cc.title === 'Command center architecture' && cc.messages.length === 2 && cc.messages[1].content.includes('Wrote `C:/x/Launcher.cs`') && cc.messages[1].content.includes('static class Launcher'), JSON.stringify(cc));
  await panel.locator('[data-testid="dataset-row"]', { hasText: 'ChatGPT history' }).locator('[data-testid="dataset-code"]').click();
  const project = path.join(cloudDirs[0], 'AI Command Center', 'Code', 'chats - ChatGPT history');
  await until(async () => fs.existsSync(project) && fs.readdirSync(path.join(project, 'Build a parser')).length === 2, 'code files saved as a Code Hub project', 30_000);
  assert(fs.readFileSync(path.join(project, 'Build a parser', '01.py'), 'utf8').includes('def tokenize'), 'python file');
  fs.rmSync(dir, { recursive: true, force: true });
});

await step('Code Hub: add a project folder (no node_modules), browse its folders, read a file with colours, see the README', async () => {
  const src = fs.mkdtempSync(path.join(os.tmpdir(), 'acc-proj-'));
  fs.mkdirSync(path.join(src, 'src'));
  fs.mkdirSync(path.join(src, 'node_modules', 'big'), { recursive: true });
  fs.writeFileSync(path.join(src, 'README.md'), '# Tea app\n\nBrews **tea**.');
  fs.writeFileSync(path.join(src, 'src', 'app.ts'), 'export function brew(minutes: number): string {\n  return `brewed ${minutes}`;\n}\n');
  fs.writeFileSync(path.join(src, 'node_modules', 'big', 'index.js'), 'module.exports = 1;');
  const hub = await ctx.newPage();
  await hub.goto(ext('hub.html'));
  await hub.fill('[data-testid="hub-folder"]', src);
  await hub.click('[data-testid="hub-add"]');
  const name = path.basename(src);
  await hub.locator('[data-testid="hub-project"]', { hasText: name }).click({ timeout: 30_000 });
  await hub.locator('[data-testid="hub-readme"]').getByText('Tea app').waitFor();
  const stored = path.join(cloudDirs[0], 'AI Command Center', 'Code', name);
  assert(fs.existsSync(path.join(stored, 'src', 'app.ts')) && !fs.existsSync(path.join(stored, 'node_modules')), 'copied without node_modules');
  await hub.locator('[data-testid="hub-files"] button', { hasText: 'src' }).click();
  await hub.locator('[data-testid="hub-file"]', { hasText: 'app.ts' }).click();
  const code = hub.locator('[data-testid="code-view"]');
  await code.waitFor();
  assert((await code.textContent()).includes('export function brew'), 'file shown');
  assert((await code.locator('.hljs-keyword').count()) > 0, 'with colours');
  await hub.screenshot({ path: path.join(outDir, '08-code-hub.png') });
  await hub.click('[data-testid="hub-commits"]');
  await hub.locator('[data-testid="hub-commit-list"]').getByText('No commit history').waitFor(); // not a git project itself
  await hub.close();
  fs.rmSync(src, { recursive: true, force: true });
});
await step('settings: the new tab search engine really switches', async () => {
  await panel.click('[data-testid="tab-settings"]');
  await panel.selectOption('[data-testid="search-engine"]', { label: 'DuckDuckGo' });
  await until(async () => (await store('settings')).searchUrl.startsWith('https://duckduckgo.com/'), 'DuckDuckGo saved');
  await until(async () => (await panel.inputValue('[data-testid="search-engine"]')).startsWith('https://duckduckgo.com/'), 'menu shows it');
});

await step('your other browsers: Edge/Firefox tiles open the page you are on there; Get links for the rest', async () => {
  await fixture.goto(`${base}/chat/abc`);
  await fixture.bringToFront();
  await panel.bringToFront();
  await panel.click('[data-testid="tab-home"]');
  await until(async () => (await panel.locator('[data-testid="browser-tile"]').count()) === 2, 'both browsers listed', 20_000);
  const gets = await panel.locator('[data-testid="browser-get"]').allTextContents();
  assert(gets.some((g) => g.includes('Brave')) && gets.some((g) => g.includes('Tor Browser')) && !gets.some((g) => g.includes('Firefox')) && !gets.some((g) => g.includes('Edge')), gets.join(','));
  await panel.locator('[data-testid="browser-tile"]', { hasText: 'Firefox' }).click();
  const opened = path.join(hostDir, 'opened.txt');
  await until(async () => fs.readFileSync(opened, 'utf8').includes(`browser\tfirefox-test\t${base}/chat/abc`), 'page opened in Firefox').catch((err) => {
    throw new Error(`${err.message} | asked for: ${fs.readFileSync(opened, 'utf8').trim().split('\n').filter((l) => l.startsWith('browser')).pop() ?? '(nothing)'}`);
  });
});
await step('ad blocker: uBlock Origin Lite is built in and blocks ad requests before they leave the browser', async () => {
  assert(fs.existsSync(path.join(ublockDir, 'manifest.json')), 'packaged with the app (run scripts/fetch-ublock.mjs)');
  await until(async () => ctx.serviceWorkers().some((w) => w.url().startsWith('chrome-extension://') && !w.url().includes(EXT_ID)), 'uBlock Origin Lite running');
  const p = await ctx.newPage();
  // Blocked outright, or (for ad scripts pages expect) swapped for uBlock's harmless stand-in.
  const blocked = [];
  const neutered = [];
  p.on('requestfailed', (r) => { if (r.failure()?.errorText === 'net::ERR_BLOCKED_BY_CLIENT') blocked.push(new URL(r.url()).host); });
  p.on('request', (r) => { const from = r.redirectedFrom(); if (from && !/^https?:/.test(r.url())) neutered.push(new URL(from.url()).host); });
  await p.goto(`${base}/ads`);
  await until(async () => blocked.includes('ad.doubleclick.net') && (blocked.includes('pagead2.googlesyndication.com') || neutered.includes('pagead2.googlesyndication.com')), 'Google ad requests stopped by the browser', 20_000);
  await p.close();
});
await step('the new tab page shows pinned chats and recent clips', async () => {
  const p = await ctx.newPage();
  await p.goto('chrome://newtab/');
  await p.waitForSelector('text=Chat abc');
  await p.waitForSelector('text=desktop clip');
  await p.screenshot({ path: path.join(outDir, '04-newtab-filled.png') });
  await p.close();
});

await step('no errors in the extension pages', async () => {
  assert(errors.length === 0, errors.join('\n'));
});

// Close, but never hang: then end any test browser process that is left.
await Promise.race([ctx.close(), new Promise((r) => setTimeout(r, 15_000))]);
try {
  const ps = `Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" | Where-Object { $_.CommandLine -like '*${path.basename(userData)}*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }`;
  execFileSync('powershell.exe', ['-NoProfile', '-Command', ps], { stdio: 'ignore' });
} catch {}
server.close();
restoreHost();
fs.rmSync(userData, { recursive: true, force: true, maxRetries: 5, retryDelay: 300 });
fs.rmSync(hostDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 300 });
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} passed. Screenshots in ${outDir}`);
process.exit(failed.length ? 1 : 0);
