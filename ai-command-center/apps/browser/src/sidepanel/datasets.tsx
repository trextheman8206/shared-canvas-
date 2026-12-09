import { Database, Download, Trash2 } from 'lucide-react';
import { useMemo, useState } from 'react';
import { ulid } from 'ulid';
import { update, type DatasetItem } from '../shared/db';
import { htmlToMarkdown } from '../shared/markdown';
import { readTurns, type ChatTurns } from '../shared/page';
import { isWebUrl } from '../shared/providers';
import { saveToCloud } from '../shared/cloud';
import { Empty } from '../ui/common';
import { useStore } from '../ui/hooks';

// Datasets: chats turned into training data. Each chat becomes one line of JSONL in the common chat
// format ({"messages":[{"role":"user",…},{"role":"assistant",…}]}), which fine-tuning tools read.

export const DEFAULT_DATASET = 'my-chats';

async function readChatTurns(tab: chrome.tabs.Tab): Promise<ChatTurns | null> {
  if (tab.id === undefined || !isWebUrl(tab.url)) return null;
  const origin = `${new URL(tab.url).origin}/*`;
  if (!(await chrome.permissions.contains({ origins: [origin] })) && !(await chrome.permissions.request({ origins: [origin] }))) return null;
  const [res] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: readTurns }).catch(() => [] as chrome.scripting.InjectionResult<ChatTurns>[]);
  return (res?.result as ChatTurns | undefined) ?? null;
}

function turnMarkdown(html: string, text: string): string {
  let md = '';
  try {
    md = htmlToMarkdown(html).trim();
  } catch {
    md = '';
  }
  return md.length >= text.length / 4 ? md : text;
}

/** Adds the chat on this page to a dataset (the same chat again replaces its older copy). */
export async function addChatToDataset(tab: chrome.tabs.Tab, source: string, dataset: string): Promise<string> {
  const chat = await readChatTurns(tab);
  if (!chat) return "Couldn't read this page.";
  if (!chat.turns.length) return "Couldn't tell who said what on this page, so nothing was added. (Datasets work on ChatGPT, Gemini, Claude, Copilot, HuggingChat and Perplexity chats.)";
  const name = dataset.trim().replace(/[^\p{L}\p{N}._-]+/gu, '-').slice(0, 60) || DEFAULT_DATASET;
  const item: DatasetItem = {
    id: ulid(),
    dataset: name,
    source,
    url: chat.url,
    title: chat.title,
    messages: chat.turns.map((t) => ({ role: t.role, content: turnMarkdown(t.html, t.text) })),
    addedAt: Date.now(),
  };
  let replaced = false;
  await update('datasets', (list) => {
    replaced = list.some((d) => d.dataset === name && d.url === item.url);
    return [...list.filter((d) => !(d.dataset === name && d.url === item.url)), item];
  });
  return `${replaced ? 'Updated' : 'Added'} this chat (${item.messages.length} messages) in the dataset "${name}".`;
}

export function toJsonl(items: DatasetItem[]): string {
  return items.map((d) => JSON.stringify({ messages: d.messages })).join('\n') + '\n';
}

function download(name: string, text: string): void {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([text], { type: 'application/jsonl' }));
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}

/** The "Add to dataset" row under a chat page. */
export function DatasetPicker({ page, source, toast }: { page: chrome.tabs.Tab; source: string; toast: (m: string) => void }) {
  const items = useStore('datasets');
  const names = useMemo(() => [...new Set(items.map((d) => d.dataset))], [items]);
  const [name, setName] = useState(names[0] ?? DEFAULT_DATASET);
  return (
    <div className="row">
      <input className="grow" list="dataset-names" value={name} onChange={(e) => setName(e.target.value)} placeholder="Dataset name" aria-label="Dataset" data-testid="dataset-name" />
      <datalist id="dataset-names">
        {names.map((n) => (
          <option key={n} value={n} />
        ))}
      </datalist>
      <button type="button" onClick={() => void addChatToDataset(page, source, name).then(toast)} data-testid="chat-dataset">
        <Database size={14} /> Add to dataset
      </button>
    </div>
  );
}

/** The Datasets tab: your datasets, download as JSONL or save to your cloud pool. */
export function DatasetsTab({ toast }: { toast: (m: string) => void }) {
  const items = useStore('datasets');
  const [open, setOpen] = useState<string | null>(null);
  const groups = useMemo(() => {
    const map = new Map<string, DatasetItem[]>();
    for (const d of items) map.set(d.dataset, [...(map.get(d.dataset) ?? []), d]);
    return [...map.entries()];
  }, [items]);

  return (
    <section className="stack" data-testid="datasets">
      <p className="hint">Open a chat, then press <b>Add to dataset</b> on the AIs tab. Each chat becomes one training example (JSONL, the usual chat format for fine-tuning).</p>
      {!groups.length ? <Empty>No datasets yet.</Empty> : null}
      {groups.map(([name, list]) => (
        <div key={name} className="card stack" data-testid="dataset-row">
          <div className="row">
            <Database size={15} className="accent" />
            <strong className="grow clamp-1">{name}</strong>
            <small className="muted">
              {list.length} chats · {list.reduce((n, d) => n + d.messages.length, 0)} messages
            </small>
          </div>
          <div className="row">
            <button type="button" onClick={() => download(`${name}.jsonl`, toJsonl(list))} data-testid="dataset-download">
              <Download size={14} /> Download JSONL
            </button>
            <button type="button" onClick={() => void saveToCloud(`Datasets/${name}.jsonl`, toJsonl(list)).then(toast)} data-testid="dataset-cloud">
              Save to my cloud pool
            </button>
            <button type="button" className="ghost" onClick={() => setOpen(open === name ? null : name)}>
              {open === name ? 'Hide chats' : 'Show chats'}
            </button>
          </div>
          {open === name
            ? list.map((d) => (
                <div key={d.id} className="row list-row">
                  <span className="grow clamp-1" title={d.url}>
                    {d.title || d.url} <small className="muted">· {d.source} · {d.messages.length}</small>
                  </span>
                  <button type="button" className="ghost danger" title="Remove from this dataset" onClick={() => void update('datasets', (all) => all.filter((x) => x.id !== d.id))}>
                    <Trash2 size={13} />
                  </button>
                </div>
              ))
            : null}
        </div>
      ))}
    </section>
  );
}
