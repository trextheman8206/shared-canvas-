import TurndownService from 'turndown';
import { gfm } from 'turndown-plugin-gfm';
import { chatKey, formatShortcut, type Clip, type ClipPatch, type ID, type ViewEvent } from '@acc/contracts';
import { focusedTab, getState, setState } from '@/core/store';
import { api } from '@/shared/api';
import { host } from '@/shared/host';
import { setComposer } from './composer';
import { activateTab, openSession } from './tabs';
import { showToast, toastError } from './toast';

// Clips: text the user selected on an AI page and chose to keep (context menu or Ctrl+Shift+S).
// The app never reads a page on its own; it only sees what the user copied.

let turndown: TurndownService | null = null;

/** The page's copied HTML → Markdown (keeps code blocks, lists, tables). Parsed inertly: nothing runs or loads. */
export function htmlToMarkdown(html: string): string {
  if (!turndown) {
    turndown = new TurndownService({ headingStyle: 'atx', codeBlockStyle: 'fenced', bulletListMarker: '-', emDelimiter: '*' });
    turndown.use(gfm);
    turndown.remove(['script', 'style', 'meta', 'link', 'noscript', 'iframe', 'object', 'button']);
    turndown.remove((node) => node.nodeName.toLowerCase() === 'svg');
  }
  const doc = new DOMParser().parseFromString(html, 'text/html');
  return turndown.turndown(doc.body).trim();
}

function upsert(clip: Clip): void {
  setState((s) => ({ clips: s.clips.some((c) => c.id === clip.id) ? s.clips.map((c) => (c.id === clip.id ? clip : c)) : [clip, ...s.clips] }));
}

function clipsKey(): string {
  const s = getState();
  return formatShortcut('drawer.clips', s.platform, s.settings.shortcuts.overrides);
}

/** Main read a selection off a page: turn it into a clip. */
export async function saveClipFromRequest(e: Extract<ViewEvent, { type: 'clip-request' }>): Promise<void> {
  const tab = getState().tabs[e.tabId];
  let bodyMd: string | null = null;
  if (e.html) {
    try {
      const md = htmlToMarkdown(e.html);
      // Only keep Markdown when it adds formatting the plain text doesn't have.
      if (md && md.replace(/\s+/g, ' ').trim() !== e.text.replace(/\s+/g, ' ').trim()) bodyMd = md;
    } catch {
      bodyMd = null;
    }
  }
  try {
    const clip = await api('clips.save', {
      bodyText: e.text,
      bodyMd,
      sourceProviderId: tab?.providerId ?? null,
      sourceProfileId: tab?.profileId ?? null,
      sourceUrl: /^https?:\/\//i.test(e.url) ? e.url : null,
      sourceTitle: e.title || tab?.title || null,
      captureMethod: e.method,
    });
    upsert(clip);
    if (e.withNote) {
      setState({ drawer: { open: true, tab: 'clips' }, selectedClipId: clip.id, clipNoteFocusId: clip.id });
      showToast('Saved to Clips. Add your note.', 'ok');
    } else {
      showToast(`Saved to Clips (${clipsKey()} to see them).`, 'ok');
    }
  } catch (err) {
    toastError(err);
  }
}

/** Ctrl+Shift+S: text selected in the shell itself, else the selection in the page that has (or last had) focus. */
export async function clipSelection(fromTabId?: ID | null): Promise<void> {
  const shellText = fromTabId ? '' : (window.getSelection()?.toString() ?? '');
  if (shellText.trim()) {
    try {
      upsert(await api('clips.save', { bodyText: shellText, captureMethod: 'manual' }));
      showToast('Saved to Clips.', 'ok');
    } catch (err) {
      toastError(err);
    }
    return;
  }
  const tabId = fromTabId ?? focusedTab()?.id;
  if (!tabId) {
    showToast('Select text on an AI page first.');
    return;
  }
  try {
    const found = await api('view.clipSelection', { tabId });
    if (!found) showToast('Nothing is selected on that page. Select some text, then try again.');
  } catch (err) {
    toastError(err);
  }
}

export async function updateClip(id: ID, patch: ClipPatch): Promise<void> {
  const cur = getState().clips.find((c) => c.id === id);
  if (cur) upsert({ ...cur, ...patch }); // optimistic
  try {
    upsert(await api('clips.update', { id, patch }));
  } catch (err) {
    if (cur) upsert(cur);
    toastError(err);
  }
}

export async function deleteClip(id: ID): Promise<void> {
  try {
    await api('clips.delete', { id });
    setState((s) => ({
      clips: s.clips.filter((c) => c.id !== id),
      selectedClipId: s.selectedClipId === id ? null : s.selectedClipId,
    }));
  } catch (err) {
    toastError(err);
  }
}

export const clipText = (c: Clip): string => c.bodyMd ?? c.bodyText;

export async function copyClip(c: Clip): Promise<void> {
  try {
    await api('clipboard.writeText', { text: clipText(c) });
    showToast('Copied.', 'ok');
  } catch (err) {
    toastError(err);
  }
}

/** Puts the clip into the prompt composer (appended), e.g. to ask another AI about it. */
export function clipToComposer(c: Clip): void {
  const body = getState().composer.body;
  setComposer({ body: body.trim() ? `${body.replace(/\s+$/, '')}\n\n${clipText(c)}` : clipText(c) });
  setState({ drawer: { open: true, tab: 'composer' } });
}

/** Back to where it came from: the open tab with that chat, else a new tab in the same profile. */
export async function openClipSource(c: Clip): Promise<void> {
  if (!c.sourceUrl) return;
  const s = getState();
  const open = Object.values(s.tabs).find(
    (t) => (!c.sourceProfileId || t.profileId === c.sourceProfileId) && c.chatKey && chatKey(t.url) === c.chatKey,
  );
  if (open) {
    activateTab(open.id);
    return;
  }
  if (c.sourceProviderId && c.sourceProfileId && s.providers.some((p) => p.id === c.sourceProviderId)) {
    await openSession({ providerId: c.sourceProviderId, profileId: c.sourceProfileId, url: c.sourceUrl });
    return;
  }
  await host().openExternal(c.sourceUrl).catch(toastError);
}

/** All tags in use, most used first. */
export function clipTags(clips: Clip[]): string[] {
  const counts = new Map<string, number>();
  for (const c of clips) for (const t of c.tags) counts.set(t, (counts.get(t) ?? 0) + 1);
  return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).map(([t]) => t);
}
