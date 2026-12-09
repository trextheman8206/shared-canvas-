import { ArrowLeftRight, Pencil, Sparkles, Trash2, UserRound } from 'lucide-react';
import { useEffect, useState } from 'react';
import { getPanelSide, setPanelSide, type PanelSideChoice } from '../shared/accounts';
import { aiForUrl, allAis } from '../shared/providers';
import { addSiteAccount, allowSite, allSites, removeSiteAccount, renameSiteAccount, SITE_ACCOUNTS_KEY, siteFor, switchSiteAccount, type Site, type SiteState } from '../shared/site-accounts';
import { useCurrentPage, useStore } from '../ui/hooks';

const ADD = '__add__';
const MANAGE = '__manage__';

/** Settings: put the panel on the left or the right (the browser restarts and keeps your tabs). */
export function PanelSidePicker({ toast }: { toast: (m: string) => void }) {
  const [side, setSide] = useState<PanelSideChoice | null | 'unknown'>('unknown');
  useEffect(() => void getPanelSide().then(setSide), []);
  if (side === null) return <p className="hint">Moving the panel needs the app's launcher; open the browser from its Start menu shortcut.</p>;
  const choose = async (next: PanelSideChoice) => {
    if (next === side) return;
    const error = await setPanelSide(next, true);
    if (error) return toast(error);
    setSide(next);
    toast(`Moving the panel to the ${next}: the browser restarts and brings your tabs back.`);
  };
  return (
    <div className="stack">
      <p className="hint">The browser restarts for a moment to move it, and brings back your windows and tabs.</p>
      <div className="row" data-testid="panel-side">
        {(['left', 'right'] as const).map((s) => (
          <button key={s} type="button" className={side === s ? 'primary' : ''} disabled={side === 'unknown'} onClick={() => void choose(s)} data-testid={`panel-side-${s}`}>
            {s === 'left' ? 'Left' : 'Right'}
            {side === s ? ' ✓' : ''}
          </button>
        ))}
      </div>
    </div>
  );
}


export function useSiteStates(): Record<string, SiteState> {
  const [all, setAll] = useState<Record<string, SiteState>>({});
  useEffect(() => {
    void allSites().then(setAll);
    const onChange = (changes: Record<string, chrome.storage.StorageChange>, area: string) => {
      if (area === 'local' && changes[SITE_ACCOUNTS_KEY]) setAll((changes[SITE_ACCOUNTS_KEY].newValue as Record<string, SiteState> | undefined) ?? {});
    };
    chrome.storage.onChanged.addListener(onChange);
    return () => chrome.storage.onChanged.removeListener(onChange);
  }, []);
  return all;
}

