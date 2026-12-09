import { matchShortcut, type BootstrapData, type Tab } from '@acc/contracts';
import { detectBrowser } from '@/features/browser';
import { installComposerSync } from '@/features/composer';
import { applyViewEvent } from '@/features/events';
import { runAction } from '@/features/actions';
import { flushNoteSaves } from '@/features/notes';
import { api } from '@/shared/api';
import { host } from '@/shared/host';
import { EMPTY_RUNTIME, NEW_SESSION_PAGE, getState, setState, tabsInSpace, useApp, type Panes } from './store';

let started = false;

function dataState(data: BootstrapData) {
  const tabs: Record<string, Tab> = Object.fromEntries(data.tabs.map((t) => [t.id, t]));
  const prev = getState().runtime;
  const runtime = Object.fromEntries(
    data.tabs.map((t) => [
      t.id,
      prev[t.id] ?? { ...EMPTY_RUNTIME, snapshotUrl: t.snapshotPath ? `acc-snapshot://snap/${t.id}.jpg?v=${t.updatedAt}` : null },
    ]),
  );
  return {
    platform: data.platform,
    profiles: data.profiles,
    providers: data.providers,
    spaces: data.spaces,
    folders: data.folders,
    tabs,
    runtime,
    pinned: data.pinnedChats,
    favorites: data.favorites,
    templates: data.templates,
    history: data.history,
    notes: data.notes,
    clips: data.clips,
    settings: data.settings,
    closedTabCount: data.closedTabCount,
  };
}

/** Re-reads everything from main after a bulk change (an import), keeping the layout and live views. */
export async function reloadData(): Promise<void> {
  setState(dataState(await api('app.bootstrap')));
}

/** Loads data from main, restores the persisted layout and wires events and shortcuts. */
export async function bootstrap(): Promise<void> {
  if (started) return;
  started = true;

  const data = await api('app.bootstrap');
  setState(dataState(data));
  void detectBrowser();
  const tabs = getState().tabs;

  await useApp.persist.rehydrate();

  // Repair layout references that no longer exist.
  const s = getState();
  const activeSpaceId = s.spaces.some((sp) => sp.id === s.activeSpaceId) ? s.activeSpaceId : (s.spaces[0]?.id ?? '');
  const fix = (p: Panes[number]): Panes[number] =>
    p.kind === 'tab' && tabs[p.tabId]?.spaceId !== activeSpaceId ? NEW_SESSION_PAGE : p;
  let panes: Panes = [fix(s.panes[0]), fix(s.panes[1])];
  if (panes[0].kind === 'page' && panes[0].page === 'new-session') {
    const recent = tabsInSpace(getState(), activeSpaceId).sort((a, b) => b.lastActiveAt - a.lastActiveAt)[0];
    if (recent && !(panes[1].kind === 'tab' && panes[1].tabId === recent.id)) panes = [{ kind: 'tab', tabId: recent.id }, panes[1]];
  }
  const spacePanes = Object.fromEntries(
    Object.entries(s.spacePanes).filter(([id]) => s.spaces.some((sp) => sp.id === id)),
  );
  setState({ activeSpaceId, panes, spacePanes, ready: true });

  host().on(applyViewEvent);
  installComposerSync();

  window.addEventListener(
    'keydown',
    (e) => {
      const st = getState();
      if (st.recordingShortcut) return; // the shortcut editor wants this key
      const id = matchShortcut(
        { code: e.code, ctrl: e.ctrlKey, shift: e.shiftKey, alt: e.altKey, meta: e.metaKey },
        st.platform,
        'global',
        st.settings.shortcuts.overrides,
      );
      if (!id) return;
      e.preventDefault();
      e.stopPropagation();
      runAction(id);
    },
    true,
  );
  window.addEventListener('beforeunload', flushNoteSaves);
}
