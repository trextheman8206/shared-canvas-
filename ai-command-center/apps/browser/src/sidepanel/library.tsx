import { ClipboardCopy, ExternalLink, MessageSquarePlus, Plus, Star, Trash2 } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { ulid } from 'ulid';
import { chatKey, type Clip, type Note } from '@acc/contracts';
import { copyText, openUrl } from '../shared/actions';
import { normalizeTags, update } from '../shared/db';
import { aiForUrl, allAis, isWebUrl } from '../shared/providers';
import { AiBadge, Empty, Md, timeAgo } from '../ui/common';
import { useCurrentPage, useStore } from '../ui/hooks';

/* ── Notes ───────────────────────────────────────────────────────── */

function NoteEditor({ note, onClose }: { note: Note; onClose: () => void }) {
  const [title, setTitle] = useState(note.title);
  const [body, setBody] = useState(note.bodyMd);
  useEffect(() => {
    const t = setTimeout(() => {
      if (title === note.title && body === note.bodyMd) return;
      void update('notes', (list) => list.map((n) => (n.id === note.id ? { ...n, title, bodyMd: body, updatedAt: Date.now() } : n)));
    }, 400);
    return () => clearTimeout(t);
  }, [title, body, note]);
  return (
    <div className="card stack" data-testid="note-editor">
      <input data-testid="note-title" placeholder="Title" value={title} onChange={(e) => setTitle(e.target.value)} autoFocus={!note.title} />
      <textarea data-testid="note-body" className="note-body" placeholder="Write in Markdown…" value={body} onChange={(e) => setBody(e.target.value)} />
      <div className="row">
        <span className="hint grow">{note.scope === 'chat' ? 'Saved with this chat.' : 'A general note.'} Saves as you type.</span>
        <button type="button" onClick={onClose}>
          Done
        </button>
        <button
          type="button"
          className="ghost danger"
          title="Delete note"
          onClick={() => {
            void update('notes', (list) => list.filter((n) => n.id !== note.id));
            onClose();
          }}
        >
          <Trash2 size={14} />
        </button>
      </div>
    </div>
  );
}

export function Notes({ selectId }: { selectId: string | null }) {
  const notes = useStore('notes');
  const custom = useStore('customProviders');
  const page = useCurrentPage();
  const [open, setOpen] = useState<string | null>(selectId);
  useEffect(() => setOpen(selectId), [selectId]);
  const key = page && isWebUrl(page.url) ? chatKey(page.url) : null;
  const forChat = key ? notes.filter((n) => n.chatKey === key && !n.archived) : [];
  const others = notes.filter((n) => n.chatKey !== key && !n.archived).sort((a, b) => b.updatedAt - a.updatedAt);

  const create = async () => {
    const now = Date.now();
    const ai = page?.url ? aiForUrl(page.url, allAis(custom)) : null;
    const note: Note = {
      id: ulid(),
      title: '',
      bodyMd: '',
      scope: key ? 'chat' : 'global',
      spaceId: null,
      providerId: ai?.id ?? null,
      chatKey: key,
      tags: [],
      archived: false,
      createdAt: now,
      updatedAt: now,
    };
    await update('notes', (list) => [note, ...list]);
    setOpen(note.id);
  };

  const row = (n: Note) =>
    open === n.id ? (
      <NoteEditor key={n.id} note={n} onClose={() => setOpen(null)} />
    ) : (
      <button key={n.id} type="button" className="list-item" onClick={() => setOpen(n.id)} data-testid="note-item">
        <span className="clamp-1">{n.title || n.bodyMd.split('\n')[0] || 'Untitled note'}</span>
        <small>{timeAgo(n.updatedAt)}</small>
      </button>
    );

  return (
    <section className="stack" data-testid="notes">
      <div className="row">
        <h3 className="grow">{key ? 'Notes for this chat' : 'Notes'}</h3>
        <button type="button" onClick={() => void create()} data-testid="note-new">
          <Plus size={14} /> New note
        </button>
      </div>
      {key ? (forChat.length ? forChat.map(row) : <Empty>No notes for this chat yet.</Empty>) : null}
      <h3>{key ? 'Other notes' : 'All notes'}</h3>
      {others.length ? others.map(row) : <Empty>Nothing here yet.</Empty>}
    </section>
  );
}

/* ── Clips ───────────────────────────────────────────────────────── */

function patchClip(id: string, patch: Partial<Clip>): Promise<unknown> {
  return update('clips', (list) => list.map((c) => (c.id === id ? { ...c, ...patch, updatedAt: Date.now() } : c)));
}

