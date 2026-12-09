'use client';

import { Plus } from 'lucide-react';
import { useState } from 'react';
import type { Note } from '@acc/contracts';
import { setState, useApp } from '@/core/store';
import { createNote } from '@/features/notes';
import { cn, timeAgo } from '@/shared/lib';
import { Button, Input } from '@/shared/ui';
import { NoteEditor } from '../right-drawer/NoteEditor';

const SCOPE_LABEL: Record<Note['scope'], string> = {
  chat: 'Chat notes',
  space: 'Space notes',
  provider: 'Provider notes',
  global: 'Global notes',
};

export function NotesPage() {
  const notes = useApp((s) => s.notes);
  const spaces = useApp((s) => s.spaces);
  const selectedId = useApp((s) => s.selectedNoteId);
  const [filter, setFilter] = useState('');
  const q = filter.toLowerCase();
  const visible = notes.filter((n) => `${n.title} ${n.bodyMd}`.toLowerCase().includes(q));
  const selected = notes.find((n) => n.id === selectedId) ?? visible[0] ?? null;
  const groups = (['chat', 'space', 'global', 'provider'] as const)
    .map((scope) => ({ scope, items: visible.filter((n) => n.scope === scope) }))
    .filter((g) => g.items.length);

  return (
    <div className="flex h-full">
      <div className="flex w-72 shrink-0 flex-col border-r border-border">
        <div className="flex gap-1.5 p-2">
          <Input value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="Search notes…" />
          <Button size="sm" className="h-8" title="New global note" onClick={() => void createNote('global')}>
            <Plus className="h-4 w-4" />
          </Button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-1.5 pb-2">
          {groups.map((g) => (
            <div key={g.scope} className="mb-2">
              <div className="px-2 py-1 text-[11px] font-semibold uppercase tracking-wide text-faint">{SCOPE_LABEL[g.scope]}</div>
              {g.items.map((n) => (
                <button
                  key={n.id}
                  type="button"
                  onClick={() => setState({ selectedNoteId: n.id })}
                  className={cn(
                    'flex w-full flex-col rounded-md px-2 py-1.5 text-left',
                    n.id === selected?.id ? 'bg-panel-3 text-text' : 'text-muted hover:bg-panel-2 hover:text-text',
                  )}
                >
                  <span className="truncate">{n.title || 'Untitled'}</span>
                  <span className="truncate text-[10px] text-faint">
                    {n.scope === 'space' ? `${spaces.find((sp) => sp.id === n.spaceId)?.name ?? 'Deleted space'} · ` : ''}
                    {n.scope === 'chat' && n.chatKey ? `${n.chatKey.replace(/^https?:\/\//, '')} · ` : ''}
                    {timeAgo(n.updatedAt)}
                  </span>
                </button>
              ))}
            </div>
          ))}
          {notes.length === 0 ? <p className="px-2 py-4 text-[12px] text-faint">No notes yet. Notes you write in the drawer show up here too.</p> : null}
        </div>
      </div>
      <div className="flex min-w-0 flex-1 flex-col p-6">
        {selected ? <NoteEditor key={selected.id} note={selected} /> : <p className="text-muted">Select or create a note.</p>}
      </div>
    </div>
  );
}
