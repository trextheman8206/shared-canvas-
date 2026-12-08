'use client';

import { Plus } from 'lucide-react';
import { useShallow } from 'zustand/react/shallow';
import { setState, useApp, type NotesScope } from '@/core/store';
import { chatContext, createNote, notesFor } from '@/features/notes';
import { cn, timeAgo } from '@/shared/lib';
import { Button } from '@/shared/ui';
import { NoteEditor } from './NoteEditor';

const SCOPES: Array<{ id: NotesScope; label: string }> = [
  { id: 'chat', label: 'This chat' },
  { id: 'space', label: 'This space' },
  { id: 'global', label: 'Global' },
];

export function ContextNotes() {
  const scope = useApp((s) => s.notesScope);
  const notes = useApp(useShallow((s) => notesFor(s, s.notesScope)));
  const selectedId = useApp((s) => s.selectedNoteId);
  const ctxTitle = useApp((s) => chatContext(s)?.title ?? null);
  const selected = notes.find((n) => n.id === selectedId) ?? notes[0] ?? null;

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2 p-3">
      <div className="flex rounded-md border border-border bg-panel-2 p-0.5" role="tablist" aria-label="Note scope">
        {SCOPES.map((s) => (
          <button
            key={s.id}
            type="button"
            role="tab"
            aria-selected={scope === s.id}
            onClick={() => setState({ notesScope: s.id, selectedNoteId: null })}
            className={cn('h-6 flex-1 rounded text-[12px]', scope === s.id ? 'bg-panel-3 text-text' : 'text-muted hover:text-text')}
          >
            {s.label}
          </button>
        ))}
      </div>
      {scope === 'chat' ? (
        <p className="truncate text-[11px] text-faint">{ctxTitle ? `Attached to: ${ctxTitle}` : 'Focus an AI session to see its notes.'}</p>
      ) : null}

      <div className="flex max-h-36 flex-col gap-0.5 overflow-y-auto">
        {notes.map((n) => (
          <button
            key={n.id}
            type="button"
            onClick={() => setState({ selectedNoteId: n.id })}
            className={cn(
              'flex items-center gap-2 rounded px-2 py-1 text-left',
              selected?.id === n.id ? 'bg-panel-3 text-text' : 'text-muted hover:bg-panel-2 hover:text-text',
            )}
          >
            <span className="min-w-0 flex-1 truncate">{n.title || 'Untitled'}</span>
            <span className="text-[10px] text-faint">{timeAgo(n.updatedAt)}</span>
          </button>
        ))}
      </div>
      <Button size="sm" onClick={() => void createNote(scope)} disabled={scope === 'chat' && !ctxTitle} data-testid="new-note">
        <Plus className="h-3.5 w-3.5" /> New note
      </Button>

      {selected ? (
        <NoteEditor key={selected.id} note={selected} compact />
      ) : (
        <p className="py-6 text-center text-[12px] text-faint">No notes here yet.</p>
      )}
    </div>
  );
}
