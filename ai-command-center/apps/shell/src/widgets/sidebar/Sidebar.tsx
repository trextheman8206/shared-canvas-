'use client';

import { ChevronRight, FileText, Folder as FolderIcon, FolderPlus, MessageSquare, Moon, Pencil, Pin, Plus, RotateCcw, Sparkles, Star, Trash2, X } from 'lucide-react';
import { useEffect, useRef, useState, type DragEvent, type KeyboardEvent, type ReactNode } from 'react';
import { useShallow } from 'zustand/react/shallow';
import type { Favorite, Folder, PinnedChat, Tab } from '@acc/contracts';
import { foldersInSpace, orderedTabs, paneTabId, setState, tabsInSpace, useApp, visiblePanes } from '@/core/store';
import { deleteSpace } from '@/features/catalog';
import { activateTab, closeTab, openPage, openPinned, reopenClosedTab, unpin } from '@/features/tabs';
import {
  addFavorite,
  addSessionFavorite,
  createFolder,
  deleteFolder,
  favoriteTarget,
  moveFavorite,
  moveFolder,
  moveTabTo,
  openFavorite,
  removeFavorite,
  updateFolder,
} from '@/features/workspace';
import { ProfileDot, ProviderIcon } from '@/entities/ProviderIcon';
import { cn } from '@/shared/lib';
import { IconButton, SectionLabel, Spinner } from '@/shared/ui';
import { confirmAction } from '../dialogs/AppDialogs';

const DRAG_TAB = 'application/x-acc-tab';
const DRAG_FOLDER = 'application/x-acc-folder';
const DRAG_FAV = 'application/x-acc-favorite';

/** Highlight while something droppable is over an element. */
function useDrop(accepts: string[], onDrop: (type: string, id: string) => void) {
  const [over, setOver] = useState(false);
  const ok = (e: DragEvent) => accepts.some((t) => e.dataTransfer.types.includes(t));
  return {
    over,
    handlers: {
      onDragOver: (e: DragEvent) => {
        if (!ok(e)) return;
        e.preventDefault();
        e.stopPropagation();
        if (!over) setOver(true);
      },
      onDragLeave: () => setOver(false),
      onDrop: (e: DragEvent) => {
        setOver(false);
        for (const t of accepts) {
          const id = e.dataTransfer.getData(t);
          if (id) {
            e.preventDefault();
            e.stopPropagation();
            onDrop(t, id);
            return;
          }
        }
      },
    },
  };
}

/* ── Favorites grid ─────────────────────────────────────────────────── */

function FavoriteTile({ fav }: { fav: Favorite }) {
  const target = useApp(() => favoriteTarget(fav));
  const provider = useApp((s) => (fav.kind === 'session' ? s.providers.find((p) => p.id === fav.refId) : undefined));
  const profile = useApp((s) => s.profiles.find((p) => p.id === fav.profileId));
  const pinProvider = useApp((s) => {
    if (fav.kind !== 'pinned-chat') return undefined;
    const pin = s.pinned.find((p) => p.id === fav.refId);
    return s.providers.find((p) => p.id === pin?.providerId);
  });
  const drop = useDrop([DRAG_FAV], (_t, id) => id !== fav.id && void moveFavorite(id, fav.id));
  if (!target) return null;

  const label =
    fav.kind === 'session' ? `${provider?.name ?? ''}${profile ? ` · ${profile.name}` : ''}` : 'title' in target ? target.title || 'Untitled' : '';
  const icon =
    fav.kind === 'session' ? (
      <ProviderIcon provider={provider} size={20} />
    ) : fav.kind === 'pinned-chat' ? (
      pinProvider ? <ProviderIcon provider={pinProvider} size={20} /> : <MessageSquare className="h-5 w-5 text-muted" />
    ) : fav.kind === 'prompt' ? (
      <Sparkles className="h-5 w-5 text-muted" />
    ) : (
      <FileText className="h-5 w-5 text-muted" />
    );

  return (
    <div
      role="button"
      tabIndex={0}
      draggable
      title={label}
      aria-label={`Favorite: ${label}`}
      data-testid="favorite-tile"
      data-kind={fav.kind}
      onDragStart={(e) => {
        e.dataTransfer.setData(DRAG_FAV, fav.id);
        e.dataTransfer.effectAllowed = 'move';
      }}
      {...drop.handlers}
      onClick={() => void openFavorite(fav)}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          void openFavorite(fav);
        } else if (e.key === 'Delete') void removeFavorite(fav.id);
      }}
      className={cn(
        'group relative flex h-11 cursor-default items-center justify-center rounded-lg border bg-panel-2 hover:bg-panel-3',
        drop.over ? 'border-accent' : 'border-border',
      )}
    >
      {icon}
      {fav.kind === 'session' && profile ? (
        <span className="absolute bottom-1 right-1">
          <ProfileDot color={profile.color} />
        </span>
      ) : fav.kind === 'pinned-chat' ? (
        <Pin className="absolute bottom-1 right-1 h-2.5 w-2.5 text-faint" />
      ) : null}
      <button
        type="button"
        aria-label={`Remove ${label} from favorites`}
        title="Remove from favorites"
        onClick={(e) => {
          e.stopPropagation();
          void removeFavorite(fav.id);
        }}
        className="absolute -right-1 -top-1 hidden h-4 w-4 items-center justify-center rounded-full border border-border bg-panel text-faint hover:text-text group-hover:flex"
      >
        <X className="h-2.5 w-2.5" />
      </button>
    </div>
  );
}

