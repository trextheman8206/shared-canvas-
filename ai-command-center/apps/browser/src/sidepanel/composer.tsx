import { ClipboardCopy, Plus, Save, Send, Trash2 } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { ulid } from 'ulid';
import { parseVariables, renderTemplate, type PromptTemplate } from '@acc/contracts';
import { copyText, pastePrompt, remember } from '../shared/actions';
import { update, type Settings } from '../shared/db';
import { Empty, timeAgo } from '../ui/common';
import { useCurrentPage, useStore } from '../ui/hooks';

type Draft = Settings['draft'];

async function saveDraft(draft: Draft): Promise<void> {
  await update('settings', (s) => ({ ...s, draft }));
}

export function Composer({ toast, seed }: { toast: (m: string) => void; seed: Draft | null }) {
  const settings = useStore('settings');
  const templates = useStore('templates');
  const history = useStore('history');
  const page = useCurrentPage();
  const [draft, setDraft] = useState<Draft>(settings.draft);
  const loaded = useRef(false);

  // Take the stored draft once it has loaded, and whatever another tab sends here ("Use" a prompt).
  useEffect(() => {
    if (!loaded.current && (settings.draft.body || settings.draft.templateId)) {
      loaded.current = true;
      setDraft(settings.draft);
    }
  }, [settings.draft]);
  useEffect(() => {
    if (seed) {
      loaded.current = true;
      setDraft(seed);
    }
  }, [seed]);
  useEffect(() => {
    const t = setTimeout(() => void saveDraft(draft), 400);
    return () => clearTimeout(t);
  }, [draft]);

  const vars = useMemo(() => parseVariables(draft.body), [draft.body]);
  const rendered = renderTemplate(draft.body, draft.vars);

  const ready = (): string | null => {
    if (!rendered.text.trim()) {
      toast('Write a prompt first.');
      return null;
    }
    if (rendered.missing.length) {
      toast(`Fill in: ${rendered.missing.join(', ')}`);
      return null;
    }
    return rendered.text;
  };

  const paste = async () => {
    const text = ready();
    if (!text) return;
    const res = await pastePrompt(text);
    if (res.ok) {
      await remember(text, 'dispatched', draft.templateId, Object.keys(draft.vars).length ? draft.vars : null, page?.url ?? null);
      toast('Pasted. Review it on the page, then press Enter.');
    } else if (res.how === 'no-page') toast('Open an AI chat in a tab first.');
    else if (res.how === 'no-access') toast('Allow access to this site to paste into it.');
    else if (res.how === 'no-field') toast("Couldn't find the message box. Click into it and try again.");
    else toast(`Couldn't paste here. Use Copy instead.`);
  };

  const copy = async () => {
    const text = ready();
    if (!text) return;
    await copyText(text);
    await remember(text, 'copied', draft.templateId, null, null);
    toast('Copied.');
  };

  const saveAsPrompt = async () => {
    if (!draft.body.trim()) return toast('Write a prompt first.');
    const title = draft.body.trim().split('\n')[0]!.slice(0, 60);
    const now = Date.now();
    const tpl: PromptTemplate = { id: ulid(), title, body: draft.body, variables: parseVariables(draft.body), tags: [], favorite: false, usageCount: 0, lastUsedAt: null, createdAt: now, updatedAt: now };
    await update('templates', (list) => [tpl, ...list]);
    setDraft((d) => ({ ...d, templateId: tpl.id }));
    toast(`Saved to your prompts as "${title}".`);
  };

  return (
    <section className="stack" data-testid="composer">
      <div className="row">
        <select
          aria-label="Start from a saved prompt"
          value={draft.templateId ?? ''}
          onChange={(e) => {
            const tpl = templates.find((t) => t.id === e.target.value);
            setDraft(tpl ? { body: tpl.body, templateId: tpl.id, vars: {} } : { ...draft, templateId: null });
          }}
        >
          <option value="">Blank prompt</option>
          {templates.map((t) => (
            <option key={t.id} value={t.id}>
              {t.title}
            </option>
          ))}
        </select>
        <button type="button" className="ghost" title="Clear" onClick={() => setDraft({ body: '', templateId: null, vars: {} })}>
          <Trash2 size={14} />
        </button>
      </div>
      <textarea
        data-testid="composer-body"
        className="composer-body"
        placeholder="Write a prompt. {{name}} or {{name|default}} makes a fill-in field."
        value={draft.body}
        onChange={(e) => setDraft({ ...draft, body: e.target.value })}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) void paste();
        }}
      />
      {vars.map((v) => (
        <label key={v.name} className="field">
          <span>{v.label ?? v.name}</span>
          {v.multiline ? (
            <textarea value={draft.vars[v.name] ?? ''} placeholder={v.defaultValue} onChange={(e) => setDraft({ ...draft, vars: { ...draft.vars, [v.name]: e.target.value } })} />
          ) : (
            <input value={draft.vars[v.name] ?? ''} placeholder={v.defaultValue} onChange={(e) => setDraft({ ...draft, vars: { ...draft.vars, [v.name]: e.target.value } })} />
          )}
        </label>
      ))}
      <div className="row">
        <button type="button" className="primary" onClick={() => void paste()} data-testid="composer-paste" title="Ctrl+Enter">
          <Send size={14} /> Paste into page
        </button>
        <button type="button" onClick={() => void copy()} data-testid="composer-copy">
          <ClipboardCopy size={14} /> Copy
        </button>
        <button type="button" className="ghost" onClick={() => void saveAsPrompt()} title="Save as a prompt">
          <Save size={14} />
        </button>
      </div>
      <p className="hint">{page ? `Pastes into: ${page.title || page.url}` : 'Open an AI chat in a tab to paste into it.'} It never presses Enter for you.</p>
      <h3>Recent prompts</h3>
      {history.slice(0, 8).map((h) => (
        <button key={h.id} type="button" className="list-item" onClick={() => setDraft({ body: h.body, templateId: h.templateId, vars: {} })}>
          <span className="clamp-1">{h.body}</span>
          <small>{timeAgo(h.createdAt)}</small>
        </button>
      ))}
      {!history.length ? <Empty>Prompts you paste or copy show up here.</Empty> : null}
    </section>
  );
}

