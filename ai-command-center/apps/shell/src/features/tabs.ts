import { chatKey, type ID, type PinnedChat, type Tab } from '@acc/contracts';
import {
  EMPTY_RUNTIME,
  NEW_SESSION_PAGE,
  focusedTab,
  getState,
  orderedTabs,
  paneTabId,
  patchRuntime,
  patchTab,
  runtimeOf,
  sessionLabel,
  setState,
  tabsInSpace,
  visiblePanes,
  type AppState,
  type DrawerTab,
  type InternalPage,
  type PaneContent,
  type PaneIndex,
  type Panes,
} from '@/core/store';
import { api } from '@/shared/api';
import { host } from '@/shared/host';
import { openInBrowser, opensInBrowser } from './browser';
import { showToast, toastError } from './toast';

/* ── Panes ──────────────────────────────────────────────────────────── */

function commitPanes(panes: Panes, focusedPane?: PaneIndex): void {
  setState((s) => ({
    panes,
    focusedPane: focusedPane ?? s.focusedPane,
    spacePanes: { ...s.spacePanes, [s.activeSpaceId]: panes },
  }));
}

export function setPane(content: PaneContent, pane?: PaneIndex): void {
  const s = getState();
  const i = pane ?? s.focusedPane;
  const panes = [...s.panes] as Panes;
  if (content.kind === 'tab') {
    for (const j of [0, 1] as PaneIndex[]) {
      if (j !== i && paneTabId(s, j) === content.tabId) panes[j] = NEW_SESSION_PAGE;
    }
  }
  panes[i] = content;
  commitPanes(panes, i);
}

export function openPage(page: InternalPage, pane?: PaneIndex): void {
  setPane({ kind: 'page', page }, pane);
}

/** A hibernated or crashed tab shown in a pane wakes when its ViewSlot mounts. */
export function wakeIfNeeded(tabId: ID): void {
  const rt = runtimeOf(tabId);
  if (rt.lifecycle === 'hibernated' || rt.crashed) patchRuntime(tabId, { lifecycle: 'none', crashed: null });
}

export function focusPane(i: PaneIndex): void {
  setState({ focusedPane: i });
  const id = paneTabId(getState(), i);
  if (id) host().focus(id);
}

/* ── Tabs ───────────────────────────────────────────────────────────── */

export function activateTab(tabId: ID, pane?: PaneIndex): void {
  const tab = getState().tabs[tabId];
  if (!tab) return;
  if (tab.spaceId !== getState().activeSpaceId) switchSpace(tab.spaceId);
  const s = getState();
  if (pane === undefined) {
    for (const i of visiblePanes(s)) {
      if (paneTabId(s, i) === tabId) {
        wakeIfNeeded(tabId);
        focusPane(i);
        return;
      }
    }
  }
  setPane({ kind: 'tab', tabId }, pane ?? s.focusedPane);
  wakeIfNeeded(tabId);
}

export async function openSession(input: {
  providerId: ID;
  profileId: ID;
  url?: string;
  isolated?: boolean;
  pane?: PaneIndex;
  spaceId?: ID;
}): Promise<Tab | null> {
  try {
    const s = getState();
    const tab = await api('tabs.open', {
      providerId: input.providerId,
      profileId: input.profileId,
      spaceId: input.spaceId ?? s.activeSpaceId,
      ...(input.url ? { url: input.url } : {}),
      ...(input.isolated ? { isolated: true } : {}),
    });
    setState((st) => ({ tabs: { ...st.tabs, [tab.id]: tab }, runtime: { ...st.runtime, [tab.id]: EMPTY_RUNTIME } }));
    activateTab(tab.id, input.pane ?? getState().focusedPane);
    // Sites that refuse embedded sign-in open straight away in their own browser window.
    const provider = getState().providers.find((p) => p.id === tab.providerId);
    if (provider && opensInBrowser(provider)) void openInBrowser(tab.id);
    return tab;
  } catch (err) {
    toastError(err);
    return null;
  }
}

function replacementFor(s: AppState, closing: Tab, pane: PaneIndex): PaneContent {
  const list = tabsInSpace(s, closing.spaceId);
  const idx = list.findIndex((t) => t.id === closing.id);
  const other = paneTabId(s, pane === 0 ? 1 : 0);
  const candidates = [...list.slice(idx + 1), ...list.slice(0, idx).reverse()].filter((t) => t.id !== other);
  const next = candidates[0];
  return next ? { kind: 'tab', tabId: next.id } : NEW_SESSION_PAGE;
}

