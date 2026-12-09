import { hostName } from './accounts';
import { load } from './db';

// AI control: while you have it on (Settings → AI control), AI tools on this PC (Gemini CLI, Claude
// Desktop) can use this browser through the launcher (launcher/Bridge.cs). They read pages, click and
// type here, with the extension's own APIs. Never: browser or extension pages, password or card fields.

export const AI_LOG_KEY = 'aiControlLog';
export const AI_LIVE_KEY = 'aiControlLive';

let port: chrome.runtime.Port | null = null;
let retry: ReturnType<typeof setTimeout> | null = null;

async function log(tool: string, summary: string, ok: boolean): Promise<void> {
  const got = ((await chrome.storage.local.get(AI_LOG_KEY))[AI_LOG_KEY] as Array<{ at: number; tool: string; summary: string; ok: boolean }> | undefined) ?? [];
  await chrome.storage.local.set({ [AI_LOG_KEY]: [{ at: Date.now(), tool, summary: summary.slice(0, 200), ok }, ...got].slice(0, 40) });
}

async function setLive(live: boolean): Promise<void> {
  await chrome.storage.local.set({ [AI_LIVE_KEY]: live });
  await chrome.action.setBadgeText({ text: live ? 'AI' : '' });
  if (live) await chrome.action.setBadgeBackgroundColor({ color: '#e0af68' });
}

/** Connects or disconnects to match the setting (call on start, on wake, and when it changes). */
export async function syncBridge(): Promise<void> {
  const on = !!(await load('settings')).aiControl;
  if (on && !port) await connect();
  if (!on && port) {
    port.disconnect();
    port = null;
    await setLive(false);
  }
}

async function connect(): Promise<void> {
  try {
    port = chrome.runtime.connectNative(await hostName());
  } catch {
    port = null;
    return;
  }
  port.onMessage.addListener((msg: { type?: string; id?: string; tool?: string; args?: Record<string, unknown>; ok?: boolean }) => {
    if (!msg.type && msg.ok === true) return void setLive(true); // the launcher is listening for AI tools now
    if (msg.type !== 'bridge-call' || !msg.id) return;
    void runTool(msg.tool ?? '', msg.args ?? {}).then(
      (result) => {
        port?.postMessage({ id: msg.id, ok: true, result });
        void log(msg.tool ?? '', typeof result === 'string' ? result.split('\n')[0] ?? '' : 'picture', true);
      },
      (err: unknown) => {
        const error = err instanceof Error ? err.message : String(err);
        port?.postMessage({ id: msg.id, ok: false, error });
        void log(msg.tool ?? '', error, false);
      },
    );
  });
  port.onDisconnect.addListener(() => {
    port = null;
    void setLive(false);
    // Try again shortly if it's still meant to be on.
    if (retry) clearTimeout(retry);
    retry = setTimeout(() => void syncBridge(), 5000);
  });
  port.postMessage({ type: 'bridge-open' });
}

/* ── The tools ─────────────────────────────────────────────────── */

const isWeb = (url: string | undefined) => !!url && /^https?:\/\//i.test(url);

async function tabFor(args: Record<string, unknown>): Promise<chrome.tabs.Tab> {
  const id = typeof args['tab_id'] === 'number' ? args['tab_id'] : null;
  const tab = id !== null ? await chrome.tabs.get(id) : (await chrome.tabs.query({ active: true, lastFocusedWindow: true }))[0];
  if (!tab?.id) throw new Error('No such tab.');
  if (!isWeb(tab.url)) throw new Error('That tab is a browser or app page; AI tools may only use web pages.');
  return tab;
}

async function settle(tabId: number, ms = 15000): Promise<void> {
  const until = Date.now() + ms;
  await new Promise((r) => setTimeout(r, 300));
  while (Date.now() < until) {
    const t = await chrome.tabs.get(tabId).catch(() => null);
    if (!t || t.status === 'complete') return;
    await new Promise((r) => setTimeout(r, 200));
  }
}

async function inPage<A extends unknown[], R>(tabId: number, func: (...args: A) => R, args: A): Promise<R> {
  const [res] = await chrome.scripting.executeScript({ target: { tabId }, func, args });
  if (!res) throw new Error("Couldn't reach that page (is it allowed in Settings → AI control?).");
  return res.result as R;
}

/** Runs in the page: its text and its buttons, links and fields, numbered. */
function snapshot(): string {
  const visible = (el: HTMLElement) => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  const els = [...document.querySelectorAll<HTMLElement>('a[href], button, input, textarea, select, [role="button"], [role="link"], [role="tab"], [role="menuitem"], [role="checkbox"], [contenteditable="true"], [contenteditable=""]')].filter(visible);
  let next = Number(document.documentElement.dataset['accNextRef'] ?? '1');
  const lines: string[] = [];
  for (const el of els.slice(0, 400)) {
    let ref = el.dataset['accRef'];
    if (!ref) {
      ref = String(next++);
      el.dataset['accRef'] = ref;
    }
    const tag = el.tagName.toLowerCase();
    const kind = el.getAttribute('role') ?? (tag === 'input' ? `input ${(el as HTMLInputElement).type}` : tag === 'a' ? 'link' : tag);
    const label = (el.getAttribute('aria-label') ?? el.innerText ?? (el as HTMLInputElement).placeholder ?? el.getAttribute('title') ?? '').replace(/\s+/g, ' ').trim().slice(0, 80);
    const value = el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement ? (el.type === 'password' ? ' (password field)' : el.value ? ` value="${el.value.slice(0, 40)}"` : '') : '';
    const placeholder = (el as HTMLInputElement).placeholder ? ` placeholder="${(el as HTMLInputElement).placeholder.slice(0, 40)}"` : '';
    lines.push(`[${ref}] ${kind} "${label}"${placeholder}${value}`);
  }
  document.documentElement.dataset['accNextRef'] = String(next);
  const text = (document.body?.innerText ?? '').replace(/\n{3,}/g, '\n\n').slice(0, 15000);
  return `Page: ${document.title}\nAddress: ${location.href}\n\nButtons, links and fields:\n${lines.join('\n') || '(none)'}\n\nPage text:\n${text}`;
}

