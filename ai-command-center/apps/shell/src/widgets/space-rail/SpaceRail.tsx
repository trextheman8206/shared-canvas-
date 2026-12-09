'use client';

import { MemoryStick, NotebookPen, Plus, Search, Settings, Sparkles } from 'lucide-react';
import type { ReactNode } from 'react';
import { formatShortcut } from '@acc/contracts';
import { getState, setState, useApp } from '@/core/store';
import { hibernateTab, openPage, switchSpace } from '@/features/tabs';
import { showToast } from '@/features/toast';
import { cn } from '@/shared/lib';

function RailButton({ label, onClick, children, testId }: { label: string; onClick: () => void; children: ReactNode; testId?: string }) {
  return (
    <button
      type="button"
      title={label}
      aria-label={label}
      onClick={onClick}
      data-testid={testId}
      className="flex h-9 w-9 items-center justify-center rounded-xl text-muted transition-colors hover:bg-panel-3 hover:text-text"
    >
      {children}
    </button>
  );
}

function hibernateBackground(): void {
  const s = getState();
  const ids = Object.entries(s.runtime)
    .filter(([, rt]) => rt.lifecycle === 'background')
    .map(([id]) => id);
  if (!ids.length) {
    showToast('No background tabs to hibernate.');
    return;
  }
  for (const id of ids) void hibernateTab(id);
  showToast(`Hibernating ${ids.length} background tab${ids.length === 1 ? '' : 's'}.`, 'ok');
}

export function SpaceRail() {
  const platform = useApp((s) => s.platform);
  const overrides = useApp((s) => s.settings.shortcuts.overrides);
  const spaces = useApp((s) => s.spaces);
  const activeSpaceId = useApp((s) => s.activeSpaceId);
  const memory = useApp((s) => s.memory);
  const maxLive = useApp((s) => s.settings.hibernation.maxLiveViews);
  const budget = useApp((s) => s.settings.hibernation.memoryBudgetMB);

  return (
    <nav className="flex w-14 shrink-0 flex-col items-center gap-1 border-r border-border bg-panel py-2" aria-label="Spaces and views">
      <RailButton label={`New session (${formatShortcut('tab.new', platform, overrides)})`} onClick={() => openPage('new-session')} testId="rail-new-session">
        <Plus className="h-[18px] w-[18px]" />
      </RailButton>
      <RailButton label={`Search (${formatShortcut('palette.open', platform, overrides)})`} onClick={() => setState({ palette: { open: true, mode: 'all', query: '' } })}>
        <Search className="h-[18px] w-[18px]" />
      </RailButton>
      <RailButton label="Prompt library" onClick={() => openPage('prompts')} testId="rail-prompts">
        <Sparkles className="h-[18px] w-[18px]" />
      </RailButton>
      <RailButton label="Notes" onClick={() => openPage('notes')} testId="rail-notes">
        <NotebookPen className="h-[18px] w-[18px]" />
      </RailButton>

      <div className="my-1.5 h-px w-7 bg-border" />

      {spaces.map((sp) => {
        const active = sp.id === activeSpaceId;
        return (
          <div key={sp.id} className="relative flex w-full justify-center">
            <span
              className={cn(
                'absolute left-0 top-1/2 w-1 -translate-y-1/2 rounded-r-full bg-text transition-all',
                active ? 'h-6' : 'h-0',
              )}
            />
            <button
              type="button"
              title={sp.name}
              aria-label={`Space ${sp.name}`}
              aria-current={active}
              data-testid={`space-${sp.name}`}
              onClick={() => switchSpace(sp.id)}
              className={cn(
                'flex h-9 w-9 items-center justify-center text-[14px] font-semibold text-[#0b1020] transition-all',
                active ? 'rounded-xl' : 'rounded-[18px] opacity-70 hover:rounded-xl hover:opacity-100',
              )}
              style={{ background: sp.color }}
            >
              {sp.icon}
            </button>
          </div>
        );
      })}
      <RailButton label="New space" onClick={() => setState({ dialog: { kind: 'new-space' } })}>
        <Plus className="h-4 w-4" />
      </RailButton>

      <div className="flex-1" />

      <button
        type="button"
        onClick={hibernateBackground}
        data-testid="memory-meter"
        title={`${memory.liveViews} live views using about ${memory.usedMB} MB (limits: ${maxLive} views, ${budget} MB). Click to hibernate all background tabs.`}
        className={cn(
          'flex w-11 flex-col items-center rounded-lg py-1 text-[10px] hover:bg-panel-3',
          memory.liveViews > maxLive || memory.usedMB > budget ? 'text-warn' : 'text-muted',
        )}
      >
        <MemoryStick className="h-4 w-4" />
        <span>
          {memory.liveViews}/{maxLive}
        </span>
      </button>
      <RailButton label="Settings" onClick={() => openPage('settings')} testId="rail-settings">
        <Settings className="h-[18px] w-[18px]" />
      </RailButton>
    </nav>
  );
}