function FavoritesGrid() {
  const favorites = useApp(useShallow((s) => [...s.favorites].sort((a, b) => (a.sortKey < b.sortKey ? -1 : 1))));
  const live = useApp(useShallow((s) => s.favorites.filter((f) => favoriteTarget(f)).map((f) => f.id)));
  if (!live.length) return null;
  return (
    <div className="border-b border-border p-2" data-testid="favorites-grid">
      <div className="grid grid-cols-4 gap-1.5">
        {favorites.map((f) => (
          <FavoriteTile key={f.id} fav={f} />
        ))}
      </div>
    </div>
  );
}

/* ── Tab tree ───────────────────────────────────────────────────────── */

function TabRow({ tab, index, inPane, level, tabStop }: { tab: Tab; index: number | null; inPane: boolean; level: 1 | 2; tabStop: boolean }) {
  const rt = useApp((s) => s.runtime[tab.id]);
  const provider = useApp((s) => s.providers.find((p) => p.id === tab.providerId));
  const profile = useApp((s) => s.profiles.find((p) => p.id === tab.profileId));
  const favorite = useApp((s) => s.favorites.some((f) => f.kind === 'session' && f.refId === tab.providerId && f.profileId === tab.profileId));
  const sleeping = !rt || rt.lifecycle === 'none' || rt.lifecycle === 'hibernated';
  const state = rt?.crashed ? 'crashed' : (rt?.lifecycle ?? 'none');
  const drop = useDrop([DRAG_TAB], (_t, id) => id !== tab.id && void moveTabTo(id, tab.folderId, tab.id));

  return (
    <div
      role="treeitem"
      aria-level={level}
      aria-selected={inPane}
      tabIndex={tabStop ? 0 : -1}
      draggable
      data-testid="tab-row"
      data-tab-id={tab.id}
      data-folder-id={tab.folderId ?? ''}
      data-state={state}
      onDragStart={(e) => {
        e.dataTransfer.setData(DRAG_TAB, tab.id);
        e.dataTransfer.effectAllowed = 'move';
      }}
      {...drop.handlers}
      onClick={() => activateTab(tab.id)}
      onAuxClick={(e) => {
        if (e.button === 1) void closeTab(tab.id);
      }}
      title={`${tab.title}\n${tab.url}`}
      className={cn(
        'group mx-1.5 flex h-8 cursor-default items-center gap-2 rounded-md px-2 outline-none focus-visible:ring-1 focus-visible:ring-accent',
        level === 2 && 'pl-6',
        inPane ? 'bg-panel-3 text-text' : 'text-muted hover:bg-panel-2 hover:text-text',
        drop.over && 'shadow-[inset_0_2px_0_var(--color-accent)]',
      )}
    >
      <ProviderIcon provider={provider} faviconUrl={tab.faviconUrl} className={sleeping ? 'opacity-60' : ''} />
      <span className="min-w-0 flex-1 truncate">{tab.title || provider?.name}</span>
      {rt?.loading ? <Spinner /> : null}
      {sleeping ? <Moon className="h-3 w-3 shrink-0 text-faint" aria-label="Hibernated" /> : null}
      {tab.keepAlive ? <Pin className="h-3 w-3 shrink-0 text-accent" aria-label="Kept awake" /> : null}
      <ProfileDot color={profile?.color} />
      {index !== null && index <= 9 ? <span className="w-3 text-right text-[10px] text-faint group-hover:hidden">{index}</span> : null}
      {!favorite ? (
        <IconButton
          label="Add this session to favorites"
          className="hidden h-5 w-5 group-hover:inline-flex"
          tabIndex={-1}
          onClick={(e) => {
            e.stopPropagation();
            void addSessionFavorite(tab);
          }}
        >
          <Star className="h-3 w-3" />
        </IconButton>
      ) : null}
      <IconButton
        label="Close tab"
        className="hidden h-5 w-5 group-hover:inline-flex"
        tabIndex={-1}
        onClick={(e) => {
          e.stopPropagation();
          void closeTab(tab.id);
        }}
      >
        <X className="h-3 w-3" />
      </IconButton>
    </div>
  );
}