function ClipCard({ clip, focusNote, toComposer, toast }: { clip: Clip; focusNote: boolean; toComposer: (text: string) => void; toast: (m: string) => void }) {
  const custom = useStore('customProviders');
  const ais = useMemo(() => allAis(custom), [custom]);
  const ai = clip.sourceProviderId ? (ais.find((a) => a.id === clip.sourceProviderId) ?? null) : null;
  const [tags, setTags] = useState(clip.tags.join(', '));
  const [note, setNote] = useState(clip.note ?? '');
  const noteRef = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (focusNote) {
      noteRef.current?.scrollIntoView({ block: 'center' });
      noteRef.current?.focus();
    }
  }, [focusNote]);
  const text = clip.bodyMd ?? clip.bodyText;
  return (
    <article className="card stack clip" data-testid="clip-card" data-clip-id={clip.id}>
      <div className="row">
        <AiBadge ai={ai} size={18} />
        <button type="button" className="link grow clamp-1" title={clip.sourceUrl ?? ''} onClick={() => clip.sourceUrl && void openUrl(clip.sourceUrl)}>
          {clip.sourceTitle || clip.sourceUrl || 'Clip'}
        </button>
        <small className="muted">{timeAgo(clip.createdAt)}</small>
      </div>
      <div className="clip-body">
        <Md text={text} />
      </div>
      <input
        aria-label="Tags"
        data-testid="clip-tags"
        placeholder="Tags, separated by commas"
        value={tags}
        onChange={(e) => setTags(e.target.value)}
        onBlur={() => void patchClip(clip.id, { tags: normalizeTags(tags.split(',')) })}
        onKeyDown={(e) => {
          if (e.key === 'Enter') (e.target as HTMLInputElement).blur();
        }}
      />
      <textarea ref={noteRef} aria-label="Note" data-testid="clip-note" placeholder="Add a note…" value={note} onChange={(e) => setNote(e.target.value)} onBlur={() => void patchClip(clip.id, { note: note.trim() || null })} />
      <div className="row">
        <button type="button" className="ghost" title="Copy" onClick={() => void copyText(text).then(() => toast('Copied.'))}>
          <ClipboardCopy size={14} />
        </button>
        <button type="button" className="ghost" title="Send to the composer" onClick={() => toComposer(text)}>
          <MessageSquarePlus size={14} />
        </button>
        {clip.sourceUrl ? (
          <button type="button" className="ghost" title="Open the chat it came from" onClick={() => void openUrl(clip.sourceUrl!)}>
            <ExternalLink size={14} />
          </button>
        ) : null}
        <button type="button" className={clip.favorite ? 'ghost on' : 'ghost'} title="Star" onClick={() => void patchClip(clip.id, { favorite: !clip.favorite })}>
          <Star size={14} />
        </button>
        <span className="grow" />
        <button type="button" className="ghost danger" title="Delete clip" onClick={() => void update('clips', (list) => list.filter((c) => c.id !== clip.id))}>
          <Trash2 size={14} />
        </button>
      </div>
    </article>
  );
}

export function Clips({ focusClipId, toComposer, toast }: { focusClipId: string | null; toComposer: (text: string) => void; toast: (m: string) => void }) {
  const clips = useStore('clips');
  const [filter, setFilter] = useState('');
  const [starred, setStarred] = useState(false);
  const [tag, setTag] = useState<string | null>(null);
  const allTags = [...new Set(clips.flatMap((c) => c.tags))].sort();
  const words = filter.toLowerCase().split(/\s+/).filter(Boolean);
  const shown = clips.filter(
    (c) =>
      (!starred || c.favorite) &&
      (!tag || c.tags.includes(tag)) &&
      words.every((w) => `${c.bodyText}\n${c.note ?? ''}\n${c.sourceTitle ?? ''}\n${c.tags.join(' ')}`.toLowerCase().includes(w)),
  );
  return (
    <section className="stack" data-testid="clips">
      <div className="row">
        <input className="grow" placeholder="Filter clips…" value={filter} onChange={(e) => setFilter(e.target.value)} />
        <button type="button" className={starred ? 'ghost on' : 'ghost'} title="Starred only" onClick={() => setStarred((v) => !v)}>
          <Star size={14} />
        </button>
      </div>
      {allTags.length ? (
        <div className="chips">
          {allTags.map((t) => (
            <button key={t} type="button" className={tag === t ? 'chip on' : 'chip'} onClick={() => setTag(tag === t ? null : t)}>
              #{t}
            </button>
          ))}
        </div>
      ) : null}
      {shown.map((c) => (
        <ClipCard key={c.id} clip={c} focusNote={c.id === focusClipId} toComposer={toComposer} toast={toast} />
      ))}
      {!clips.length ? <Empty>Select text on any page, then right-click → Save selection to Clips (or press Ctrl+Shift+S).</Empty> : null}
    </section>
  );
}
