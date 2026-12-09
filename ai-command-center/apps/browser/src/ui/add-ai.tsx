import { Check, Plus, X } from 'lucide-react';
import { useMemo, useState } from 'react';
import { ulid } from 'ulid';
import { normalizeHttpUrl } from '@acc/contracts';
import { update } from '../shared/db';
import { colorFor, looksLikeAi, searchDirectory, type DirectoryEntry } from '../shared/directory';
import { isAiPage, type Ai } from '../shared/providers';
import { AiBadge } from './common';

// The "+" bubble at the end of the AI grid: type an AI's name and it's added right away. Only AI
// tools (and sites whose built-in AI is the point, like Canva) are in the list; an address that
// isn't is checked for signs of AI first.

/** The "+" tile itself (the form shows under the grid). */
export function AddAiTile({ big, open, onClick }: { big?: boolean; open: boolean; onClick: () => void }) {
  return (
    <button type="button" className={`${big ? 'ai-big' : 'ai-tile'} add-tile${open ? ' on' : ''}`} title="Add another AI" onClick={onClick} data-testid="add-ai-tile">
      <span className="add-plus" style={big ? { width: 40, height: 40 } : { width: 26, height: 26 }} aria-hidden>
        <Plus size={big ? 22 : 16} />
      </span>
      <span className="clamp-1">Add an AI</span>
    </button>
  );
}

const isLocal = (url: string) => /^https?:\/\/(localhost|127\.0\.0\.1|\[::1\])(:\d+)?(\/|$)/i.test(url);

function slugFor(name: string, taken: Ai[]): string {
  const base = name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'ai';
  let slug = base;
  for (let n = 2; taken.some((a) => a.slug === slug); n++) slug = `${base}-${n}`;
  return slug;
}

export function AddAiForm({ ais, onClose, toast }: { ais: Ai[]; onClose: () => void; toast: (m: string) => void }) {
  const [q, setQ] = useState('');
  const [address, setAddress] = useState('');
  const [busy, setBusy] = useState(false);
  const [notAi, setNotAi] = useState<{ name: string; why: 'not-ai' | 'no-check' } | null>(null);
  const [unreachable, setUnreachable] = useState<string | null>(null);
  const hits = useMemo(() => searchDirectory(q), [q]);
  const have = (url: string) => ais.find((a) => isAiPage(url, a) || new URL(a.homeUrl).host === new URL(url).host);

  const add = async (name: string, homeUrl: string) => {
    const existing = have(homeUrl);
    if (existing) return toast(`${existing.name} is already in your AIs.`);
    const id = ulid();
    await update('customProviders', (list) => [...list, { id, slug: slugFor(name, ais), name, homeUrl, color: colorFor(name) }]);
    toast(`Added ${name}. It's in your AIs now.`);
    onClose();
  };

  /** An address that isn't in the list: added if it's on this computer or the page looks like an AI tool. */
  const checkAndAdd = async () => {
    const url = normalizeHttpUrl(address);
    if (!url) return toast('Type the address, e.g. example.com.');
    const name = q.trim() || new URL(url).host.replace(/^www\./, '');
    if (isLocal(url)) return add(name, url); // your own AI running on this computer
    setBusy(true);
    setNotAi(null);
    setUnreachable(null);
    try {
      // Reading the page needs your OK for that one site (Chromium asks).
      const origin = `${new URL(url).origin}/*`;
      const granted = await chrome.permissions.request({ origins: [origin] }).catch(() => false);
      if (!granted) return toast("Couldn't check that site without your OK.");
      let res: Response;
      try {
        res = await fetch(url, { credentials: 'omit' });
      } catch {
        // Nothing answered: the name doesn't exist (often a typo) or the site is down.
        setNotAi(null);
        setUnreachable(new URL(url).host);
        return;
      }
      const html = await res.text();
      if (res.ok && looksLikeAi(html)) await add(name, url);
      else setNotAi({ name, why: res.ok ? 'not-ai' : 'no-check' });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="card stack add-ai" data-testid="add-ai-form">
      <div className="row">
        <input
          className="grow"
          autoFocus
          placeholder="Name of an AI (e.g. Arena, Canva, Suno)"
          value={q}
          onChange={(e) => {
            setQ(e.target.value);
            setNotAi(null);
            setUnreachable(null);
          }}
          onKeyDown={(e) => {
            const first = hits.find((h) => !have(h.url));
            if (e.key === 'Enter' && first) void add(first.name, first.url);
            if (e.key === 'Escape') onClose();
          }}
          data-testid="add-ai-name"
        />
        <button type="button" className="ghost" title="Close" onClick={onClose}>
          <X size={14} />
        </button>
      </div>
      {hits.map((h: DirectoryEntry) => {
        const there = have(h.url);
        return (
          <div key={h.url} className="row list-row" data-testid="add-ai-hit">
            <AiBadge ai={{ name: h.name, color: colorFor(h.name) }} size={20} />
            <span className="grow clamp-1">
              {h.name} <small className="muted">{new URL(h.url).host.replace(/^www\./, '')}</small>
            </span>
            {there ? (
              <small className="muted row">
                <Check size={13} /> In your AIs
              </small>
            ) : (
              <button type="button" className="primary" onClick={() => void add(h.name, h.url)} data-testid="add-ai-pick">
                <Plus size={13} /> Add
              </button>
            )}
          </div>
        );
      })}
      {q.trim() && !hits.length ? <p className="hint">That one isn't in my list of AI tools. Paste its address and I'll check it's an AI:</p> : null}
      {q.trim() ? (
        <div className="row">
          <input className="grow" placeholder="Its address (e.g. example.ai or localhost:3000)" value={address} onChange={(e) => setAddress(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && void checkAndAdd()} data-testid="add-ai-address" />
          <button type="button" disabled={busy || !address.trim()} onClick={() => void checkAndAdd()} data-testid="add-ai-check">
            {busy ? 'Checking…' : 'Add'}
          </button>
        </div>
      ) : null}
      {unreachable ? (
        <p className="hint danger" data-testid="add-ai-unreachable">
          {unreachable} can't be reached: that address doesn't exist (check the spelling) or the site is down right now. Nothing was added.
        </p>
      ) : null}
      {notAi ? (
        <div className="row">
          <span className="grow hint">
            {notAi.why === 'not-ai'
              ? "That page doesn't look like an AI tool, so I didn't add it. If it really has a helpful AI built in:"
              : "That site doesn't let apps check it (it blocks automated visits), so I couldn't tell if it's an AI tool. If it is:"}
          </span>
          <button type="button" className="ghost" onClick={() => void add(notAi.name, normalizeHttpUrl(address)!)} data-testid="add-ai-anyway">
            Add anyway
          </button>
        </div>
      ) : null}
    </div>
  );
}