function FolderName({ folder }: { folder: Folder }) {
  const renaming = useApp((s) => s.renamingFolderId === folder.id);
  const [name, setName] = useState(folder.name);
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (!renaming) return;
    setName(folder.name);
    requestAnimationFrame(() => ref.current?.select());
  }, [renaming, folder.name]);
  const done = (save: boolean) => {
    setState({ renamingFolderId: null });
    if (save && name.trim() && name.trim() !== folder.name) void updateFolder(folder.id, { name: name.trim() });
  };
  if (!renaming) {
    return (
      <span className="min-w-0 flex-1 truncate" onDoubleClick={() => setState({ renamingFolderId: folder.id })}>
        {folder.name}
      </span>
    );
  }
  return (
    <input
      ref={ref}
      autoFocus
      value={name}
      aria-label="Folder name"
      data-testid="folder-name-input"
      onChange={(e) => setName(e.target.value)}
      onClick={(e) => e.stopPropagation()}
      onKeyDown={(e) => {
        e.stopPropagation();
        if (e.key === 'Enter') done(true);
        if (e.key === 'Escape') done(false);
      }}
      onBlur={() => done(true)}
      className="h-6 min-w-0 flex-1 rounded border border-accent bg-panel-2 px-1 text-text outline-none"
    />
  );
}

function FolderRow({ folder, count, children, tabStop }: { folder: Folder; count: number; children: ReactNode; tabStop: boolean }) {
  const drop = useDrop([DRAG_TAB, DRAG_FOLDER], (type, id) => {
    if (type === DRAG_TAB) void moveTabTo(id, folder.id, null);
    else if (id !== folder.id) void moveFolder(id, folder.id);
  });
  const toggle = () => void updateFolder(folder.id, { collapsed: !folder.collapsed });
  return (
    <div role="none">
      <div
        role="treeitem"
        aria-level={1}
        aria-expanded={!folder.collapsed}
        aria-selected={false}
        tabIndex={tabStop ? 0 : -1}
        draggable
        data-testid="folder-row"
        data-folder-row={folder.id}
        onDragStart={(e) => {
          e.dataTransfer.setData(DRAG_FOLDER, folder.id);
          e.dataTransfer.effectAllowed = 'move';
        }}
        {...drop.handlers}
        onClick={toggle}
        className={cn(
          'group mx-1.5 flex h-8 cursor-default items-center gap-1.5 rounded-md px-2 text-muted outline-none hover:bg-panel-2 hover:text-text focus-visible:ring-1 focus-visible:ring-accent',
          drop.over && 'bg-accent/10 text-text ring-1 ring-accent/50',
        )}
      >
        <ChevronRight className={cn('h-3.5 w-3.5 shrink-0 transition-transform', !folder.collapsed && 'rotate-90')} />
        <FolderIcon className="h-3.5 w-3.5 shrink-0" />
        <FolderName folder={folder} />
        <span className="text-[10px] text-faint group-hover:hidden">{count}</span>
        <IconButton
          label="Rename folder"
          className="hidden h-5 w-5 group-hover:inline-flex"
          tabIndex={-1}
          onClick={(e) => {
            e.stopPropagation();
            setState({ renamingFolderId: folder.id });
          }}
        >
          <Pencil className="h-3 w-3" />
        </IconButton>
        <IconButton
          label="Delete folder"
          className="hidden h-5 w-5 group-hover:inline-flex"
          tabIndex={-1}
          onClick={(e) => {
            e.stopPropagation();
            confirmAction({
              title: `Delete folder "${folder.name}"?`,
              body: count ? `Its ${count} tab(s) stay open, outside any folder.` : 'The folder is empty.',
              confirmLabel: 'Delete folder',
              onConfirm: () => deleteFolder(folder.id),
            });
          }}
        >
          <Trash2 className="h-3 w-3" />
        </IconButton>
      </div>
      {!folder.collapsed ? (
        <div role="group">
          {children}
          {count === 0 ? <p className="py-1 pl-10 text-[11px] text-faint">Drag tabs here</p> : null}
        </div>
      ) : null}
    </div>
  );
}

