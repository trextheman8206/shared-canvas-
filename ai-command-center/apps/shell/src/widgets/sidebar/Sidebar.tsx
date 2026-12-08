'use client';

import { Moon, Pin, Plus, RotateCcw, Trash2, X } from 'lucide-react';
import { useShallow } from 'zustand/react/shallow';
import type { PinnedChat, Tab } from '@acc/contracts';
import { paneTabId, tabsInSpace, useApp, visiblePanes } from '@/core/store';
import { deleteSpace } from '@/features/catalog';
import { activateTab, closeTab, moveTab, openPage, openPinned, reopenClosedTab, unpin } from '@/features/tabs';
import { ProfileDot, ProviderIcon } from '@/entities/ProviderIcon';
import { cn } from '@/shared/lib';
import { IconButton, SectionLabel, Spinner } from '@/shared/ui';
import { confirmAction } from '../dialogs/AppDialogs';

const DRAG_TYPE = 'application/x-acc-tab';

function TabRow({ tab, index, inPane }: { tab: Tab; index: number; inPane: boolean }) {
  const rt = useApp((s) => s.runtime[tab.id]);
  const provider = useApp((s) => s.providers.find((p) => p.id === tab.providerId));
  const profile = useApp((s) => s.profiles.find((p) => p.id === tab.profileId));
  const sleeping = !rt || rt.lifecycle === 'none' || rt.lifecycle === 'hibernated';
  const state = rt?.crashed ? 'crashed' : rt?.lifecycle ?? 'none';

  return (
    <div
      role="button"
      tabIndex={0}
      draggable
      data-testid="tab-row"
      data-tab-id={tab.id}
      data-state={state}
      onDragStart={(e) => {
        e.dataTransfer.setData(DRAG_TYPE, tab.id);
        e.dataTransfer.effectAllowed = 'move';
      }}
      onDragOver={(e) => {
        if (e.dataTransfer.types.includes(DRAG_TYPE)) e.preventDefault();
      }}
      onDrop={(e) => {
        const id = e.dataTransfer.getData(DRAG_TYPE);
        if (id && id !== tab.id) void moveTab(id, tab.id);
      }}
      onClick={() => activateTab(tab.id)}
      onAuxClick={(e) => {
        if (e.button === 1) void closeTab(tab.id);
      }}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          activateTab(tab.id);
        }
      }}
      title={`${tab.title}\n${tab.url}`}
      className={cn(
        'group mx-1.5 flex h-8 cursor-default items-center gap-2 rounded-md px-2',
        inPane ? 'bg-panel-3 text-text' : 'text-muted hover:bg-panel-2 hover:text-text',
      )}
    >
      <ProviderIcon provider={provider} faviconUrl={tab.faviconUrl} className={sleeping ? 'opacity-60' : ''} />
      <span className="min-w-0 flex-1 truncate">{tab.title || provider?.name}</span>
      {rt?.loading ? <Spinner /> : null}
      {sleeping ? <Moon className="h-3 w-3 shrink-0 text-faint" aria-label="Hibernated" /> : null}
      {tab.keepAlive ? <Pin className="h-3 w-3 shrink-0 text-accent" aria-label="Kept awake" /> : null}
      <ProfileDot color={profile?.color} />
      {index <= 9 ? <span className="w-3 text-right text-[10px] text-faint group-hover:hidden">{index}</span> : null}
      <IconButton
        label="Close tab"
        className="hidden h-5 w-5 group-hover:inline-flex"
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

function PinnedRow({ pin }: { pin: PinnedChat }) {
  const provider = useApp((s) => s.providers.find((p) => p.id === pin.providerId));
  const profile = useApp((s) => s.profiles.find((p) => p.id === pin.profileId));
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
  const tabs = useApp(useShallow((s) => tabsInSpace(s, s.activeSpaceId)));
  const pins = useApp(useShallow((s) => s.pinned.filter((p) => p.spaceId === s.activeSpaceId || p.spaceId === null)));
  const inPane = useApp(useShallow((s) => visiblePanes(s).map((i) => paneTabId(s, i))));
  const closedCount = useApp((s) => s.closedTabCount);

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
                body: `Its ${tabs.length} tab(s) close. Notes and pinned chats stay.`,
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

      <div className="min-h-0 flex-1 overflow-y-auto py-1">
        {pins.length ? (
          <>
            <SectionLabel>Pinned chats</SectionLabel>
            {pins.map((p) => (
              <PinnedRow key={p.id} pin={p} />
            ))}
          </>
        ) : null}

        <SectionLabel>Tabs · {tabs.length}</SectionLabel>
        {tabs.length === 0 ? <p className="px-4 py-2 text-[12px] text-faint">No tabs in this space yet.</p> : null}
        {tabs.map((t, i) => (
          <TabRow key={t.id} tab={t} index={i + 1} inPane={inPane.includes(t.id)} />
        ))}
        <div
          className="h-6"
          onDragOver={(e) => {
            if (e.dataTransfer.types.includes(DRAG_TYPE)) e.preventDefault();
          }}
          onDrop={(e) => {
            const id = e.dataTransfer.getData(DRAG_TYPE);
            if (id) void moveTab(id, null);
          }}
        />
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
