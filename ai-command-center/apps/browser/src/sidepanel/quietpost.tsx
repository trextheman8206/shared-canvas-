import { ClipboardCopy, ExternalLink, KeyRound, Mail, RefreshCw } from 'lucide-react';
import { useEffect, useState } from 'react';
import { copyText } from '../shared/actions';
import { update, type Settings } from '../shared/db';
import { fillCode, fillEmail, signinFields, type FillResult } from '../shared/page';
import { isWebUrl } from '../shared/providers';
import { quietpostStatus, signinMessages, type QuietpostStatus, type SigninMessage } from '../shared/quietpost';
import { timeAgo } from '../ui/common';
import { useStore } from '../ui/hooks';

const WATCH_MS = 10 * 60_000;

async function inPage<T>(tab: chrome.tabs.Tab, func: (...args: never[]) => T, args: unknown[] = []): Promise<T | null> {
  if (tab.id === undefined || !isWebUrl(tab.url)) return null;
  const origin = `${new URL(tab.url).origin}/*`;
  if (!(await chrome.permissions.contains({ origins: [origin] })) && !(await chrome.permissions.request({ origins: [origin] }))) return null;
  try {
    const [res] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: func as () => T, args: args as [] });
    return (res?.result as T | undefined) ?? null;
  } catch {
    return null;
  }
}

/** Every Quiet Post address (as Quiet Post reports them), plus one you typed yourself. */
function addressChoices(status: QuietpostStatus | null, saved: string): string[] {
  return [...new Set([...(status?.addresses ?? []), ...(saved ? [saved] : [])])];
}

export function useQuietpostStatus(): [QuietpostStatus | null, () => void] {
  const [status, setStatus] = useState<QuietpostStatus | null>(null);
  const refresh = () => void quietpostStatus().then(setStatus);
  useEffect(refresh, []);
  return [status, refresh];
}

function AddressForm({ initial, onSaved }: { initial: string; onSaved: () => void }) {
  const [value, setValue] = useState(initial);
  const save = async () => {
    const v = value.trim();
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v)) return;
    await update('settings', (s): Settings => ({ ...s, quietpostEmail: v }));
    onSaved();
  };
  return (
    <div className="row">
      <input className="grow" type="email" placeholder="you@your-quietpost-domain" value={value} onChange={(e) => setValue(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && void save()} data-testid="qp-email-input" />
      <button type="button" onClick={() => void save()} data-testid="qp-email-save">
        Save
      </button>
    </div>
  );
}

