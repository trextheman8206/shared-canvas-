'use client';

import { Eye, Pencil, Trash2 } from 'lucide-react';
import { useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import type { Note } from '@acc/contracts';
import { deleteNote, editNote } from '@/features/notes';
import { timeAgo } from '@/shared/lib';
import { IconButton, Input, Textarea } from '@/shared/ui';
import { confirmAction } from '../dialogs/AppDialogs';

/** Markdown note editor with a preview toggle. Saves automatically. */
export function NoteEditor({ note, compact = false }: { note: Note; compact?: boolean }) {
  const [preview, setPreview] = useState(false);
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2" data-testid="note-editor">
      <div className="flex items-center gap-1">
        <Input
          value={note.title}
          onChange={(e) => editNote(note.id, { title: e.target.value })}
          placeholder="Title"
          className="h-7 border-transparent bg-transparent px-1 font-semibold focus:bg-panel-2"
          data-testid="note-title"
        />
        <IconButton label={preview ? 'Edit' : 'Preview'} onClick={() => setPreview((p) => !p)}>
          {preview ? <Pencil className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
        </IconButton>
        <IconButton
          label="Delete note"
          onClick={() =>
            confirmAction({
              title: 'Delete this note?',
              body: `"${note.title || 'Untitled'}" will be removed from this computer.`,
              confirmLabel: 'Delete',
              danger: true,
              onConfirm: () => deleteNote(note.id),
            })
          }
        >
          <Trash2 className="h-3.5 w-3.5" />
        </IconButton>
      </div>
      {preview ? (
        <div className="markdown selectable min-h-0 flex-1 overflow-auto rounded-md border border-border bg-panel-2 p-3 leading-relaxed">
          {note.bodyMd.trim() ? <ReactMarkdown remarkPlugins={[remarkGfm]}>{note.bodyMd}</ReactMarkdown> : <p className="text-faint">Nothing yet.</p>}
        </div>
      ) : (
        <Textarea
          value={note.bodyMd}
          onChange={(e) => editNote(note.id, { bodyMd: e.target.value })}
          placeholder="Write in Markdown…"
          className={compact ? 'min-h-[160px] flex-1 font-mono text-[12px]' : 'min-h-0 flex-1 font-mono text-[12px]'}
          data-testid="note-body"
        />
      )}
      <div className="text-[11px] text-faint">Saved locally · edited {timeAgo(note.updatedAt)}</div>
    </div>
  );
}