/** "ChatGPT: Account 1 ▾": switch which of your accounts this site uses, right in this tab. */
function SiteAccountBar({ site, label, toast }: { site: Site; label: string; toast: (m: string) => void }) {
  const state = useSiteStates()[site.key] ?? { active: null, slots: [] };
  const [busy, setBusy] = useState(false);
  const [manage, setManage] = useState(false);
  const [renaming, setRenaming] = useState<string | null>(null);

  const pick = async (value: string) => {
    if (value === MANAGE) return setManage((v) => !v);
    // Chromium asks once per site before the panel may touch its sign-in cookies.
    if (!(await allowSite(site))) return toast(`Switching accounts on ${label} needs your OK for that site.`);
    setBusy(true);
    try {
      if (value === ADD) {
        const r = await addSiteAccount(site);
        toast(r.error ?? `Saved your current ${label} sign-in. Now sign in with your other account here (Quiet Post can fill the email). After that, switching is one click.`);
      } else {
        const name = state.slots.find((s) => s.id === value)?.name ?? 'that account';
        const error = await switchSiteAccount(site, value);
        toast(error ?? `Switched ${label} to ${name}.`);
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="stack site-accounts" data-testid="site-accounts">
      <label className="row" title="Each account's sign-in is saved on this PC, encrypted by Windows, and swapped in when you switch.">
        <UserRound size={14} className="muted" />
        <span className="muted clamp-1 site-label">{label}</span>
        <select className="grow" value={state.active ?? 'current'} disabled={busy} onChange={(e) => void pick(e.target.value)} data-testid="site-account">
          {state.slots.length ? (
            state.slots.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))
          ) : (
            <option value="current">Signed in as you are now</option>
          )}
          <option value={ADD}>+ Add another {label} account…</option>
          {state.slots.length ? <option value={MANAGE}>Rename or remove…</option> : null}
        </select>
      </label>
      {busy ? <small className="muted">Switching…</small> : null}
      {manage
        ? state.slots.map((s) => (
            <div key={s.id} className="row list-row" data-testid="site-account-row">
              {renaming === s.id ? (
                <input
                  className="grow"
                  autoFocus
                  defaultValue={s.name}
                  onKeyDown={(e) => {
                    if (e.key === 'Escape') setRenaming(null);
                    if (e.key === 'Enter') void renameSiteAccount(site, s.id, (e.target as HTMLInputElement).value).then(() => setRenaming(null));
                  }}
                  data-testid="site-account-rename"
                />
              ) : (
                <span className="grow clamp-1">
                  {s.name}
                  {s.id === state.active ? <small className="muted"> · in use</small> : null}
                </span>
              )}
              <button type="button" className="ghost" title="Rename" onClick={() => setRenaming(s.id)}>
                <Pencil size={13} />
              </button>
              {s.id !== state.active ? (
                <button type="button" className="ghost danger" title="Remove (forgets its saved sign-in)" onClick={() => void removeSiteAccount(site, s.id).then((e) => e && toast(e))} data-testid="site-account-remove">
                  <Trash2 size={13} />
                </button>
              ) : null}
            </div>
          ))
        : null}
    </div>
  );
}

/** The top of the panel (always visible): the site's account picker and moving the panel. */
export function PanelHeader({ toast }: { toast: (m: string) => void }) {
  const page = useCurrentPage();
  const custom = useStore('customProviders');
  const [side, setSide] = useState<PanelSideChoice | null>(null);
  const [confirmMove, setConfirmMove] = useState(false);
  useEffect(() => void getPanelSide().then(setSide), []);

  const site = siteFor(page?.url);
  const ai = page?.url ? aiForUrl(page.url, allAis(custom)) : null;
  const label = site && site.key === site.label && ai ? ai.name : (site?.label ?? '');

  const move = async () => {
    const next: PanelSideChoice = side === 'left' ? 'right' : 'left';
    setConfirmMove(false);
    const error = await setPanelSide(next, true);
    if (error) toast(error);
    else {
      setSide(next);
      toast(`Moving the panel to the ${next}: the browser restarts and brings your tabs back.`);
    }
  };

  return (
    <header className="panel-head stack">
      <div className="row">
        <Sparkles size={16} className="accent" />
        <strong className="grow">AI Command Center</strong>
        {side ? (
          <button type="button" className="ghost" title={`Move this panel to the ${side === 'left' ? 'right' : 'left'} side`} onClick={() => setConfirmMove((v) => !v)} data-testid="panel-move">
            <ArrowLeftRight size={15} /> Move {side === 'left' ? 'right' : 'left'}
          </button>
        ) : null}
      </div>
      {confirmMove ? (
        <div className="row card">
          <span className="grow hint">Move the panel to the {side === 'left' ? 'right' : 'left'}? The browser restarts for a moment and brings your tabs back.</span>
          <button type="button" className="primary" onClick={() => void move()} data-testid="panel-move-confirm">
            Move it
          </button>
          <button type="button" className="ghost" onClick={() => setConfirmMove(false)}>
            Cancel
          </button>
        </div>
      ) : null}
      {site ? <SiteAccountBar key={site.key} site={site} label={label} toast={toast} /> : null}
    </header>
  );
}