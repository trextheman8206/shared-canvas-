'use client';

import { Plus, Star, Trash2 } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { parseVariables } from '@acc/contracts';
import { setState, useApp } from '@/core/store';
import { deleteTemplate, saveTemplate } from '@/features/catalog';
import { applyTemplate } from '@/features/composer';
import { cn, timeAgo } from '@/shared/lib';
import { Button, Input, Textarea } from '@/shared/ui';
import { confirmAction } from '../dialogs/AppDialogs';

interface DraftTemplate {
  id: string | null;
  title: string;
  body: string;
  favorite: boolean;
}

const EMPTY: DraftTemplate = { id: null, title: '', body: '', favorite: false };

export function PromptsPage() {
  const templates = useApp((s) => s.templates);
  const selectedId = useApp((s) => s.selectedTemplateId);
  const selected = templates.find((t) => t.id === selectedId) ?? null;
  const [draft, setDraft] = useState<DraftTemplate>(EMPTY);
  const [filter, setFilter] = useState('');

  useEffect(() => {
    setDraft(selected ? { id: selected.id, title: selected.title, body: selected.body, favorite: selected.favorite } : EMPTY);
  }, [selected]);

  const vars = useMemo(() => parseVariables(draft.body), [draft.body]);
  const visible = templates.filter((t) => `${t.title} ${t.body}`.toLowerCase().includes(filter.toLowerCase()));
  const dirty = !selected || selected.title !== draft.title || selected.body !== draft.body || selected.favorite !== draft.favorite;

  const save = async () => {
    await saveTemplate({ ...(draft.id ? { id: draft.id } : {}), title: draft.title, body: draft.body, favorite: draft.favorite });
  };

  return (
    <div className="flex h-full">
      <div className="flex w-64 shrink-0 flex-col border-r border-border">
        <div className="flex gap-1.5 p-2">
          <Input value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="Filter…" />
          <Button
            size="sm"
            className="h-8"
            onClick={() => {
              setState({ selectedTemplateId: null });
              setDraft(EMPTY);
            }}
            title="New template"
          >
            <Plus className="h-4 w-4" />
          </Button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-1.5 pb-2">
          {visible.map((t) => (
            <button
              key={t.id}
              type="button"
              onClick={() => setState({ selectedTemplateId: t.id })}
              className={cn(
                'flex w-full flex-col rounded-md px-2 py-1.5 text-left',
                t.id === selectedId ? 'bg-panel-3 text-text' : 'text-muted hover:bg-panel-2 hover:text-text',
              )}
            >
              <span className="flex items-center gap-1 truncate">
                {t.favorite ? <Star className="h-3 w-3 fill-warn text-warn" /> : null}
                {t.title}
              </span>
              <span className="text-[10px] text-faint">
                {t.usageCount} uses{t.lastUsedAt ? ` · ${timeAgo(t.lastUsedAt)}` : ''}
              </span>
            </button>
          ))}
        </div>
      </div>

      <div className="flex min-w-0 flex-1 flex-col gap-3 overflow-y-auto p-6">
        <div className="flex items-center gap-2">
          <Input
            value={draft.title}
            onChange={(e) => setDraft({ ...draft, title: e.target.value })}
            placeholder="Template title"
            className="text-[15px] font-semibold"
            data-testid="template-title"
          />
          <label className="flex shrink-0 items-center gap-1.5 text-[12px] text-muted">
            <input type="checkbox" checked={draft.favorite} onChange={(e) => setDraft({ ...draft, favorite: e.target.checked })} />
            Favorite
          </label>
        </div>
        <Textarea
          value={draft.body}
          onChange={(e) => setDraft({ ...draft, body: e.target.value })}
          placeholder={'Prompt text. Use {{name}} or {{name|default}} for variables.'}
          className="min-h-[260px] flex-1 font-mono text-[12px]"
          data-testid="template-body"
        />
        <div className="flex flex-wrap items-center gap-1.5 text-[12px] text-muted">
          Variables:
          {vars.length ? (
            vars.map((v) => (
              <code key={v.name} className="rounded bg-panel-3 px-1.5 py-0.5 font-mono text-[11px] text-text">
                {v.name}
                {v.defaultValue ? `=${v.defaultValue}` : ''}
              </code>
            ))
          ) : (
            <span className="text-faint">none</span>
          )}
        </div>
        <div className="flex gap-2">
          <Button variant="primary" disabled={!draft.title.trim() || !dirty} onClick={() => void save()} data-testid="template-save">
            Save
          </Button>
          <Button
            disabled={!selected}
            onClick={() => {
              if (selected) applyTemplate(selected.id);
            }}
          >
            Use in composer
          </Button>
          <div className="flex-1" />
          {selected ? (
            <Button
              variant="danger"
              onClick={() =>
                confirmAction({
                  title: `Delete template "${selected.title}"?`,
                  body: 'Prompt history entries that used it are kept.',
                  confirmLabel: 'Delete',
                  danger: true,
                  onConfirm: () => deleteTemplate(selected.id),
                })
              }
            >
              <Trash2 className="h-4 w-4" />
              Delete
            </Button>
          ) : null}
        </div>
      </div>
    </div>
  );
}