export async function closeTab(tabId: ID): Promise<void> {
  const s = getState();
  const tab = s.tabs[tabId];
  if (!tab) return;
  const panes = s.panes.map((p, i) =>
    p.kind === 'tab' && p.tabId === tabId ? replacementFor(s, tab, i as PaneIndex) : p,
  ) as Panes;
  try {
    await api('tabs.close', { id: tabId });
  } catch (err) {
    toastError(err);
    return;
  }
  setState((st) => {
    const tabs = { ...st.tabs };
    delete tabs[tabId];
    const runtime = { ...st.runtime };
    delete runtime[tabId];
    const spacePanes = { ...st.spacePanes };
    for (const [spaceId, sp] of Object.entries(spacePanes)) {
      spacePanes[spaceId] = sp.map((p) => (p.kind === 'tab' && p.tabId === tabId ? NEW_SESSION_PAGE : p)) as Panes;
    }
    spacePanes[st.activeSpaceId] = panes;
    return { tabs, runtime, panes, spacePanes, closedTabCount: st.closedTabCount + 1 };
  });
  for (const p of panes) if (p.kind === 'tab') wakeIfNeeded(p.tabId);
}

export async function reopenClosedTab(): Promise<void> {
  try {
    const tab = await api('tabs.reopen');
    if (!tab) {
      showToast('No closed tabs to reopen.');
      return;
    }
    setState((st) => ({
      tabs: { ...st.tabs, [tab.id]: tab },
      runtime: { ...st.runtime, [tab.id]: EMPTY_RUNTIME },
      closedTabCount: Math.max(0, st.closedTabCount - 1),
    }));
    activateTab(tab.id);
  } catch (err) {
    toastError(err);
  }
}

export async function hibernateTab(tabId: ID): Promise<void> {
  try {
    await host().setLifecycle(tabId, 'hibernated');
  } catch (err) {
    toastError(err);
  }
}

export async function toggleKeepAlive(tabId: ID): Promise<void> {
  const tab = getState().tabs[tabId];
  if (!tab) return;
  try {
    const next = await api('tabs.update', { id: tabId, patch: { keepAlive: !tab.keepAlive } });
    patchTab(tabId, { keepAlive: next.keepAlive });
    showToast(next.keepAlive ? 'Kept awake: this tab will not hibernate.' : 'This tab can hibernate again.');
  } catch (err) {
    toastError(err);
  }
}

/** Alt+1…9: counts tabs as the sidebar shows them (tabs inside collapsed folders are skipped). */
export function activateByIndex(n: number | 'last'): void {
  const s = getState();
  const list = orderedTabs(s, s.activeSpaceId, true);
  const tab = n === 'last' ? list[list.length - 1] : list[n - 1];
  if (tab) activateTab(tab.id);
}

/* ── Pinned chats ──────────────────────────────────────────────────── */

export async function pinCurrentChat(): Promise<void> {
  const tab = focusedTab();
  if (!tab) {
    showToast('Focus an AI session to pin its chat.');
    return;
  }
  try {
    const pin = await api('pinned.create', { tabId: tab.id, spaceId: getState().activeSpaceId });
    setState((s) => ({ pinned: [...s.pinned.filter((p) => p.id !== pin.id), pin] }));
    showToast(`Pinned "${pin.title}"`, 'ok');
  } catch (err) {
    toastError(err);
  }
}

export async function openPinned(pin: PinnedChat): Promise<void> {
  const s = getState();
  const open = Object.values(s.tabs).find((t) => t.profileId === pin.profileId && chatKey(t.url) === pin.chatKey);
  void api('pinned.touch', { id: pin.id }).catch(() => undefined);
  if (open) {
    activateTab(open.id);
    return;
  }
  await openSession({ providerId: pin.providerId, profileId: pin.profileId, url: pin.url });
}

export async function unpin(id: ID): Promise<void> {
  try {
    await api('pinned.delete', { id });
    setState((s) => ({ pinned: s.pinned.filter((p) => p.id !== id) }));
  } catch (err) {
    toastError(err);
  }
}

/* ── Spaces & layout ────────────────────────────────────────────────── */

