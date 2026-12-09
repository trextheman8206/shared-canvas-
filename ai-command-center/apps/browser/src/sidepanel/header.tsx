import { ArrowLeftRight, Sparkles, UserRound } from 'lucide-react';
import { useEffect, useState } from 'react';
import { addAccount, getPanelSide, listAccounts, myAccountDir, openInAccount, setPanelSide, type Account, type PanelSideChoice } from '../shared/accounts';
import { isWebUrl } from '../shared/providers';
import { useCurrentPage } from '../ui/hooks';

const NEW = '__new__';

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

/** The top of the panel: which account this window is, switch account, and move the panel. */
export function PanelHeader({ toast }: { toast: (m: string) => void }) {
  const page = useCurrentPage();
  const [accounts, setAccounts] = useState<Account[] | null>(null);
  const [mine, setMine] = useState('Default');
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState('');
  const [side, setSide] = useState<PanelSideChoice | null>(null);
  const [confirmMove, setConfirmMove] = useState(false);

  const refresh = () => void listAccounts().then((r) => setAccounts(r.error ? null : r.accounts));
  useEffect(() => {
    refresh();
    void myAccountDir().then(setMine);
    void getPanelSide().then(setSide);
  }, []);

  const pageUrl = page?.url && isWebUrl(page.url) ? page.url : undefined;
  const switchTo = async (dir: string) => {
    const acc = accounts?.find((a) => a.dir === dir);
    if (!acc || dir === mine) return;
    const ok = await openInAccount(dir, pageUrl);
    toast(ok ? `Opened ${pageUrl ? 'this page' : 'a window'} in ${acc.name}. Each account keeps its own sign-ins.` : `Couldn't open ${acc.name}.`);
  };
  const add = async () => {
    const acc = await addAccount(name.trim() || undefined);
    setAdding(false);
    setName('');
    if (!acc) return toast("Couldn't add an account.");
    refresh();
    await openInAccount(acc.dir, pageUrl);
    toast(`Added ${acc.name} and opened it in its own window. Sign in to sites there; they stay signed in.`);
  };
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
        {accounts ? (
          <label className="row account-pick" title="Your accounts: each has its own sign-ins">
            <UserRound size={14} className="muted" />
            <select
              aria-label="Account"
              value={mine}
              onChange={(e) => {
                if (e.target.value === NEW) setAdding(true);
                else void switchTo(e.target.value);
              }}
              data-testid="account-switch"
            >
              {accounts.map((a) => (
                <option key={a.dir} value={a.dir}>
                  {a.name}
                </option>
              ))}
              <option value={NEW}>+ New account…</option>
            </select>
          </label>
        ) : null}
        {side ? (
          <button type="button" className="ghost" title={`Move this panel to the ${side === 'left' ? 'right' : 'left'}`} onClick={() => setConfirmMove(true)} data-testid="panel-move">
            <ArrowLeftRight size={15} />
          </button>
        ) : null}
      </div>
      {adding ? (
        <div className="row">
          <input className="grow" autoFocus placeholder="Name for the new account (e.g. Work)" value={name} onChange={(e) => setName(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && void add()} data-testid="account-new-name-top" />
          <button type="button" className="primary" onClick={() => void add()} data-testid="account-add-top">
            Add
          </button>
          <button type="button" className="ghost" onClick={() => setAdding(false)}>
            Cancel
          </button>
        </div>
      ) : null}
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
    </header>
  );
}
