'use client';

import { Copy, ExternalLink, MessageSquarePlus, Scissors, Star, Trash2, X } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import type { Clip } from '@acc/contracts';
import { setState, useApp } from '@/core/store';
import { clipTags, clipToComposer, copyClip, deleteClip, openClipSource, updateClip } from '@/features/clips';
import { useShortcutLabel } from '@/features/shortcuts';
import { ProviderIcon } from '@/entities/ProviderIcon';
import { cn, timeAgo } from '@/shared/lib';
import { IconButton, Input, Textarea } from '@/shared/ui';
import { confirmAction } from '../dialogs/AppDialogs';

function matches(c: Clip, q: string): boolean {
  if (!q) return true;
  return `${c.bodyText} ${c.sourceTitle ?? ''} ${c.note ?? ''} ${c.tags.join(' ')}`.toLowerCase().includes(q);
}

function TagEditor({ clip }: { clip: Clip }) {
  const [text, setText] = useState(clip.tags.join(', '));
  useEffect(() => setText(clip.tags.join(', ')), [clip.tags]);
  const commit = () => {
    const tags = text.split(/[,\n]/).map((t) => t.trim()).filter(Boolean);
    if (tags.join(',') !== clip.tags.join(',')) void updateClip(clip.id, { tags });
  };
  return (
    <Input
      value={text}
      onChange={(e) => setText(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          commit();
        }
      }}
      placeholder="Tags, comma separated"
      className="h-7 text-[12px]"
      data-testid="clip-tags-input"
    />
  );
}

function NoteEditor({ clip, autoFocus }: { clip: Clip; autoFocus: boolean }) {
  const [text, setText] = useState(clip.note ?? '');
  const ref = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (!autoFocus) return;
    ref.current?.focus();
    setState({ clipNoteFocusId: null });
  }, [autoFocus]);
  const commit = () => {
    if (text !== (clip.note ?? '')) void updateClip(clip.id, { note: text });
  };
  return (
    <Textarea
      ref={ref}
      value={text}
      onChange={(e) => setText(e.target.value)}
      onBlur={commit}
      placeholder="Your note about this clip…"
      className="min-h-[64px] text-[12px]"
      data-testid="clip-note"
    />
  );
}

function ClipCard({ clip, selected }: { clip: Clip; selected: boolean }) {
  const provider = useApp((s) => s.providers.find((p) => p.id === clip.sourceProviderId));
  const focusNote = useApp((s) => s.clipNoteFocusId === clip.id);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (selected) ref.current?.scrollIntoView({ block: 'nearest' });
  }, [selected]);

  return (
    <div
      ref={ref}
      data-testid="clip-card"
      data-clip-id={clip.id}
      className={cn('rounded-md border bg-panel-2 p-2', selected ? 'border-accent/60' : 'border-border')}
      onClick={() => !selected && setState({ selectedClipId: clip.id })}
    >
      <div className="mb-1 flex items-center gap-1.5 text-[11px] text-faint">
        <ProviderIcon provider={provider} size={12} />
        {clip.sourceUrl ? (
          <button
            type="button"
            className="min-w-0 flex-1 truncate text-left hover:text-text hover:underline"
            title={`Open the chat: ${clip.sourceUrl}`}
            onClick={(e) => {
              e.stopPropagation();
              void openClipSource(clip);
            }}
          >
            {clip.sourceTitle || clip.sourceUrl}
          </button>
        ) : (
          <span className="min-w-0 flex-1 truncate">{clip.sourceTitle || 'Saved text'}</span>
        )}
        <span className="shrink-0">{timeAgo(clip.createdAt)}</span>
      </div>
      <div className={cn('markdown selectable overflow-hidden text-[12.5px] leading-relaxed', !selected && 'max-h-[7.5em]')}>
        {clip.bodyMd ? <ReactMarkdown remarkPlugins={[remarkGfm]}>{clip.bodyMd}</ReactMarkdown> : <p className="whitespace-pre-wrap">{clip.bodyText}</p>}
      </div>
      {!selected && clip.note ? <p className="mt-1 truncate text-[11px] italic text-muted">“{clip.note}”</p> : null}
      {clip.tags.length && !selected ? (
        <div className="mt-1 flex flex-wrap gap-1">
          {clip.tags.map((t) => (
            <span key={t} className="rounded bg-panel-3 px-1.5 text-[10px] text-muted">
              #{t}
            </span>
          ))}
        </div>
      ) : null}
      {selected ? (
        <div className="mt-2 flex flex-col gap-1.5" onClick={(e) => e.stopPropagation()}>
          <TagEditor clip={clip} />
          <NoteEditor clip={clip} autoFocus={focusNote} />
        </div>
      ) : null}
      <div className="mt-1 flex items-center gap-0.5" onClick={(e) => e.stopPropagation()}>
        <IconButton label="Copy" className="h-6 w-6" onClick={() => void copyClip(clip)}>
          <Copy className="h-3.5 w-3.5" />
        </IconButton>
        <IconButton label="Add to the prompt composer" className="h-6 w-6" onClick={() => clipToComposer(clip)}>
          <MessageSquarePlus className="h-3.5 w-3.5" />
        </IconButton>
        {clip.sourceUrl ? (
          <IconButton label="Open the chat it came from" className="h-6 w-6" onClick={() => void openClipSource(clip)}>
            <ExternalLink className="h-3.5 w-3.5" />
          </IconButton>
        ) : null}
        <IconButton
          label={clip.favorite ? 'Unstar' : 'Star'}
          active={clip.favorite}
          className="h-6 w-6"
          onClick={() => void updateClip(clip.id, { favorite: !clip.favorite })}
        >
          <Star className={cn('h-3.5 w-3.5', clip.favorite && 'fill-current text-warn')} />
        </IconButton>
        <div className="flex-1" />
        {selected ? (
          <IconButton label="Collapse" className="h-6 w-6" onClick={() => setState({ selectedClipId: null })}>
            <X className="h-3.5 w-3.5" />
          </IconButton>
        ) : null}
        <IconButton
          label="Delete clip"
          className="h-6 w-6"
          onClick={() =>
            confirmAction({
              title: 'Delete this clip?',
              body: 'It is removed from this computer.',
              confirmLabel: 'Delete',
              danger: true,
              onConfirm: () => deleteClip(clip.id),
            })
          }
        >
          <Trash2 className="h-3.5 w-3.5" />
        </IconButton>
      </div>
    </div>
  );
}