function validPanes(s: AppState, spaceId: ID, panes: Panes | undefined): Panes {
  const recent = tabsInSpace(s, spaceId).sort((a, b) => b.lastActiveAt - a.lastActiveAt);
  const fallback: Panes = [
    recent[0] ? { kind: 'tab', tabId: recent[0].id } : NEW_SESSION_PAGE,
    recent[1] ? { kind: 'tab', tabId: recent[1].id } : NEW_SESSION_PAGE,
  ];
  if (!panes) return fallback;
  return panes.map((p) => (p.kind === 'tab' && s.tabs[p.tabId]?.spaceId !== spaceId ? NEW_SESSION_PAGE : p)) as Panes;
}

export function switchSpace(spaceId: ID): void {
  const s = getState();
  if (s.activeSpaceId === spaceId || !s.spaces.some((sp) => sp.id === spaceId)) return;
  const panes = validPanes(s, spaceId, s.spacePanes[spaceId]);
  setState({
    activeSpaceId: spaceId,
    panes,
    focusedPane: 0,
    spacePanes: { ...s.spacePanes, [s.activeSpaceId]: s.panes, [spaceId]: panes },
  });
  for (const i of visiblePanes(getState())) {
    const id = paneTabId(getState(), i);
    if (id) wakeIfNeeded(id);
  }
}

export function toggleSplit(): void {
  const s = getState();
  if (s.split.enabled) {
    setState({ split: { ...s.split, enabled: false }, focusedPane: 0 });
    return;
  }
  const left = paneTabId(s, 0);
  let right = s.panes[1];
  if (right.kind === 'tab' && (!s.tabs[right.tabId] || right.tabId === left)) right = NEW_SESSION_PAGE;
  if (right.kind === 'page' && right.page === 'new-session') {
    const other = tabsInSpace(s, s.activeSpaceId)
      .filter((t) => t.id !== left)
      .sort((a, b) => b.lastActiveAt - a.lastActiveAt)[0];
    if (other) right = { kind: 'tab', tabId: other.id };
  }
  setState({ split: { ...s.split, enabled: true } });
  commitPanes([s.panes[0], right], 1);
  if (right.kind === 'tab') wakeIfNeeded(right.tabId);
}

export function setSplitRatio(ratio: number): void {
  const snapped = [1 / 3, 0.5, 2 / 3].find((r) => Math.abs(r - ratio) < 0.02) ?? ratio;
  setState((s) => ({ split: { ...s.split, ratio: Math.min(0.75, Math.max(0.25, snapped)) } }));
}

export function toggleDrawer(tab?: DrawerTab): void {
  setState((s) => {
    if (tab && (!s.drawer.open || s.drawer.tab !== tab)) return { drawer: { open: true, tab } };
    return { drawer: { ...s.drawer, open: !s.drawer.open } };
  });
}

export function toggleSidebar(): void {
  setState((s) => ({ sidebarOpen: !s.sidebarOpen }));
}

/** F6 cycles focus: left pane → right pane → drawer → sidebar. */
export function cycleFocus(dir: 1 | -1): void {
  const s = getState();
  const regions: Array<'pane-0' | 'pane-1' | 'drawer' | 'sidebar'> = ['pane-0'];
  if (s.split.enabled) regions.push('pane-1');
  if (s.drawer.open) regions.push('drawer');
  if (s.sidebarOpen) regions.push('sidebar');
  const active = document.activeElement?.closest('[data-region]')?.getAttribute('data-region');
  const current = active && regions.includes(active as never) ? (active as (typeof regions)[number]) : `pane-${s.focusedPane}`;
  const idx = regions.indexOf(current as (typeof regions)[number]);
  const next = regions[(idx + dir + regions.length) % regions.length] ?? 'pane-0';
  if (next === 'pane-0' || next === 'pane-1') {
    const i: PaneIndex = next === 'pane-0' ? 0 : 1;
    if (paneTabId(s, i)) focusPane(i);
    else {
      setState({ focusedPane: i });
      document.querySelector<HTMLElement>(`[data-region="${next}"] [data-autofocus], [data-region="${next}"]`)?.focus();
    }
    return;
  }
  document
    .querySelector<HTMLElement>(`[data-region="${next}"] textarea, [data-region="${next}"] button, [data-region="${next}"]`)
    ?.focus();
}

export function describeTab(tab: Tab): string {
  return `${sessionLabel(tab)}${tab.title ? ` · ${tab.title}` : ''}`;
}