/** Arrow keys move through the tree; Right/Left open and close folders; Enter opens; Delete closes a tab. */
function onTreeKeyDown(e: KeyboardEvent<HTMLDivElement>) {
  const items = [...e.currentTarget.querySelectorAll<HTMLElement>('[role="treeitem"]')];
  const i = items.indexOf(document.activeElement as HTMLElement);
  const cur = items[i];
  if (!cur || (e.target as HTMLElement).tagName === 'INPUT') return;
  const go = (j: number) => {
    e.preventDefault();
    items[Math.max(0, Math.min(items.length - 1, j))]?.focus();
  };
  const folderId = cur.dataset.folderRow;
  switch (e.key) {
    case 'ArrowDown':
      return go(i + 1);
    case 'ArrowUp':
      return go(i - 1);
    case 'Home':
      return go(0);
    case 'End':
      return go(items.length - 1);
    case 'ArrowRight':
      if (folderId && cur.getAttribute('aria-expanded') === 'false') {
        e.preventDefault();
        void updateFolder(folderId, { collapsed: false });
      } else if (folderId) go(i + 1);
      return;
    case 'ArrowLeft': {
      if (folderId && cur.getAttribute('aria-expanded') === 'true') {
        e.preventDefault();
        void updateFolder(folderId, { collapsed: true });
        return;
      }
      const parent = cur.dataset.folderId;
      if (parent) go(items.findIndex((el) => el.dataset.folderRow === parent));
      return;
    }
    case 'Enter':
    case ' ':
      e.preventDefault();
      cur.click();
      return;
    case 'F2':
      if (folderId) {
        e.preventDefault();
        setState({ renamingFolderId: folderId });
      }
      return;
    case 'Delete':
      if (cur.dataset.tabId) {
        e.preventDefault();
        go(i + 1 < items.length ? i + 1 : i - 1);
        void closeTab(cur.dataset.tabId);
      }
      return;
  }
}

function PinnedRow({ pin }: { pin: PinnedChat }) {
  const provider = useApp((s) => s.providers.find((p) => p.id === pin.providerId));
  const profile = useApp((s) => s.profiles.find((p) => p.id === pin.profileId));
  const favorite = useApp((s) => s.favorites.some((f) => f.kind === 'pinned-chat' && f.refId === pin.id));
  return (
    <div
      role="button"
      tabIndex={0}
      data-testid="pinned-row"
      onClick={() => void openPinned(pin)}
      onKeyDown={(e) => e.key === 'Enter' && void openPinned(pin)}
      title={pin.url}
      className="group mx-1.5 flex h-7 cursor-default items-center gap-2 rounded-md px-2 text-muted hover:bg-panel-2 hover:text-text"
    >
      <ProviderIcon provider={provider} size={14} />
      <span className="min-w-0 flex-1 truncate">{pin.title}</span>
      <ProfileDot color={profile?.color} />
      {!favorite ? (
        <IconButton
          label="Add to favorites"
          className="hidden h-5 w-5 group-hover:inline-flex"
          onClick={(e) => {
            e.stopPropagation();
            void addFavorite('pinned-chat', pin.id);
          }}
        >
          <Star className="h-3 w-3" />
        </IconButton>
      ) : null}
      <IconButton
        label="Unpin"
        className="hidden h-5 w-5 group-hover:inline-flex"
        onClick={(e) => {
          e.stopPropagation();
          void unpin(pin.id);
        }}
      >
        <X className="h-3 w-3" />
      </IconButton>
    </div>
  );
}