export function Prompts({ toast, use }: { toast: (m: string) => void; use: (tpl: PromptTemplate) => void }) {
  const templates = useStore('templates');
  const [editing, setEditing] = useState<PromptTemplate | null>(null);
  const [filter, setFilter] = useState('');
  const shown = templates.filter((t) => `${t.title}\n${t.body}`.toLowerCase().includes(filter.toLowerCase()));

  const saveEdit = async () => {
    if (!editing) return;
    if (!editing.title.trim() || !editing.body.trim()) return toast('Give it a title and some text.');
    const next = { ...editing, variables: parseVariables(editing.body), updatedAt: Date.now() };
    await update('templates', (list) => (list.some((t) => t.id === next.id) ? list.map((t) => (t.id === next.id ? next : t)) : [next, ...list]));
    setEditing(null);
    toast('Prompt saved.');
  };

  if (editing) {
    return (
      <section className="stack" data-testid="prompt-editor">
        <input aria-label="Title" value={editing.title} placeholder="Title" onChange={(e) => setEditing({ ...editing, title: e.target.value })} />
        <textarea className="composer-body" aria-label="Prompt" value={editing.body} onChange={(e) => setEditing({ ...editing, body: e.target.value })} />
        <p className="hint">{'{{name}}'} or {'{{name|default}}'} makes a fill-in field.</p>
        <div className="row">
          <button type="button" className="primary" onClick={() => void saveEdit()}>
            Save
          </button>
          <button type="button" onClick={() => setEditing(null)}>
            Cancel
          </button>
          <span className="grow" />
          <button
            type="button"
            className="ghost danger"
            onClick={() => {
              void update('templates', (list) => list.filter((t) => t.id !== editing.id));
              setEditing(null);
            }}
          >
            <Trash2 size={14} /> Delete
          </button>
        </div>
      </section>
    );
  }

  return (
    <section className="stack" data-testid="prompts">
      <div className="row">
        <input className="grow" placeholder="Filter prompts…" value={filter} onChange={(e) => setFilter(e.target.value)} />
        <button
          type="button"
          onClick={() => {
            const now = Date.now();
            setEditing({ id: ulid(), title: '', body: '', variables: [], tags: [], favorite: false, usageCount: 0, lastUsedAt: null, createdAt: now, updatedAt: now });
          }}
        >
          <Plus size={14} /> New
        </button>
      </div>
      {shown.map((t) => (
        <div key={t.id} className="card">
          <div className="row">
            <strong className="grow clamp-1">{t.title}</strong>
            <button type="button" className="ghost" onClick={() => setEditing(t)}>
              Edit
            </button>
            <button type="button" className="primary" onClick={() => use(t)}>
              Use
            </button>
          </div>
          <p className="muted clamp-2">{t.body}</p>
        </div>
      ))}
      {!shown.length ? <Empty>No prompts yet.</Empty> : null}
    </section>
  );
}
