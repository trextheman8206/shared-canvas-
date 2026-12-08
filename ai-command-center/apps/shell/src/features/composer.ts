import { renderTemplate, type DispatchTargetRecord, type HistoryAddInput, type ID, type PromptHistoryEntry, type Tab } from '@acc/contracts';
import {
  getState,
  paneTabId,
  runtimeOf,
  sessionLabel,
  setState,
  useApp,
  visiblePanes,
  type AppState,
  type ComposerState,
} from '@/core/store';
import { api } from '@/shared/api';
import { host } from '@/shared/host';
import { debounce } from '@/shared/lib';
import { browserLabel, opensInBrowser } from './browser';
import { wakeIfNeeded } from './tabs';
import { showToast, toastError } from './toast';

// Prompt staging scratchpad. Drafts autosave per space; every stage/copy/paste is logged to
// the local prompt history.

const saveDraft = debounce((c: ComposerState) => {
  void api('drafts.save', {
    id: c.draftId,
    body: c.body,
    templateId: c.templateId,
    variables: c.vars,
    updatedAt: Date.now(),
  }).catch(() => undefined);
}, 500);

export function setComposer(patch: Partial<ComposerState>): void {
  setState((s) => ({ composer: { ...s.composer, ...patch } }));
  saveDraft(getState().composer);
}

export function applyTemplate(id: ID | null): void {
  if (!id) {
    setComposer({ templateId: null });
    return;
  }
  const tpl = getState().templates.find((t) => t.id === id);
  if (!tpl) return;
  const vars: Record<string, string> = {};
  for (const v of tpl.variables) vars[v.name] = '';
  setComposer({ templateId: id, body: tpl.body, vars });
  setState({ drawer: { open: true, tab: 'composer' } });
}

export function renderedComposer(s: Pick<AppState, 'composer'> = getState()) {
  return renderTemplate(s.composer.body, s.composer.vars);
}

export function dispatchTargets(s: AppState = getState()): Tab[] {
  const ids =
    s.composer.target === 'both' && s.split.enabled
      ? visiblePanes(s).map((i) => paneTabId(s, i))
      : [paneTabId(s, s.focusedPane)];
  return ids.filter((id): id is ID => !!id).map((id) => s.tabs[id]).filter((t): t is Tab => !!t);
}

function rememberHistory(entry: PromptHistoryEntry): void {
  setState((s) => ({ history: [entry, ...s.history.filter((h) => h.id !== entry.id)].slice(0, 50) }));
}

async function logHistory(action: HistoryAddInput['action'], text: string, targets: DispatchTargetRecord[]): Promise<void> {
  const c = getState().composer;
  const vars = Object.keys(c.vars).length ? c.vars : null;
  const entry = await api('history.add', { body: text, templateId: c.templateId, variables: vars, action, targets });
  rememberHistory(entry);
  if (c.templateId && action !== 'staged') {
    void api('templates.used', { id: c.templateId }).catch(() => undefined);
  }
}

function readyText(): string | null {
  const { text, missing } = renderedComposer();
  if (!text.trim()) {
    showToast('Write a prompt first.');
    return null;
  }
  if (missing.length) {
    showToast(`Fill in: ${missing.join(', ')}`, 'error');
    return null;
  }
  return text;
}

async function waitForLive(tabId: ID, ms: number): Promise<boolean> {
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    if (runtimeOf(tabId).lifecycle === 'active') return true;
    await new Promise((r) => setTimeout(r, 100));
  }
  return runtimeOf(tabId).lifecycle === 'active';
}