export function Sidebar() {
  const space = useApp((s) => s.spaces.find((sp) => sp.id === s.activeSpaceId));
  const spaceCount = useApp((s) => s.spaces.length);
  const defaultProfile = useApp((s) => s.profiles.find((p) => p.id === space?.defaultProfileId));
  const allTabs = useApp(useShallow((s) => tabsInSpace(s, s.activeSpaceId)));
  const folders = useApp(useShallow((s) => foldersInSpace(s, s.activeSpaceId)));
  const visibleOrder = useApp(useShallow((s) => orderedTabs(s, s.activeSpaceId, true).map((t) => t.id)));
  const pins = useApp(useShallow((s) => s.pinned.filter((p) => p.spaceId === s.activeSpaceId || p.spaceId === null)));
  const inPane = useApp(useShallow((s) => visiblePanes(s).map((i) => paneTabId(s, i))));
  const closedCount = useApp((s) => s.closedTabCount);
  const rootDrop = useDrop([DRAG_TAB, DRAG_FOLDER], (type, id) => {
    if (type === DRAG_TAB) void moveTabTo(id, null, null);
    else void moveFolder(id, null);
  });

  const folderIds = new Set(folders.map((f) => f.id));
  const loose = allTabs.filter((t) => !t.folderId || !folderIds.has(t.folderId));
  const indexOf = (id: string) => {
    const i = visibleOrder.indexOf(id);
    return i >= 0 ? i + 1 : null;
  };
  // One tab stop for the whole tree (roving focus): the tab in the focused pane, else the first row.
  const activeId = inPane.find((id) => id && visibleOrder.includes(id)) ?? null;
  const firstIsFolder = !activeId && folders.length > 0;
  const tabRow = (t: Tab, level: 1 | 2) => (
    <TabRow
      key={t.id}
      tab={t}
      level={level}
      index={indexOf(t.id)}
      inPane={inPane.includes(t.id)}
      tabStop={activeId ? t.id === activeId : !firstIsFolder && t.id === loose[0]?.id}
    />
  );

  return (
    <aside data-region="sidebar" className="flex w-[248px] shrink-0 flex-col border-r border-border bg-panel">
      <div className="flex h-10 items-center gap-2 border-b border-border px-3">
        <span className="h-2.5 w-2.5 rounded-sm" style={{ background: space?.color }} />
        <span className="min-w-0 flex-1 truncate font-semibold" data-testid="space-name">
          {space?.name}
        </span>
        {defaultProfile ? (
          <span className="flex items-center gap-1 text-[11px] text-muted" title="Default profile for new sessions here">
            <ProfileDot color={defaultProfile.color} />
            {defaultProfile.name}
          </span>
        ) : null}
        {space && spaceCount > 1 ? (
          <IconButton
            label="Delete space"
            className="h-6 w-6"
            onClick={() =>
              confirmAction({
                title: `Delete space "${space.name}"?`,
                body: `Its ${allTabs.length} tab(s) close. Notes and pinned chats stay.`,
                confirmLabel: 'Delete space',
                danger: true,
                onConfirm: () => deleteSpace(space.id),
              })
            }
          >
            <Trash2 className="h-3.5 w-3.5" />
          </IconButton>
        ) : null}
      </div>

      <FavoritesGrid />

      <div className="min-h-0 flex-1 overflow-y-auto py-1">
        {pins.length ? (
          <>
            <SectionLabel>Pinned chats</SectionLabel>
            {pins.map((p) => (
              <PinnedRow key={p.id} pin={p} />
            ))}
          </>
        ) : null}

        <SectionLabel
          action={
            <IconButton label="New folder" className="h-5 w-5" onClick={() => void createFolder()} data-testid="new-folder">
              <FolderPlus className="h-3.5 w-3.5" />
            </IconButton>
          }
        >
          Tabs · {allTabs.length}
        </SectionLabel>
        {allTabs.length === 0 && folders.length === 0 ? <p className="px-4 py-2 text-[12px] text-faint">No tabs in this space yet.</p> : null}
        <div role="tree" aria-label={`Tabs in ${space?.name ?? 'this space'}`} onKeyDown={onTreeKeyDown} data-testid="tab-tree">
          {folders.map((f, i) => {
            const inside = allTabs.filter((t) => t.folderId === f.id);
            return (
              <FolderRow key={f.id} folder={f} count={inside.length} tabStop={firstIsFolder && i === 0}>
                {inside.map((t) => tabRow(t, 2))}
              </FolderRow>
            );
          })}
          {loose.map((t) => tabRow(t, 1))}
        </div>
        <div className={cn('mx-1.5 h-8 rounded-md', rootDrop.over && 'bg-accent/10 ring-1 ring-accent/40')} data-testid="tab-tree-end" {...rootDrop.handlers} />
      </div>

      <div className="flex flex-col gap-0.5 border-t border-border p-1.5">
        <button
          type="button"
          onClick={() => openPage('new-session')}
          className="flex h-8 items-center gap-2 rounded-md px-2 text-muted hover:bg-panel-2 hover:text-text"
        >
          <Plus className="h-4 w-4" />
          New session
        </button>
        {closedCount > 0 ? (
          <button
            type="button"
            onClick={() => void reopenClosedTab()}
            className="flex h-7 items-center gap-2 rounded-md px-2 text-[12px] text-faint hover:bg-panel-2 hover:text-text"
          >
            <RotateCcw className="h-3.5 w-3.5" />
            Reopen closed tab ({closedCount})
          </button>
        ) : null}
      </div>
    </aside>
  );
}