export function ClipsPanel() {
  const clips = useApp((s) => s.clips);
  const selectedId = useApp((s) => s.selectedClipId);
  const clipKey = useShortcutLabel('clip.selection');
  const [query, setQuery] = useState('');
  const [tag, setTag] = useState<string | null>(null);
  const [starred, setStarred] = useState(false);
  const tags = useMemo(() => clipTags(clips).slice(0, 12), [clips]);
  const q = query.trim().toLowerCase();
  const visible = clips.filter((c) => matches(c, q) && (!tag || c.tags.includes(tag)) && (!starred || c.favorite));

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2 p-3" data-testid="clips-panel">
      <div className="flex gap-1.5">
        <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Filter clips…" className="h-7 text-[12px]" data-testid="clip-search" />
        <IconButton label={starred ? 'Show all clips' : 'Show starred clips'} active={starred} onClick={() => setStarred((v) => !v)}>
          <Star className={cn('h-3.5 w-3.5', starred && 'fill-current text-warn')} />
        </IconButton>
      </div>
      {tags.length ? (
        <div className="flex flex-wrap gap-1">
          {tags.map((t) => (
            <button
              key={t}
              type="button"
              onClick={() => setTag((cur) => (cur === t ? null : t))}
              aria-pressed={tag === t}
              className={cn('rounded px-1.5 py-px text-[11px]', tag === t ? 'bg-accent/20 text-accent' : 'bg-panel-2 text-muted hover:text-text')}
            >
              #{t}
            </button>
          ))}
        </div>
      ) : null}
      <div className="flex min-h-0 flex-1 flex-col gap-1.5 overflow-y-auto">
        {visible.map((c) => (
          <ClipCard key={c.id} clip={c} selected={c.id === selectedId} />
        ))}
        {clips.length === 0 ? (
          <div className="flex flex-col items-center gap-2 px-4 py-10 text-center text-[12px] text-faint">
            <Scissors className="h-5 w-5" />
            <p>
              Select text on an AI page, then right-click → <span className="text-muted">Save selection to Clips</span>, or press{' '}
              <span className="text-muted">{clipKey}</span>.
            </p>
          </div>
        ) : visible.length === 0 ? (
          <p className="py-6 text-center text-[12px] text-faint">No clips match.</p>
        ) : null}
      </div>
    </div>
  );
}