/** Focus each target pane and paste the prompt. The user reviews and presses Enter. */
export async function dispatchPrompt(): Promise<void> {
  const text = readyText();
  if (!text) return;
  const targets = dispatchTargets();
  if (!targets.length) {
    showToast('Open an AI session in a pane first.');
    return;
  }
  const records: DispatchTargetRecord[] = [];
  const failures: string[] = [];
  // An AI that runs in its own browser window can't be pasted into from here: copy it instead.
  const providerOf = (t: Tab) => getState().providers.find((p) => p.id === t.providerId);
  const inBrowser = targets.filter((t) => {
    const p = providerOf(t);
    return p ? opensInBrowser(p) : false;
  });
  if (inBrowser.length) {
    try {
      await api('clipboard.writeText', { text });
    } catch (err) {
      toastError(err);
    }
    for (const t of inBrowser) records.push({ tabId: t.id, providerId: t.providerId, profileId: t.profileId, url: t.url, result: 'skipped' });
  }
  for (const tab of targets) {
    if (inBrowser.includes(tab)) continue;
    wakeIfNeeded(tab.id);
    await waitForLive(tab.id, 10_000);
    const res = await host()
      .insertText(tab.id, text)
      .catch(() => ({ ok: false as const, mode: null, reason: 'error' as const }));
    records.push({
      tabId: tab.id,
      providerId: tab.providerId,
      profileId: tab.profileId,
      url: tab.url,
      result: res.ok ? (res.mode === 'insertText' ? 'inserted' : 'pasted') : 'failed',
    });
    if (!res.ok) failures.push(`${sessionLabel(tab)} (${res.reason ?? 'error'})`);
  }
  try {
    await logHistory('dispatched', text, records);
  } catch (err) {
    toastError(err);
  }
  const okNames = records.filter((r) => r.result === 'pasted' || r.result === 'inserted').map((r) => sessionLabel(getState().tabs[r.tabId] ?? targets[0]!));
  const copiedFor = inBrowser.map((t) => providerOf(t)?.name ?? sessionLabel(t));
  const copiedNote = copiedFor.length ? `Copied for ${copiedFor.join(' and ')}: paste it in its ${browserLabel()} window (Ctrl+V).` : '';
  if (failures.length) showToast(`Couldn't paste into ${failures.join(', ')}. ${copiedNote}`.trim(), 'error', 6000);
  else if (okNames.length) showToast(`Pasted into ${okNames.join(' and ')}. Review it, then press Enter. ${copiedNote}`.trim(), 'ok', 6000);
  else showToast(copiedNote, 'ok', 6000);
}

export async function copyPrompt(): Promise<void> {
  const text = readyText();
  if (!text) return;
  try {
    await api('clipboard.writeText', { text });
    await logHistory('copied', text, []);
    showToast('Copied to clipboard.', 'ok');
  } catch (err) {
    toastError(err);
  }
}

export async function stagePrompt(): Promise<void> {
  const text = readyText();
  if (!text) return;
  try {
    await logHistory('staged', text, []);
    showToast('Saved to prompt history.', 'ok');
  } catch (err) {
    toastError(err);
  }
}

export async function saveComposerAsTemplate(title: string): Promise<void> {
  const c = getState().composer;
  if (!c.body.trim()) {
    showToast('Write a prompt first.');
    return;
  }
  try {
    const tpl = await api('templates.save', { title, body: c.body });
    setState((s) => ({ templates: [...s.templates, tpl] }));
    setComposer({ templateId: tpl.id });
    showToast(`Saved template "${tpl.title}".`, 'ok');
  } catch (err) {
    toastError(err);
  }
}

async function loadDraft(draftId: ID): Promise<void> {
  const draft = await api('drafts.get', { id: draftId }).catch(() => null);
  if (getState().activeSpaceId !== draftId && draftId !== 'global') return;
  setState((s) => ({
    composer: {
      ...s.composer,
      draftId,
      body: draft?.body ?? '',
      templateId: draft?.templateId ?? null,
      vars: draft?.variables ?? {},
    },
  }));
}

/** Each space keeps its own draft. */
export function installComposerSync(): () => void {
  void loadDraft(getState().activeSpaceId || 'global');
  return useApp.subscribe(
    (s) => s.activeSpaceId,
    (spaceId) => {
      saveDraft.flush();
      void loadDraft(spaceId || 'global');
    },
  );
}
