import { ulid } from 'ulid';
import { chatKey, type PromptAction, type PromptHistoryEntry } from '@acc/contracts';
import { HISTORY_LIMIT, update, type Pinned } from './db';
import { insertPrompt, type InsertResult } from './page';
import { isAiPage, isWebUrl, type Ai } from './providers';

// Actions shared by the side panel and the new-tab page.

export type PanelTab = 'home' | 'composer' | 'notes' | 'clips' | 'prompts' | 'search' | 'datasets' | 'settings';

/** The side panel opens on this tab next (set by shortcuts and the context menu). */
export async function showPanelTab(tab: PanelTab, focusClipId: string | null = null): Promise<void> {
  await chrome.storage.session.set({ panel: { tab, focusClipId, at: Date.now() } });
}

/** The web page the panel works with: the active tab, or the last web page you were on. */
export async function pageTab(): Promise<chrome.tabs.Tab | null> {
  const [active] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (active?.id !== undefined && isWebUrl(active.url)) return active;
  const { lastWebTab } = (await chrome.storage.session.get('lastWebTab')) as { lastWebTab?: number };
  if (lastWebTab === undefined) return null;
  return chrome.tabs.get(lastWebTab).catch(() => null);
}

export async function openUrl(url: string, inCurrentTab = false): Promise<void> {
  const [active] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (inCurrentTab && active?.id !== undefined) await chrome.tabs.update(active.id, { url });
  else await chrome.tabs.create({ url, ...(active?.windowId !== undefined ? { windowId: active.windowId } : {}) });
}

/**
 * Opens an AI: if it's already open, switches to that tab (in this window first) instead of opening
 * another. `newTab` forces a new tab; `fromTabId` is an empty new-tab page to reuse or close.
 */
export async function openAi(ai: Ai, opts: { newTab?: boolean; fromTabId?: number } = {}): Promise<chrome.tabs.Tab | null> {
  if (!opts.newTab) {
    const [current] = await chrome.tabs.query({ active: true, currentWindow: true });
    const open = (await chrome.tabs.query({}))
      .filter((t) => t.id !== undefined && isAiPage(t.url ?? t.pendingUrl, ai))
      .sort((a, b) => ((b as { lastAccessed?: number }).lastAccessed ?? 0) - ((a as { lastAccessed?: number }).lastAccessed ?? 0));
    const pick = open.find((t) => t.windowId === current?.windowId) ?? open[0];
    if (pick?.id !== undefined) {
      await chrome.tabs.update(pick.id, { active: true });
      await chrome.windows.update(pick.windowId, { focused: true });
      if (opts.fromTabId !== undefined && opts.fromTabId !== pick.id) await chrome.tabs.remove(opts.fromTabId).catch(() => undefined);
      return pick;
    }
  }
  if (opts.fromTabId !== undefined) return chrome.tabs.update(opts.fromTabId, { url: ai.homeUrl }).then((t) => t ?? null);
  const [active] = await chrome.tabs.query({ active: true, currentWindow: true });
  return chrome.tabs.create({ url: ai.homeUrl, ...(active?.windowId !== undefined ? { windowId: active.windowId } : {}) });
}

/**
 * Pastes text into a particular tab's message box once the page is ready (waits for it to load,
 * and for the chat box to appear). Never presses Enter.
 */
export async function pasteIntoTab(tabId: number, text: string, timeoutMs = 25_000): Promise<PasteResult> {
  const deadline = Date.now() + timeoutMs;
  let last: PasteResult = { ok: false, how: 'no-page' };
  while (Date.now() < deadline) {
    const tab = await chrome.tabs.get(tabId).catch(() => null);
    if (!tab) return { ok: false, how: 'no-page' };
    if (tab.status === 'complete' && isWebUrl(tab.url)) {
      if (!(await ensureSiteAccess(tab.url))) return { ok: false, how: 'no-access' };
      try {
        const [res] = await chrome.scripting.executeScript({ target: { tabId }, func: insertPrompt, args: [text] });
        last = (res?.result as InsertResult | undefined) ?? { ok: false, how: 'error' };
        if (last.ok) return last;
      } catch (err) {
        last = { ok: false, how: 'error', message: err instanceof Error ? err.message : String(err) };
      }
    }
    await new Promise((r) => setTimeout(r, 700));
  }
  return last;
}

/** Asks for permission to work on a site that isn't one of the built-in AI sites (once per site). */
export async function ensureSiteAccess(url: string): Promise<boolean> {
  const origin = `${new URL(url).origin}/*`;
  if (await chrome.permissions.contains({ origins: [origin] })) return true;
  return chrome.permissions.request({ origins: [origin] }).catch(() => false);
}

export type PasteResult = InsertResult | { ok: false; how: 'no-page' | 'no-access' | 'error'; message?: string };

/** Puts the prompt into the page's message box and switches to that page. You press Enter yourself. */
export async function pastePrompt(text: string): Promise<PasteResult> {
  const tab = await pageTab();
  if (!tab?.id || !isWebUrl(tab.url)) return { ok: false, how: 'no-page' };
  if (!(await ensureSiteAccess(tab.url))) return { ok: false, how: 'no-access' };
  try {
    const [res] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: insertPrompt, args: [text] });
    await chrome.tabs.update(tab.id, { active: true });
    if (tab.windowId !== undefined) await chrome.windows.update(tab.windowId, { focused: true });
    return (res?.result as InsertResult | undefined) ?? { ok: false, how: 'error' };
  } catch (err) {
    return { ok: false, how: 'error', message: err instanceof Error ? err.message : String(err) };
  }
}

export async function remember(body: string, action: PromptAction, templateId: string | null, variables: Record<string, string> | null, url: string | null): Promise<void> {
  const entry: PromptHistoryEntry = {
    id: ulid(),
    body,
    templateId,
    variables,
    action,
    targets: url ? [{ tabId: 'browser', providerId: '', profileId: '', url, result: action === 'dispatched' ? 'inserted' : 'skipped' }] : [],
    createdAt: Date.now(),
  };
  await update('history', (h) => [entry, ...h.filter((x) => x.body !== body)].slice(0, HISTORY_LIMIT));
  if (templateId) {
    await update('templates', (list) => list.map((t) => (t.id === templateId ? { ...t, usageCount: t.usageCount + 1, lastUsedAt: Date.now() } : t)));
  }
}

export async function pinPage(tab: chrome.tabs.Tab, providerId: string | null): Promise<Pinned | null> {
  if (!isWebUrl(tab.url)) return null;
  const key = chatKey(tab.url);
  const pin: Pinned = { id: ulid(), providerId, url: tab.url, chatKey: key, title: tab.title || tab.url, createdAt: Date.now() };
  await update('pinned', (list) => [pin, ...list.filter((p) => p.chatKey !== key)]);
  return pin;
}

export async function copyText(text: string): Promise<void> {
  await navigator.clipboard.writeText(text);
}
