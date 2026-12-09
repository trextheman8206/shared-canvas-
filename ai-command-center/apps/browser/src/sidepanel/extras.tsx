import { ArrowRightLeft, Download, Pencil, Plus, UserRound } from 'lucide-react';
import { useEffect, useState } from 'react';
import { addAccount, listAccounts, myAccountDir, openInAccount, renameAccount, type Account } from '../shared/accounts';
import { ensureSiteAccess, openAi, pasteIntoTab } from '../shared/actions';
import { htmlToMarkdown } from '../shared/markdown';
import { readConversation, type Conversation } from '../shared/page';
import { isWebUrl, type Ai } from '../shared/providers';
import { DatasetPicker } from './datasets';

/* ── Save a whole chat, or carry it over to another AI ──────────── */

const CARRY_LIMIT = 60_000;

async function readChat(tab: chrome.tabs.Tab): Promise<Conversation | null> {
  if (tab.id === undefined || !isWebUrl(tab.url)) return null;
  const origin = `${new URL(tab.url).origin}/*`;
  if (!(await chrome.permissions.contains({ origins: [origin] })) && !(await chrome.permissions.request({ origins: [origin] }))) return null;
  const [res] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: readConversation }).catch(() => [] as chrome.scripting.InjectionResult<Conversation>[]);
  return (res?.result as Conversation | undefined) ?? null;
}

export function chatMarkdown(conv: Conversation, aiName: string): string {
  let body = '';
  try {
    body = htmlToMarkdown(conv.html);
  } catch {
    body = '';
  }
  if (body.trim().length < conv.text.length / 4) body = conv.text; // the page's layout didn't convert well
  return `# ${conv.title || aiName}\n\n*From ${aiName} · ${conv.url} · saved ${new Date().toLocaleString()}*\n\n${body.trim()}\n`;
}

function download(name: string, text: string): void {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([text], { type: 'text/markdown' }));
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}

export function ChatTools({ page, ai, ais, toast }: { page: chrome.tabs.Tab; ai: Ai | null; ais: Ai[]; toast: (m: string) => void }) {
  const [target, setTarget] = useState('');
  const aiName = ai?.name ?? new URL(page.url ?? 'https://x').host;

  const save = async () => {
    const conv = await readChat(page);
    if (!conv?.text) return toast("Couldn't read the chat on this page.");
    const md = chatMarkdown(conv, aiName);
    const slug = (conv.title || aiName).replace(/[^\p{L}\p{N}]+/gu, '-').replace(/^-|-$/g, '').slice(0, 60) || 'chat';
    download(`${slug}.md`, md);
    toast('Saved the whole chat to your Downloads folder.');
  };

  const carry = async () => {
    const to = ais.find((a) => a.id === target);
    if (!to) return;
    // Typing into the other AI needs access to its site: ask now, while you're clicking (once per site).
    if (!(await ensureSiteAccess(to.homeUrl))) return toast(`Carrying a chat into ${to.name} needs your OK for its site.`);
    const conv = await readChat(page);
    if (!conv?.text) return toast("Couldn't read the chat on this page.");
    let md = chatMarkdown(conv, aiName);
    if (md.length > CARRY_LIMIT) md = `(The start of this chat was shortened to fit.)\n…\n${md.slice(-CARRY_LIMIT)}`;
    const prompt = `Here is a conversation I had with ${aiName}. Please read it, then carry on helping me from where it left off.\n\n---\n${md}\n---`;
    const tab = await openAi(to);
    if (tab?.id === undefined) return toast(`Couldn't open ${to.name}.`);
    toast(`Opening ${to.name}… the chat will be pasted in when it's ready.`);
    const res = await pasteIntoTab(tab.id, prompt);
    toast(res.ok ? `Pasted the chat into ${to.name}. Review it, then press Enter.` : `Couldn't paste into ${to.name}. Are you signed in there?`);
  };

  return (
    <div className="stack" data-testid="chat-tools">
      <div className="row">
        <button type="button" onClick={() => void save()} data-testid="chat-save">
          <Download size={14} /> Save whole chat
        </button>
      </div>
      <DatasetPicker page={page} source={aiName} toast={toast} />
      <div className="row">
        <select className="grow" aria-label="Continue this chat in" value={target} onChange={(e) => setTarget(e.target.value)} data-testid="chat-target">
          <option value="">Continue this chat in…</option>
          {ais
            .filter((a) => a.id !== ai?.id)
            .map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
              </option>
            ))}
        </select>
        <button type="button" disabled={!target} onClick={() => void carry()} data-testid="chat-carry">
          <ArrowRightLeft size={14} /> Go
        </button>
      </div>
    </div>
  );
}

