'use client';

import { ClipboardPaste, Copy, Save, Star } from 'lucide-react';
import { useMemo, useState } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { formatShortcut, matchShortcut, parseVariables, renderTemplate } from '@acc/contracts';
import { useApp } from '@/core/store';
import {
  applyTemplate,
  copyPrompt,
  dispatchPrompt,
  dispatchTargets,
  saveComposerAsTemplate,
  setComposer,
  stagePrompt,
} from '@/features/composer';
import { cn, firstLine, timeAgo } from '@/shared/lib';
import { Button, Input, Select, Textarea } from '@/shared/ui';

export function PromptComposer() {
  const platform = useApp((s) => s.platform);
  const overrides = useApp((s) => s.settings.shortcuts.overrides);
  const composer = useApp((s) => s.composer);
  const templates = useApp((s) => s.templates);
  const history = useApp((s) => s.history);
  const split = useApp((s) => s.split.enabled);
  const targetNames = useApp(useShallow((s) => dispatchTargets(s).map((t) => t.title || t.url)));
  const [naming, setNaming] = useState<string | null>(null);

  const variables = useMemo(() => parseVariables(composer.body), [composer.body]);
  const rendered = useMemo(() => renderTemplate(composer.body, composer.vars), [composer.body, composer.vars]);

  const onKeyDown = (e: React.KeyboardEvent) => {
    const id = matchShortcut({ code: e.code, ctrl: e.ctrlKey, shift: e.shiftKey, alt: e.altKey, meta: e.metaKey }, platform, 'composer', overrides);
    if (!id) return;
    e.preventDefault();
    if (id === 'composer.dispatch') void dispatchPrompt();
    else if (id === 'composer.copy') void copyPrompt();
    else if (id === 'composer.stage') void stagePrompt();
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto p-3" onKeyDown={onKeyDown}>
      <div className="flex items-center gap-1.5">
        <Select
          className="min-w-0 flex-1"
          value={composer.templateId ?? ''}
          onChange={(e) => applyTemplate(e.target.value || null)}
          aria-label="Template"
          data-testid="template-select"
        >
          <option value="">No template</option>
          {templates.map((t) => (
            <option key={t.id} value={t.id}>
              {t.favorite ? '★ ' : ''}
              {t.title}
            </option>
          ))}
        </Select>
        <Button size="sm" variant="ghost" onClick={() => setNaming('')} title="Save as template">
          <Star className="h-3.5 w-3.5" />
        </Button>
      </div>
      {naming !== null ? (
        <form
          className="flex gap-1.5"
          onSubmit={(e) => {
            e.preventDefault();
            if (naming.trim()) void saveComposerAsTemplate(naming.trim());
            setNaming(null);
          }}
        >
          <Input autoFocus value={naming} onChange={(e) => setNaming(e.target.value)} placeholder="Template name" />
          <Button size="sm" type="submit" variant="primary">
            Save
          </Button>
        </form>
      ) : null}

      <Textarea
        value={composer.body}
        onChange={(e) => setComposer({ body: e.target.value })}
        placeholder={'Draft a prompt. Use {{variables}} for parts you fill in each time.'}
        className="min-h-[180px] flex-1 font-mono text-[12px]"
        data-testid="composer-body"
        spellCheck
      />

      {variables.length ? (
        <div className="flex flex-col gap-1.5 rounded-md border border-border p-2">
          {variables.map((v) => (
            <label key={v.name} className="flex flex-col gap-0.5">
              <span className="text-[11px] text-muted">
                {v.name}
                {v.defaultValue ? <span className="text-faint"> (default: {v.defaultValue})</span> : null}
              </span>
              {v.multiline ? (
                <Textarea
                  rows={3}
                  value={composer.vars[v.name] ?? ''}
                  onChange={(e) => setComposer({ vars: { ...composer.vars, [v.name]: e.target.value } })}
                  className="font-mono text-[12px]"
                  data-testid={`var-${v.name}`}
                />
              ) : (
                <Input
                  value={composer.vars[v.name] ?? ''}
                  onChange={(e) => setComposer({ vars: { ...composer.vars, [v.name]: e.target.value } })}
                  placeholder={v.defaultValue}
                  data-testid={`var-${v.name}`}
                />
              )}
            </label>
          ))}
          <details className="text-[12px]">
            <summary className="cursor-default text-muted">Preview</summary>
            <pre className="selectable mt-1 max-h-40 overflow-auto whitespace-pre-wrap rounded bg-panel-2 p-2 font-mono text-[11px]">{rendered.text}</pre>
          </details>
          {rendered.missing.length ? <p className="text-[11px] text-warn">Still empty: {rendered.missing.join(', ')}</p> : null}
        </div>
      ) : null}

      <fieldset className="flex items-center gap-3 text-[12px] text-muted">
        <legend className="sr-only">Paste target</legend>
        <label className="flex items-center gap-1.5">
          <input type="radio" checked={composer.target === 'focused'} onChange={() => setComposer({ target: 'focused' })} />
          Focused pane
        </label>
        <label className={cn('flex items-center gap-1.5', !split && 'opacity-40')}>
          <input type="radio" disabled={!split} checked={composer.target === 'both'} onChange={() => setComposer({ target: 'both' })} />
          Both panes
        </label>
      </fieldset>

      <div className="flex gap-1.5">
        <Button
          variant="primary"
          className="flex-1"
          onClick={() => void dispatchPrompt()}
          disabled={!targetNames.length}
          title={`Paste (${formatShortcut('composer.dispatch', platform, overrides)})`}
          data-testid="composer-dispatch"
        >
          <ClipboardPaste className="h-4 w-4" />
          Paste into {targetNames.length > 1 ? `${targetNames.length} panes` : 'pane'}
        </Button>
        <Button onClick={() => void copyPrompt()} title={`Copy (${formatShortcut('composer.copy', platform, overrides)})`}>
          <Copy className="h-4 w-4" />
        </Button>
        <Button onClick={() => void stagePrompt()} title={`Save to history (${formatShortcut('composer.stage', platform, overrides)})`} data-testid="composer-stage">
          <Save className="h-4 w-4" />
        </Button>
      </div>
      <p className="text-[11px] leading-snug text-faint">
        Pastes into the focused text field of the target pane. Nothing is sent until you press Enter there.
      </p>

      <div className="mt-1 border-t border-border pt-2">
        <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-faint">History</div>
        {history.length === 0 ? <p className="text-[12px] text-faint">Prompts you stage, copy or paste show up here.</p> : null}
        <ul className="flex flex-col gap-0.5" data-testid="history-list">
          {history.slice(0, 20).map((h) => (
            <li key={h.id}>
              <button
                type="button"
                onClick={() => setComposer({ body: h.body, templateId: null, vars: {} })}
                className="flex w-full items-center gap-2 rounded px-1.5 py-1 text-left text-muted hover:bg-panel-2 hover:text-text"
                title={h.body}
              >
                <span className="w-16 shrink-0 text-[10px] uppercase text-faint">{h.action}</span>
                <span className="min-w-0 flex-1 truncate">{firstLine(h.body)}</span>
                <span className="shrink-0 text-[10px] text-faint">{timeAgo(h.createdAt)}</span>
              </button>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
