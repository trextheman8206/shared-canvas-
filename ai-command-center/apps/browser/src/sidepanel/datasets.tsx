import { Code2, Database, Download, FileDown, Trash2, Upload } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { ulid } from 'ulid';
import { update, type DatasetItem } from '../shared/db';
import { htmlToMarkdown } from '../shared/markdown';
import { readTurns, type ChatTurns } from '../shared/page';
import { isWebUrl } from '../shared/providers';
import { saveToCloud } from '../shared/cloud';
import { saveCodeProject } from '../shared/code';
import { exportDataset, itemWords, splitDataset, TARGETS, type ExportFormat, type ExportTarget } from '../shared/export';
import { codeFiles, importHistory } from '../shared/history-import';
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

/** Export one dataset as files sized for NotebookLM or Recall (PDF, TXT or Markdown). */
function ExportBox({ name, list, toast }: { name: string; list: DatasetItem[]; toast: (m: string) => void }) {
  const [targetId, setTargetId] = useState<ExportTarget['id']>('notebooklm');
  const target = TARGETS.find((x) => x.id === targetId)!;
  const [perFile, setPerFile] = useState(target.recommended);
  const [format, setFormat] = useState<ExportFormat>('pdf');
  const [dest, setDest] = useState<'downloads' | 'cloud'>('downloads');
  const [busy, setBusy] = useState<string | null>(null);
  useEffect(() => setPerFile(target.recommended), [targetId]);
  const words = useMemo(() => list.reduce((n, d) => n + itemWords(d), 0), [list]);
  const limit = target.max ? Math.min(perFile || target.max, target.max) : perFile;
  const parts = useMemo(() => splitDataset(list, target.id === 'one' ? 0 : limit), [list, limit, target.id]);
  const fmt = (n: number) => n.toLocaleString();
  const tooMany = target.id === 'notebooklm' && parts.length > 50;

  return (
    <div className="stack export-box" data-testid="export-box">
      <div className="row wrap">
        <select value={targetId} onChange={(e) => setTargetId(e.target.value as ExportTarget['id'])} aria-label="For" data-testid="export-target">
          {TARGETS.map((x) => (
            <option key={x.id} value={x.id}>
              For {x.name}
            </option>
          ))}
        </select>
        <select value={format} onChange={(e) => setFormat(e.target.value as ExportFormat)} aria-label="As" data-testid="export-format">
          <option value="pdf">PDF</option>
          <option value="txt">TXT</option>
          <option value="md">Markdown</option>
        </select>
        <select value={dest} onChange={(e) => setDest(e.target.value as 'downloads' | 'cloud')} aria-label="Save to" data-testid="export-dest">
          <option value="downloads">to Downloads</option>
          <option value="cloud">to my clouds</option>
        </select>
      </div>
      {target.id !== 'one' ? (
        <label className="row">
          <span className="muted">Words per file</span>
          <input type="number" min={1000} step={1000} max={target.max || undefined} value={perFile} onChange={(e) => setPerFile(Math.max(1000, Number(e.target.value) || 0))} style={{ width: 110 }} data-testid="export-words" />
          <small className="muted">recommended {fmt(target.recommended)}</small>
        </label>
      ) : null}
      <small className="muted" data-testid="export-plan">
        {fmt(words)} words in {list.length} chat{list.length === 1 ? '' : 's'} → {parts.length} file{parts.length === 1 ? '' : 's'}
        {parts.length > 1 ? ` of about ${fmt(Math.round(words / parts.length))} words` : ''}. {target.why}
      </small>
      {tooMany ? <small className="danger">That's more than the 50 sources a free NotebookLM notebook holds: raise the words per file.</small> : null}
      <button
        type="button"
        className="primary"
        disabled={!!busy || !list.length}
        onClick={() => {
          setBusy('Starting…');
          void exportDataset(name, list, target, limit, format, dest, setBusy).then((msg) => {
            setBusy(null);
            toast(msg);
          });
        }}
        data-testid="export-go"
      >
        <FileDown size={14} /> {busy ?? `Make ${parts.length} ${format.toUpperCase()} file${parts.length === 1 ? '' : 's'}`}
      </button>
    </div>
  );
}

/** Import a whole chat history: each AI's own data export, or a Claude Code session file. */
function ImportBox({ toast }: { toast: (m: string) => void }) {
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  return (
    <div className="card stack" data-testid="import-box">
      <strong>Import a whole chat history</strong>
      <p className="hint">
        Every chat at once, code included, from each AI's own export: ChatGPT (Settings → Data controls → Export data), Claude (Settings → Privacy → Export data), Gemini (Google Takeout → My Activity → Gemini Apps), or a Claude Code session file (in your
        user folder under .claude\projects). The export arrives by email as a .zip; pick that file here.
      </p>
      <div className="row wrap">
        <button type="button" className="ghost" onClick={() => void chrome.tabs.create({ url: 'https://chatgpt.com/#settings/DataControls' })}>
          ChatGPT export
        </button>
        <button type="button" className="ghost" onClick={() => void chrome.tabs.create({ url: 'https://claude.ai/settings/data-privacy-controls' })}>
          Claude export
        </button>
        <button type="button" className="ghost" onClick={() => void chrome.tabs.create({ url: 'https://takeout.google.com/' })}>
          Google Takeout
        </button>
      </div>
      <div className="row">
        <input className="grow" placeholder="Dataset name (optional)" value={name} onChange={(e) => setName(e.target.value)} data-testid="import-name" />
        <label className={`button${busy ? ' disabled' : ''}`}>
          <Upload size={14} /> {busy ? 'Reading…' : 'Pick file'}
          <input
            type="file"
            accept=".zip,.json,.jsonl"
            hidden
            disabled={busy}
            onChange={(e) => {
              const file = e.target.files?.[0];
              e.target.value = '';
              if (!file) return;
              setBusy(true);
              void (async () => {
                try {
                  const placeholder = '__import__';
                  const r = await importHistory(file, placeholder);
                  const dataset = (name.trim() || `${r.source} history`).replace(/[^\p{L}\p{N}._ -]+/gu, '-').slice(0, 60);
                  for (const it of r.items) it.dataset = dataset;
                  await update('datasets', (all) => {
                    const keep = all.filter((d) => !(d.dataset === dataset && d.url && r.items.some((x) => x.url === d.url)));
                    return [...keep, ...r.items];
                  });
                  toast(`Imported ${r.items.length} ${r.source} chats into "${dataset}".`);
                } catch (err) {
                  toast(err instanceof Error ? err.message : String(err));
                } finally {
                  setBusy(false);
                }
              })();
            }}
            data-testid="import-file"
          />
        </label>
      </div>
    </div>
  );
}