/* ── Accounts: Main, Account 2, … (each its own sign-ins) ───────── */

export function AccountsPanel({ page, toast }: { page: chrome.tabs.Tab | null; toast: (m: string) => void }) {
  const [accounts, setAccounts] = useState<Account[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [mine, setMine] = useState<string | null>(null);
  const [renaming, setRenaming] = useState<string | null>(null);
  const [newName, setNewName] = useState('');
  const refresh = () =>
    void listAccounts().then((r) => {
      setAccounts(r.accounts);
      setError(r.error);
    });
  useEffect(() => {
    refresh();
    void myAccountDir().then(setMine);
  }, []);

  if (error && !accounts?.length) {
    return <p className="hint" data-testid="accounts-unavailable">Accounts need the app's launcher: open the browser from its Start menu or desktop shortcut.</p>;
  }
  const pageUrl = page?.url && isWebUrl(page.url) ? page.url : undefined;
  return (
    <div className="stack" data-testid="accounts">
      {(accounts ?? []).map((a) => (
        <div key={a.dir} className="row list-row" data-testid="account-row" data-dir={a.dir}>
          <UserRound size={15} className={a.dir === mine ? 'accent' : 'muted'} />
          {renaming === a.dir ? (
            <input
              className="grow"
              autoFocus
              defaultValue={a.name}
              onKeyDown={(e) => {
                if (e.key === 'Escape') setRenaming(null);
                if (e.key === 'Enter') {
                  const name = (e.target as HTMLInputElement).value.trim();
                  if (name) void renameAccount(a.dir, name).then(refresh);
                  setRenaming(null);
                }
              }}
              data-testid="account-rename-input"
            />
          ) : (
            <span className="grow clamp-1">
              {a.name}
              {a.dir === mine ? <small className="muted"> · this window</small> : null}
            </span>
          )}
          <button type="button" className="ghost" title="Rename" onClick={() => setRenaming(a.dir)}>
            <Pencil size={13} />
          </button>
          {a.dir !== mine ? (
            <button
              type="button"
              onClick={() => void openInAccount(a.dir, pageUrl).then((ok) => toast(ok ? `Opening ${pageUrl ? 'this page' : 'a window'} in ${a.name}.` : `Couldn't open ${a.name}.`))}
              title={pageUrl ? `Open this page in ${a.name}` : `Open a window in ${a.name}`}
              data-testid="account-open"
            >
              Open {pageUrl ? 'page' : 'window'} here
            </button>
          ) : null}
        </div>
      ))}
      <div className="row">
        <input className="grow" placeholder="New account name (optional)" value={newName} onChange={(e) => setNewName(e.target.value)} data-testid="account-new-name" />
        <button
          type="button"
          onClick={() =>
            void addAccount(newName.trim() || undefined).then((acc) => {
              setNewName('');
              refresh();
              if (acc) void openInAccount(acc.dir, pageUrl).then(() => toast(`Added ${acc.name}. Sign in to sites there; it keeps its own sign-ins.`));
              else toast("Couldn't add an account.");
            })
          }
          data-testid="account-add"
        >
          <Plus size={14} /> Add account
        </button>
      </div>
      <p className="hint">Each account is its own browser profile with its own sign-ins, in its own window. Notes and clips are kept per account too.</p>
    </div>
  );
}
