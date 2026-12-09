import { ulid } from 'ulid';
import { chatKey, parseVariables, type Clip, type PromptTemplate } from '@acc/contracts';
import { showPanelTab } from './shared/actions';
import { syncBridge } from './shared/bridge';
import { cachedBrowsers, listBrowsers, openInBrowser } from './shared/browsers';
import { moveToCloud } from './shared/cloud';
import { load, update } from './shared/db';
import { readSelection, type PageSelection } from './shared/page';
import { aiForUrl, allAis, isWebUrl } from './shared/providers';

// Background worker: right-click menu, keyboard shortcuts, saving clips, starter prompts, and
// remembering which web page you were last on (the panel's composer pastes there).

const STARTERS: Array<Pick<PromptTemplate, 'title' | 'body'>> = [
  { title: 'Explain simply', body: 'Explain {{topic}} to someone who is new to it. Keep it under {{words|200}} words and end with one example.' },
  { title: 'Code review', body: 'Review this {{language|TypeScript}} code for bugs, edge cases and readability. List issues by severity.\n\n{{code}}' },
  {
    title: 'Compare answers',
    body: 'Here are two answers to the same question. Say which is more accurate and why, then merge the best parts.\n\nQuestion: {{question}}\n\nAnswer A:\n{{answer_a}}\n\nAnswer B:\n{{answer_b}}',
  },
];

chrome.runtime.onInstalled.addListener(async () => {
  await chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true });
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({ id: 'save-clip', title: 'Save selection to Clips', contexts: ['selection'] });
    chrome.contextMenus.create({ id: 'save-clip-note', title: 'Save selection to Clips with a note…', contexts: ['selection'] });
    chrome.contextMenus.create({ id: 'open-panel', title: 'Open AI Command Center', contexts: ['page', 'action'] });
  });
  const templates = await load('templates');
  if (!templates.length) {
    const now = Date.now();
    await update('templates', () =>
      STARTERS.map((s, i) => ({
        id: ulid(),
        title: s.title,
        body: s.body,
        variables: parseVariables(s.body),
        tags: [],
        favorite: false,
        usageCount: 0,
        lastUsedAt: null,
        createdAt: now + i,
        updatedAt: now + i,
      })),
    );
  }
});

/* ── The first new tab ───────────────────────────────────────────── */

// Chromium can open a window's first tab a moment before it has loaded this extension, so that
// tab shows Chromium's own new-tab page. Both pages have the address chrome://newtab/; ours is
// the one titled NEWTAB_TITLE. A new-tab page that finished loading with another title is opened
// again (a few times at most), and by then ours is in place.
const NEWTAB_TITLE = 'AI Command Center';
let replacements = 0;
let lastReplace = 0;
/** Replaces a stale new-tab page with a fresh one in the same spot (re-loading it in place isn't enough). */
async function claimNewTab(tab: chrome.tabs.Tab): Promise<void> {
  const url = tab.pendingUrl ?? tab.url ?? '';
  if (tab.id === undefined || !url.startsWith('chrome://newtab') || tab.status !== 'complete' || !tab.title || tab.title === NEWTAB_TITLE) return;
  if (replacements >= 6 || Date.now() - lastReplace < 800) return;
  replacements++;
  lastReplace = Date.now();
  try {
    await chrome.tabs.create({ windowId: tab.windowId, index: tab.index, active: tab.active, url: 'chrome://newtab/' });
    await chrome.tabs.remove(tab.id);
  } catch {
    // the tab or window closed meanwhile
  }
}
async function claimOpenNewTabs(): Promise<void> {
  for (const tab of await chrome.tabs.query({})) await claimNewTab(tab);
}
void claimOpenNewTabs();
setTimeout(() => void claimOpenNewTabs(), 1500);
chrome.runtime.onStartup.addListener(() => void claimOpenNewTabs());
// Chromium doesn't always wake this worker when the browser starts. An alarm that was due while
// the browser was closed fires once it starts, which wakes the worker (and runs the check).
void chrome.alarms.get('wake').then(async (a) => {
  if (!a) await chrome.alarms.create('wake', { periodInMinutes: 1 });
});
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === 'wake') void claimOpenNewTabs();
});
chrome.tabs.onUpdated.addListener((_id, info, tab) => {
  if (info.status === 'complete' || info.title) void claimNewTab(tab);
});

/* ── The page you were last on ───────────────────────────────────── */

async function noteWebTab(tabId: number): Promise<void> {
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  if (tab?.id !== undefined && isWebUrl(tab.url)) await chrome.storage.session.set({ lastWebTab: tab.id });
}
chrome.tabs.onActivated.addListener(({ tabId }) => void noteWebTab(tabId));
chrome.tabs.onUpdated.addListener((tabId, info, tab) => {
  if (info.status === 'complete' && tab.active) void noteWebTab(tabId);
});

/* ── Clips ───────────────────────────────────────────────────────── */

let offscreenReady: Promise<void> | null = null;
async function toMarkdown(html: string): Promise<string | null> {
  try {
    offscreenReady ??= chrome.offscreen
      .createDocument({ url: 'offscreen.html', reasons: [chrome.offscreen.Reason.DOM_PARSER], justification: 'Turn the selected HTML into Markdown for Clips.' })
      .catch((err: unknown) => {
        if (!String(err).includes('single offscreen')) throw err; // already open
      });
    await offscreenReady;
    const res = (await chrome.runtime.sendMessage({ type: 'html-to-md', html })) as { md?: string } | undefined;
    return res?.md ?? null;
  } catch {
    offscreenReady = null;
    return null;
  }
}