/** On a sign-in page: fill your Quiet Post address, then paste the code Quiet Post receives. */
export function QuietpostSignin({ page, onAiSite, toast }: { page: chrome.tabs.Tab; onAiSite: boolean; toast: (m: string) => void }) {
  const settings = useStore('settings');
  const [status, refreshStatus] = useQuietpostStatus();
  const [fields, setFields] = useState<{ email: boolean; code: boolean } | null>(null);
  const [since, setSince] = useState<number | null>(null);
  const [messages, setMessages] = useState<SigninMessage[]>([]);
  const [editing, setEditing] = useState(false);
  const email = settings.quietpostEmail || status?.addresses[0] || '';

  // What the page is asking for right now (re-checked when it changes).
  useEffect(() => {
    let alive = true;
    void inPage(page, signinFields).then((f) => alive && setFields(f));
    return () => {
      alive = false;
    };
  }, [page.id, page.url, page.status]);

  // Watch Quiet Post for the code while you sign in.
  useEffect(() => {
    if (since === null) return;
    let alive = true;
    const poll = () =>
      void signinMessages(since).then((list) => {
        if (alive) setMessages(list);
      });
    poll();
    const timer = setInterval(() => {
      if (Date.now() - since > WATCH_MS) setSince(null);
      else poll();
    }, 3000);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [since]);

  if (!onAiSite && !fields?.email && !fields?.code && since === null) return null;

  const useEmail = async () => {
    const res = await inPage<FillResult>(page, fillEmail as never, [email]);
    setSince(Date.now() - 60_000);
    if (res?.ok) toast('Filled your Quiet Post address. Press Continue on the page; the code will show up here.');
    else toast("Couldn't find an email box on this page. Choose \"Continue with email\" there first.");
  };

  const pasteCode = async (code: string) => {
    const res = await inPage<FillResult>(page, fillCode as never, [code]);
    if (page.id !== undefined) await chrome.tabs.update(page.id, { active: true });
    if (res?.ok) toast('Code filled in. Check it, then press Continue or Verify on the page.');
    else void copyText(code).then(() => toast('Copied the code. Click the code box on the page and press Ctrl+V.'));
  };

  return (
    <div className="card stack qp" data-testid="qp-card">
      <div className="row">
        <Mail size={16} className="accent" />
        <strong className="grow">Sign in with Quiet Post</strong>
        <button type="button" className="ghost" title="Check the Quiet Post connection" onClick={refreshStatus}>
          <RefreshCw size={13} />
        </button>
      </div>
      {!email || editing ? (
        <>
          <p className="hint">Your Quiet Post address, used instead of Gmail when a site offers "Continue with email":</p>
          <AddressForm
            initial={email}
            onSaved={() => {
              setEditing(false);
              toast('Saved your Quiet Post address.');
            }}
          />
        </>
      ) : (
        <>
          {addressChoices(status, settings.quietpostEmail).length > 1 ? (
            <select
              aria-label="Which Quiet Post address to use"
              value={email}
              onChange={(e) => {
                const quietpostEmail = e.target.value; // read it now, before the radio snaps back
                void update('settings', (s): Settings => ({ ...s, quietpostEmail }));
              }}
              data-testid="qp-address-pick"
            >
              {addressChoices(status, settings.quietpostEmail).map((a) => (
                <option key={a} value={a}>
                  {a}
                </option>
              ))}
            </select>
          ) : null}
          <div className="row">
            <button type="button" className="primary" onClick={() => void useEmail()} data-testid="qp-fill-email">
              <Mail size={14} /> Use {email}
            </button>
            <button type="button" className="ghost" onClick={() => setEditing(true)}>
              Change
            </button>
          </div>
          {since === null ? (
            <button type="button" className="ghost" onClick={() => setSince(Date.now() - 60_000)} data-testid="qp-watch">
              <KeyRound size={14} /> Watch Quiet Post for a sign-in code
            </button>
          ) : (
            <p className="hint" data-testid="qp-watching">
              Watching Quiet Post for a sign-in code…
            </p>
          )}
        </>
      )}
      {messages.map((m) => (
        <div key={m.id} className="qp-message stack" data-testid="qp-message">
          <div className="row">
            <span className="grow clamp-1">{m.subject || m.from}</span>
            <small className="muted">{timeAgo(m.receivedAt)}</small>
          </div>
          {m.codes.map((code) => (
            <div key={code} className="row">
              <code className="qp-code grow" data-testid="qp-code">
                {code}
              </code>
              <button type="button" className="primary" onClick={() => void pasteCode(code)} data-testid="qp-paste-code">
                Paste code
              </button>
              <button type="button" className="ghost" title="Copy" onClick={() => void copyText(code).then(() => toast('Copied.'))}>
                <ClipboardCopy size={14} />
              </button>
            </div>
          ))}
          {m.links.slice(0, 1).map((link) => (
            <button
              key={link}
              type="button"
              onClick={() => page.id !== undefined && void chrome.tabs.update(page.id, { url: link, active: true })}
              data-testid="qp-open-link"
            >
              <ExternalLink size={14} /> Open the sign-in link
            </button>
          ))}
        </div>
      ))}
      {status && !status.connected ? (
        <p className="hint" data-testid="qp-not-connected">
          Quiet Post isn't connected to this browser yet, so codes won't appear here. You can still read them in Quiet Post.
        </p>
      ) : null}
    </div>
  );
}

/** Settings: your address and whether Quiet Post is connected. */
export function QuietpostSettings({ toast }: { toast: (m: string) => void }) {
  const settings = useStore('settings');
  const [status, refresh] = useQuietpostStatus();
  const current = settings.quietpostEmail || status?.addresses[0] || '';
  return (
    <div className="stack" data-testid="qp-settings">
      <p className="hint">Sign in to sites with a Quiet Post address instead of Gmail. The panel fills it in, and shows the code Quiet Post receives.</p>
      {status?.addresses.length ? (
        <div className="stack" data-testid="qp-addresses">
          {status.addresses.map((a) => (
            <label key={a} className="row list-row">
              <input
                type="radio"
                name="qp-address"
                style={{ width: 'auto' }}
                checked={a === current}
                onChange={() => void update('settings', (s): Settings => ({ ...s, quietpostEmail: a })).then(() => toast(`Sign-ins will use ${a}.`))}
              />
              <span className="grow clamp-1">{a}</span>
              <button type="button" className="ghost" title="Copy" onClick={() => void copyText(a).then(() => toast('Copied.'))}>
                <ClipboardCopy size={13} />
              </button>
            </label>
          ))}
        </div>
      ) : null}
      <AddressForm initial={current} onSaved={() => toast('Saved your Quiet Post address.')} />
      <div className="row">
        <span className="hint grow" data-testid="qp-status">
          {status === null
            ? 'Checking Quiet Post…'
            : status.connected
              ? `Quiet Post is connected${status.addresses.length ? ` (${status.addresses.join(', ')})` : ''}.`
              : "Quiet Post isn't connected yet. Codes will show here once Quiet Post's browser link is turned on."}
        </span>
        <button type="button" className="ghost" onClick={refresh}>
          <RefreshCw size={13} />
        </button>
      </div>
    </div>
  );
}