function clickRef(ref: string): string {
  const el = document.querySelector<HTMLElement>(`[data-acc-ref="${ref}"]`);
  if (!el) return 'missing';
  el.scrollIntoView({ block: 'center' });
  el.click();
  return (el.innerText || el.getAttribute('aria-label') || el.tagName).replace(/\s+/g, ' ').trim().slice(0, 60);
}

function typeRef(ref: string, text: string, submit: boolean): string {
  const el = document.querySelector<HTMLElement>(`[data-acc-ref="${ref}"]`);
  if (!el) return 'missing';
  const input = el as HTMLInputElement;
  const hint = `${input.type ?? ''} ${input.autocomplete ?? ''} ${input.name ?? ''} ${input.id ?? ''}`.toLowerCase();
  if (input.type === 'password' || /cc-|card|cvc|cvv|iban|security.?code/.test(hint)) return 'refused';
  el.scrollIntoView({ block: 'center' });
  el.focus();
  if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement) {
    const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value')?.set;
    setter?.call(el, text);
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
  } else if (el.isContentEditable) {
    document.execCommand('selectAll', false);
    document.execCommand('insertText', false, text);
  } else return 'not a field';
  if (submit) {
    for (const type of ['keydown', 'keypress', 'keyup']) el.dispatchEvent(new KeyboardEvent(type, { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true }));
    const form = (el as HTMLInputElement).form;
    if (form) form.requestSubmit();
  }
  return 'ok';
}

function scrollPage(down: boolean): string {
  window.scrollBy({ top: (down ? 1 : -1) * window.innerHeight * 0.8 });
  return `${Math.round(window.scrollY)}`;
}

async function runTool(tool: string, args: Record<string, unknown>): Promise<string | { image: string }> {
  if (!(await load('settings')).aiControl) throw new Error('AI control is switched off.');
  switch (tool) {
    case 'list_tabs': {
      const tabs = await chrome.tabs.query({});
      return tabs.map((t) => `${t.id}${t.active ? ' (active)' : ''}: ${t.title ?? ''} — ${t.url ?? ''}`).join('\n');
    }
    case 'open_url': {
      const url = String(args['url'] ?? '');
      if (!isWeb(url)) throw new Error('Only http(s) web addresses can be opened.');
      const tab = args['new_tab'] ? await chrome.tabs.create({ url }) : await chrome.tabs.update({ url });
      if (!tab?.id) throw new Error("Couldn't open it.");
      await settle(tab.id);
      const t = await chrome.tabs.get(tab.id);
      return `Opened ${t.url} (tab ${t.id}): ${t.title ?? ''}`;
    }
    case 'read_page': {
      const tab = await tabFor(args);
      return inPage(tab.id!, snapshot, []);
    }
    case 'click': {
      const tab = await tabFor(args);
      const what = await inPage(tab.id!, clickRef, [String(args['ref'])]);
      if (what === 'missing') throw new Error('No element with that ref; call read_page again.');
      await settle(tab.id!, 8000);
      return `Clicked "${what}".`;
    }
    case 'type': {
      const tab = await tabFor(args);
      const r = await inPage(tab.id!, typeRef, [String(args['ref']), String(args['text'] ?? ''), !!args['submit']]);
      if (r === 'missing') throw new Error('No element with that ref; call read_page again.');
      if (r === 'refused') throw new Error('That is a password or payment field. The person types those themselves.');
      if (r !== 'ok') throw new Error(`Can't type there (${r}).`);
      if (args['submit']) await settle(tab.id!, 8000);
      return args['submit'] ? 'Typed it and pressed Enter.' : 'Typed it.';
    }
    case 'scroll': {
      const tab = await tabFor(args);
      return `Scrolled to ${await inPage(tab.id!, scrollPage, [String(args['direction']) !== 'up'])}px.`;
    }
    case 'go_back': {
      const tab = await tabFor(args);
      await chrome.tabs.goBack(tab.id!);
      await settle(tab.id!);
      return 'Went back.';
    }
    case 'switch_tab': {
      const tab = await chrome.tabs.update(Number(args['tab_id']), { active: true });
      if (tab?.windowId !== undefined) await chrome.windows.update(tab.windowId, { focused: true });
      return `Switched to tab ${tab?.id}: ${tab?.title ?? ''}`;
    }
    case 'close_tab': {
      await chrome.tabs.remove(Number(args['tab_id']));
      return 'Closed it.';
    }
    case 'screenshot': {
      const tab = await tabFor(args);
      if (!tab.active) await chrome.tabs.update(tab.id!, { active: true });
      await new Promise((r) => setTimeout(r, 300));
      const url = await chrome.tabs.captureVisibleTab(tab.windowId, { format: 'png' }).catch(() => {
        throw new Error('Pictures need all sites access: in the panel, switch AI control off and on again and allow it.');
      });
      return { image: url.replace(/^data:image\/png;base64,/, '') };
    }
    default:
      throw new Error(`Unknown tool ${tool}.`);
  }
}