/** Saves what's selected in a tab. Returns the new clip, or null when nothing is selected. */
async function saveClip(tab: chrome.tabs.Tab, frameId: number | undefined, fallbackText: string | undefined, method: Clip['captureMethod']): Promise<Clip | null> {
  if (tab.id === undefined) return null;
  let sel: PageSelection | null = null;
  try {
    const [res] = await chrome.scripting.executeScript({
      target: { tabId: tab.id, ...(frameId !== undefined ? { frameIds: [frameId] } : {}) },
      func: readSelection,
    });
    sel = (res?.result as PageSelection | null | undefined) ?? null;
  } catch {
    sel = null; // a page the browser doesn't let extensions read (settings, the web store)
  }
  const text = sel?.text.trim() ? sel.text : (fallbackText ?? '');
  if (!text.trim()) return null;
  const md = sel?.html ? await toMarkdown(sel.html) : null;
  const url = sel?.url ?? tab.url ?? null;
  const ai = url ? aiForUrl(url, allAis(await load('customProviders'))) : null;
  const now = Date.now();
  const clip: Clip = {
    id: ulid(),
    bodyText: text.replace(/\s+$/, ''),
    bodyMd: md && md.trim() !== text.trim() ? md : null,
    sourceProviderId: ai?.id ?? null,
    sourceProfileId: null,
    sourceUrl: url,
    sourceTitle: sel?.title ?? tab.title ?? null,
    chatKey: url ? chatKey(url) : null,
    captureMethod: method,
    tags: [],
    note: null,
    favorite: false,
    createdAt: now,
    updatedAt: now,
  };
  await update('clips', (list) => [clip, ...list]);
  await flashBadge();
  return clip;
}

async function flashBadge(): Promise<void> {
  await chrome.action.setBadgeBackgroundColor({ color: '#9ece6a' });
  await chrome.action.setBadgeText({ text: '✓' });
  setTimeout(() => void chrome.action.setBadgeText({ text: '' }), 1800);
}

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId === 'open-panel' && tab?.windowId !== undefined) {
    void chrome.sidePanel.open({ windowId: tab.windowId });
    return;
  }
  if (!tab || (info.menuItemId !== 'save-clip' && info.menuItemId !== 'save-clip-note')) return;
  const withNote = info.menuItemId === 'save-clip-note';
  // Open the panel first: it must happen in direct response to the click.
  if (withNote && tab.windowId !== undefined) void chrome.sidePanel.open({ windowId: tab.windowId });
  void saveClip(tab, info.frameId, info.selectionText, 'context-menu').then((clip) => {
    if (clip && withNote) void showPanelTab('clips', clip.id);
  });
});

chrome.commands.onCommand.addListener((command, tab) => {
  if (command === 'save-selection' && tab) void saveClip(tab, undefined, undefined, 'shortcut');
  if (command === 'open-composer' && tab?.windowId !== undefined) {
    void chrome.sidePanel.open({ windowId: tab.windowId });
    void showPanelTab('composer');
  }
});

chrome.runtime.onMessage.addListener((msg: { type?: string; tabId?: number }, _sender, reply) => {
  if (msg.type === 'save-selection-in' && typeof msg.tabId === 'number') {
    void chrome.tabs
      .get(msg.tabId)
      .then((tab) => saveClip(tab, undefined, undefined, 'manual'))
      .then((clip) => reply({ clipId: clip?.id ?? null }), () => reply({ clipId: null }));
    return true;
  }
  return false;
});

// The e2e test calls this directly (headless browsers have no right-click menu to click).
(globalThis as Record<string, unknown>).__accSaveClip = (tabId: number) =>
  chrome.tabs.get(tabId).then((tab) => saveClip(tab, undefined, undefined, 'context-menu'));

// Finished downloads go to your cloud pool when that's on (Settings → Cloud pool), so they don't fill
// up this PC. The launcher puts each one in the biggest account that still has room.
chrome.downloads.onChanged.addListener((delta) => {
  if (delta.state?.current !== 'complete') return;
  void (async () => {
    if (!(await load('settings')).cloudDownloads) return;
    const [item] = await chrome.downloads.search({ id: delta.id });
    if (!item?.filename || !item.exists) return;
    const r = await moveToCloud(item.filename);
    await chrome.storage.local.set({ lastCloudMove: { file: item.filename, at: Date.now(), ...r } });
  })();
});
// AI control (Settings → AI control): keep the connection for AI tools open while it's on.
void syncBridge();
chrome.runtime.onStartup.addListener(() => void syncBridge());
chrome.alarms.onAlarm.addListener(() => void syncBridge());
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === 'local' && changes['settings']) void syncBridge();
});
// Right-click → "Open in another browser" → Edge, Firefox, Brave, Tor… (the ones on this PC).
async function refreshBrowserMenus(): Promise<void> {
  const list = (await listBrowsers()) ?? (await cachedBrowsers());
  await chrome.contextMenus.remove('acc-open-in').catch(() => null);
  if (!list.length) return;
  chrome.contextMenus.create({ id: 'acc-open-in', title: 'Open in another browser', contexts: ['link', 'page'] });
  for (const b of list) chrome.contextMenus.create({ id: `acc-open-in:${b.id}`, parentId: 'acc-open-in', title: b.name, contexts: ['link', 'page'] });
}
chrome.runtime.onInstalled.addListener(() => void setTimeout(() => void refreshBrowserMenus(), 1500));
chrome.runtime.onStartup.addListener(() => void refreshBrowserMenus());
chrome.contextMenus.onClicked.addListener((info) => {
  const id = String(info.menuItemId);
  if (!id.startsWith('acc-open-in:')) return;
  void openInBrowser(id.slice('acc-open-in:'.length), info.linkUrl ?? info.pageUrl);
});