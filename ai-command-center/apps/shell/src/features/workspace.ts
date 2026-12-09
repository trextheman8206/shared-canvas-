import type { Favorite, FavoriteKind, Folder, ID, Tab } from '@acc/contracts';
import { getState, patchTab, setState, tabsInSpace } from '@/core/store';
import { api } from '@/shared/api';
import { applyTemplate } from './composer';
import { activateTab, openPage, openPinned, openSession } from './tabs';
import { showToast, toastError } from './toast';

// Folders (inside a space's sidebar) and favorites (the grid at the top of the sidebar).

/* ── Folders ────────────────────────────────────────────────────────── */

function putFolder(f: Folder): void {
  setState((s) => ({ folders: s.folders.some((x) => x.id === f.id) ? s.folders.map((x) => (x.id === f.id ? f : x)) : [...s.folders, f] }));
}

export async function createFolder(name = 'New folder', withTabId?: ID): Promise<Folder | null> {
  try {
    const folder = await api('folders.create', { spaceId: getState().activeSpaceId, name });
    putFolder(folder);
    if (withTabId) await moveTabTo(withTabId, folder.id, null);
    setState({ renamingFolderId: folder.id });
    return folder;
  } catch (err) {
    toastError(err);
    return null;
  }
}

export async function updateFolder(id: ID, patch: Partial<Pick<Folder, 'name' | 'collapsed'>>): Promise<void> {
  const cur = getState().folders.find((f) => f.id === id);
  if (cur) putFolder({ ...cur, ...patch }); // optimistic: collapsing should feel instant
  try {
    putFolder(await api('folders.update', { id, patch }));
  } catch (err) {
    if (cur) putFolder(cur);
    toastError(err);
  }
}

export async function deleteFolder(id: ID): Promise<void> {
  try {
    const moved = await api('folders.delete', { id });
    setState((s) => ({ folders: s.folders.filter((f) => f.id !== id) }));
    for (const t of moved) patchTab(t.id, { folderId: null, sortKey: t.sortKey });
  } catch (err) {
    toastError(err);
  }
}

export async function moveFolder(id: ID, beforeId: ID | null): Promise<void> {
  try {
    putFolder(await api('folders.move', { id, beforeId }));
  } catch (err) {
    toastError(err);
  }
}

/** Moves a tab into a folder (null = loose tabs) of the active space, before `beforeId` or at the end. */
export async function moveTabTo(tabId: ID, folderId: ID | null, beforeId: ID | null): Promise<void> {
  try {
    const tab = await api('tabs.move', { id: tabId, spaceId: getState().activeSpaceId, folderId, beforeId });
    patchTab(tabId, { sortKey: tab.sortKey, spaceId: tab.spaceId, folderId: tab.folderId });
    if (folderId) {
      const folder = getState().folders.find((f) => f.id === folderId);
      if (folder?.collapsed) void updateFolder(folderId, { collapsed: false });
    }
  } catch (err) {
    toastError(err);
  }
}

/* ── Favorites ──────────────────────────────────────────────────────── */

export async function addFavorite(kind: FavoriteKind, refId: ID, profileId: ID | null = null): Promise<void> {
  try {
    const fav = await api('favorites.add', { kind, refId, profileId });
    setState((s) => ({ favorites: s.favorites.some((f) => f.id === fav.id) ? s.favorites : [...s.favorites, fav] }));
    showToast('Added to favorites.', 'ok');
  } catch (err) {
    toastError(err);
  }
}

export function addSessionFavorite(tab: Tab): Promise<void> {
  return addFavorite('session', tab.providerId, tab.profileId);
}

export function isFavorite(kind: FavoriteKind, refId: ID, profileId: ID | null = null): boolean {
  return getState().favorites.some((f) => f.kind === kind && f.refId === refId && (kind !== 'session' || f.profileId === profileId));
}

export async function removeFavorite(id: ID): Promise<void> {
  try {
    await api('favorites.remove', { id });
    setState((s) => ({ favorites: s.favorites.filter((f) => f.id !== id) }));
  } catch (err) {
    toastError(err);
  }
}

export async function moveFavorite(id: ID, beforeId: ID | null): Promise<void> {
  try {
    const fav = await api('favorites.move', { id, beforeId });
    setState((s) => ({ favorites: s.favorites.map((f) => (f.id === id ? fav : f)) }));
  } catch (err) {
    toastError(err);
  }
}

/** Whether the thing a favorite points at still exists. */
export function favoriteTarget(f: Favorite) {
  const s = getState();
  switch (f.kind) {
    case 'session':
      return s.providers.find((p) => p.id === f.refId && p.enabled) ?? null;
    case 'pinned-chat':
      return s.pinned.find((p) => p.id === f.refId) ?? null;
    case 'prompt':
      return s.templates.find((t) => t.id === f.refId) ?? null;
    case 'note':
      return s.notes.find((n) => n.id === f.refId) ?? null;
  }
}

/** A session favorite goes to that provider × profile in this space: its most recent tab, or a new one. */
export async function openFavorite(f: Favorite): Promise<void> {
  const s = getState();
  switch (f.kind) {
    case 'session': {
      if (!f.profileId) return;
      const existing = tabsInSpace(s, s.activeSpaceId)
        .filter((t) => t.providerId === f.refId && t.profileId === f.profileId)
        .sort((a, b) => b.lastActiveAt - a.lastActiveAt)[0];
      if (existing) activateTab(existing.id);
      else await openSession({ providerId: f.refId, profileId: f.profileId });
      return;
    }
    case 'pinned-chat': {
      const pin = s.pinned.find((p) => p.id === f.refId);
      if (pin) await openPinned(pin);
      return;
    }
    case 'prompt':
      applyTemplate(f.refId);
      return;
    case 'note':
      setState({ selectedNoteId: f.refId });
      openPage('notes');
      return;
  }
}
