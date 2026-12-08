'use client';

import { NotebookPen, Sparkles, X } from 'lucide-react';
import { formatShortcut } from '@acc/contracts';
import { setState, useApp } from '@/core/store';
import { cn } from '@/shared/lib';
import { IconButton } from '@/shared/ui';
import { ContextNotes } from './ContextNotes';
import { PromptComposer } from './PromptComposer';

export function RightDrawer() {
  const tab = useApp((s) => s.drawer.tab);
  const platform = useApp((s) => s.platform);
  const tabs = [
    { id: 'composer' as const, label: 'Composer', icon: Sparkles, key: formatShortcut('drawer.composer', platform) },
    { id: 'notes' as const, label: 'Notes', icon: NotebookPen, key: formatShortcut('drawer.notes', platform) },
  ];
  return (
    <aside data-region="drawer" data-testid="right-drawer" className="flex w-[360px] shrink-0 flex-col border-l border-border bg-panel">
      <div className="flex h-9 shrink-0 items-center gap-1 border-b border-border px-2" role="tablist">
        {tabs.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={tab === t.id}
            title={`${t.label} (${t.key})`}
            onClick={() => setState({ drawer: { open: true, tab: t.id } })}
            className={cn(
              'flex h-7 items-center gap-1.5 rounded-md px-2.5 text-[12px]',
              tab === t.id ? 'bg-panel-3 text-text' : 'text-muted hover:text-text',
            )}
          >
            <t.icon className="h-3.5 w-3.5" />
            {t.label}
          </button>
        ))}
        <div className="flex-1" />
        <IconButton label="Close drawer" onClick={() => setState((s) => ({ drawer: { ...s.drawer, open: false } }))}>
          <X className="h-4 w-4" />
        </IconButton>
      </div>
      {tab === 'composer' ? <PromptComposer /> : <ContextNotes />}
    </aside>
  );
}