/** The Datasets tab: import histories, and for each dataset: export for NotebookLM/Recall, JSONL, clouds, Code Hub. */
export function DatasetsTab({ toast }: { toast: (m: string) => void }) {
  const items = useStore('datasets');
  const [open, setOpen] = useState<string | null>(null);
  const [exporting, setExporting] = useState<string | null>(null);
  const groups = useMemo(() => {
    const map = new Map<string, DatasetItem[]>();
    for (const d of items) map.set(d.dataset, [...(map.get(d.dataset) ?? []), d]);
    return [...map.entries()];
  }, [items]);

  return (
    <section className="stack" data-testid="datasets">
      <ImportBox toast={toast} />
      <p className="hint">
        Or open one chat and press <b>Add to dataset</b> on the AIs tab.
      </p>
      {!groups.length ? <Empty>No datasets yet.</Empty> : null}
      {groups.map(([name, list]) => (
        <div key={name} className="card stack" data-testid="dataset-row">
          <div className="row">
            <Database size={15} className="accent" />
            <strong className="grow clamp-1">{name}</strong>
            <small className="muted">
              {list.length} chats · {list.reduce((n, d) => n + itemWords(d), 0).toLocaleString()} words
            </small>
          </div>
          <div className="row wrap">
            <button type="button" className={exporting === name ? 'primary' : ''} onClick={() => setExporting(exporting === name ? null : name)} data-testid="dataset-export">
              <FileDown size={14} /> PDF / TXT for NotebookLM, Recall…
            </button>
            <button type="button" onClick={() => download(`${name}.jsonl`, toJsonl(list))} data-testid="dataset-download">
              <Download size={14} /> JSONL (training)
            </button>
            <button type="button" onClick={() => void saveToCloud(`Datasets/${name}.jsonl`, toJsonl(list)).then(toast)} data-testid="dataset-cloud">
              JSONL to my clouds
            </button>
            <button
              type="button"
              onClick={() => {
                const files = codeFiles(list);
                if (!files.length) return toast('No code blocks in this dataset.');
                toast(`Saving ${files.length} code files to the Code Hub…`);
                void saveCodeProject(`chats - ${name}`, files).then(toast);
              }}
              data-testid="dataset-code"
            >
              <Code2 size={14} /> Code to Code Hub
            </button>
            <button type="button" className="ghost" onClick={() => setOpen(open === name ? null : name)}>
              {open === name ? 'Hide chats' : 'Show chats'}
            </button>
          </div>
          {exporting === name ? <ExportBox name={name} list={list} toast={toast} /> : null}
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