import { Cloud, FolderOpen, HardDrive, Plus, RefreshCw, Trash2 } from 'lucide-react';
import { useEffect, useState } from 'react';
import { update, type Settings } from '../shared/db';
import { openUrl } from '../shared/actions';
import { addCloudAccount, addMega, cachedCloudStatus, CLOUD_KINDS, CLOUD_SITES, cloudName, cloudSearch, cloudStatus, mountCloud, openCloudDrive, openCloudFile, removeCloud, size, unmountCloud, type CloudAccount, type CloudHit, type CloudStatus } from '../shared/cloud';
import { addSiteAccount, allowSite, allSites, ensureCurrentSlot, siteFor, siteState, switchSiteAccount, type SiteState } from '../shared/site-accounts';
import { useStore } from '../ui/hooks';

/** Settings → Cloud pool: your cloud accounts (biggest first), the drive, and where downloads go. */
export function CloudPanel({ toast }: { toast: (m: string) => void }) {
  const settings = useStore('settings');
  const [mega, setMega] = useState(false);
  const [status, setStatus] = useState<CloudStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const refresh = async () => {
    const s = await cloudStatus();
    if ('error' in s) setError(s.error);
    else {
      setError(null);
      setStatus(s);
    }
    return s;
  };
  useEffect(() => {
    void refresh();
  }, []);

  const add = async (kind: string, label: string) => {
    setBusy(true);
    await addCloudAccount(kind, label, status?.accounts.length ?? 0, toast, setStatus);
    setBusy(false);
  };
  if (error) return <p className="hint">{error.includes('not found') ? "The cloud pool needs the app's launcher: open the browser from its Start menu shortcut." : error}</p>;
  if (!status) return <p className="hint">Checking your clouds…</p>;
  const total = status.accounts.reduce((n, a) => n + Math.max(0, a.total), 0);
  const free = status.accounts.reduce((n, a) => n + Math.max(0, a.free), 0);

  return (
    <div className="stack" data-testid="cloud">
      {!status.rclone ? <p className="hint">rclone isn't installed, so only Google Drive for desktop can be used. Install it with: winget install Rclone.Rclone</p> : null}
      <p className="hint">Your accounts, biggest first. Things the app saves go to the first one with room, so the biggest fills up first, then the next.</p>
      {status.accounts.map((a) => (
        <div key={a.name} className="stack list-row" data-testid="cloud-account">
          <div className="row">
            <Cloud size={14} className="accent" />
            <span className="grow clamp-1">
              {cloudName(a)}
            </span>
            <small className="muted">{a.total < 0 ? 'size unknown (used last)' : `${size(a.used)} of ${size(a.total)}`}</small>
            {a.path ? null : (
              <button type="button" className="ghost danger" title="Disconnect this account" onClick={() => void removeCloud(a.name).then((e) => (e ? toast(e) : void refresh()))}>
                <Trash2 size={13} />
              </button>
            )}
          </div>
          <div className="meter">
            <div style={{ width: `${a.total > 0 ? Math.min(100, (100 * a.used) / a.total) : 0}%` }} />
          </div>
        </div>
      ))}
      {status.accounts.length ? (
        <small className="muted">
          Together: {size(free)} free of {size(total)}
        </small>
      ) : null}
      <div className="row wrap">
        {CLOUD_KINDS.map(([kind, label]) => (
          <button key={kind} type="button" disabled={busy || !status.rclone} onClick={() => (kind === 'mega' ? setMega(true) : void add(kind, label))} data-testid={`cloud-add-${kind}`}>
            <Plus size={13} /> {label}
          </button>
        ))}
        <button type="button" className="ghost" title="Check again" onClick={() => void refresh()}>
          <RefreshCw size={13} />
        </button>
      </div>
      {mega ? <MegaForm toast={toast} done={(added) => { setMega(false); if (added) void refresh(); }} /> : null}
      <p className="hint">New sign-ins open in a private window, so the site asks which account: pick the one you want to add.</p>

      <div className="row">
        <HardDrive size={14} className="muted" />
        <span className="grow">{status.mounted ? `All of them together are drive ${status.mounted}` : 'Show them all as one drive'}</span>
        {status.mounted ? (
          <>
            <button type="button" onClick={() => void openCloudDrive().then((e) => e && toast(e))}>
              <FolderOpen size={13} /> Open
            </button>
            <button type="button" className="ghost" onClick={() => void unmountCloud().then(refresh)}>
              Turn off
            </button>
          </>
        ) : (
          <button
            type="button"
            disabled={!status.winfsp || !status.accounts.length || busy}
            title={status.winfsp ? '' : 'Needs WinFsp: winget install WinFsp.WinFsp'}
            onClick={() => {
              setBusy(true);
              void mountCloud().then((r) => {
                setBusy(false);
                toast('error' in r ? r.error : r.letter ? `Your cloud pool is drive ${r.letter}.` : 'Starting the drive… check again in a moment.');
                void refresh();
              });
            }}
            data-testid="cloud-mount"
          >
            Turn on
          </button>
        )}
      </div>
      <label className="row">
        <input type="checkbox" checked={!!settings.cloudDownloads} onChange={(e) => {
            const on = e.target.checked;
            void update('settings', (x): Settings => ({ ...x, cloudDownloads: on }));
          }} data-testid="cloud-downloads" style={{ width: 'auto' }} />
        <span>Move finished downloads to my cloud pool (keeps this PC from filling up)</span>
      </label>
    </div>
  );
}

/** Search → "Search my clouds": file names in every account. */
export function CloudSearch({ q, toast }: { q: string; toast: (m: string) => void }) {
  const [hits, setHits] = useState<CloudHit[] | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => setHits(null), [q]);
  if (q.trim().length < 2) return null;
  return (
    <div className="stack" data-testid="cloud-search">
      <button
        type="button"
        disabled={busy}
        onClick={() => {
          setBusy(true);
          void cloudSearch(q).then((r) => {
            setBusy(false);
            if (r.error) toast(r.error);
            setHits(r.hits);
          });
        }}
        data-testid="cloud-search-go"
      >
        <Cloud size={14} /> {busy ? 'Searching your clouds…' : `Search my clouds for “${q.trim()}”`}
      </button>
      {hits && !hits.length ? <small className="muted">Nothing in your clouds matches.</small> : null}
      {hits?.map((h) => (
        <button key={`${h.account}/${h.path}`} type="button" className="list-item" onClick={() => void openCloudFile(h).then((e) => e && toast(e))} data-testid="cloud-hit">
          <span className="clamp-1">{h.path.split('/').pop()}</span>
          <small className="muted clamp-1">
            {h.label} · {h.path} · {size(h.size)}
          </small>
        </button>
      ))}
    </div>
  );
}

/** Home → "Your clouds": a tile per cloud account (click to open it), and "+" to add one. */
export function CloudTiles({ toast }: { toast: (m: string) => void }) {
  const [status, setStatus] = useState<CloudStatus | null>(null);
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [linking, setLinking] = useState<{ cloud: CloudAccount; url: string } | null>(null);
  const [mega, setMega] = useState(false);
  useEffect(() => {
    void cachedCloudStatus().then((s) => s && setStatus((cur) => cur ?? s));
    void cloudStatus().then((s) => !('error' in s) && setStatus(s));
  }, []);
  if (!status) return <small className="muted">Checking your clouds…</small>;

  /** Opens the cloud's website signed in as that account: each cloud tile keeps its own sign-in. */
  const open = async (a: CloudAccount) => {
    if (a.path) return void openCloudFile({ account: a.name, label: a.label, path: '', size: 0, modified: '' }).then((e) => e && toast(e));
    const url = (await siteOverrides())[a.kind] ?? CLOUD_SITES[a.kind];
    const site = siteFor(url);
    if (!url || !site) return;
    const links = await cloudLinks();
    const state = await siteState(site);
    const slot = links[a.name];
    if (slot && state.slots.some((s) => s.id === slot)) {
      if (state.active !== slot) {
        if (!(await allowSite(site))) return toast(`Switching sign-ins needs your OK for ${a.label}'s site.`);
        const err = await switchSiteAccount(site, slot);
        if (err) return toast(err);
      }
      return void openUrl(url);
    }
    const sameKind = status.accounts.filter((x) => x.kind === a.kind && !x.path);
    if (sameKind.length <= 1 && !state.slots.length) return void openUrl(url); // only one: the sign-in you have
    setLinking({ cloud: a, url });
  };
  const total = status.accounts.reduce((n, a) => n + Math.max(0, a.total), 0);
  const free = status.accounts.reduce((n, a) => n + Math.max(0, a.free), 0);

  return (
    <div className="stack" data-testid="cloud-tiles">
      <div className="ai-grid">
        {status.accounts.map((a) => (
          <button key={a.name} type="button" className="ai-tile cloud-tile" title={a.path ? `Open ${a.path}` : `Open ${a.label} (${a.name})`} onClick={() => open(a)} data-testid="cloud-tile">
            <span className="add-plus cloud-icon" style={{ width: 26, height: 26 }} aria-hidden>
              <Cloud size={15} />
            </span>
            <span className="stack grow" style={{ gap: 2, minWidth: 0 }}>
              <span className="clamp-1">{cloudName(a)}</span>
              <small className="muted clamp-1">{a.total < 0 ? 'size unknown' : a.free <= 0 ? `full (${size(a.total)})` : `${size(a.free)} free of ${size(a.total)}`}</small>
              <span className="meter">
                <span style={{ display: 'block', width: `${a.total > 0 ? Math.min(100, (100 * a.used) / a.total) : 0}%` }} />
              </span>
            </span>
          </button>
        ))}
        <button type="button" className={`ai-tile add-tile${adding ? ' on' : ''}`} onClick={() => setAdding((v) => !v)} disabled={!status.rclone} data-testid="cloud-tile-add">
          <span className="add-plus" style={{ width: 26, height: 26 }} aria-hidden>
            <Plus size={16} />
          </span>
          <span className="clamp-1">Add a cloud</span>
        </button>
      </div>
      {mega ? <MegaForm toast={toast} done={(added) => { setMega(false); setAdding(false); if (added) void cloudStatus().then((s) => !('error' in s) && setStatus(s)); }} /> : null}
      {linking ? <SignInChooser cloud={linking.cloud} url={linking.url} toast={toast} done={() => setLinking(null)} /> : null}      {adding ? (
        <div className="row wrap card">
          {CLOUD_KINDS.map(([kind, label]) => (
            <button
              key={kind}
              type="button"
              disabled={busy}
              onClick={() => {
                if (kind === 'mega') return setMega(true);
                setBusy(true);
                void addCloudAccount(kind, label, status.accounts.length, toast, setStatus).then(() => {
                  setBusy(false);
                  setAdding(false);
                });
              }}
            >
              <Plus size={13} /> {label}
            </button>
          ))}
        </div>
      ) : null}
      {status.accounts.length ? (
        <small className="muted">
          Together: {size(free)} free of {size(total)}. Things the app saves go to the biggest one with room.
        </small>
      ) : null}
    </div>
  );
}
const LINKS_KEY = 'cloudSiteLinks';
/** Tests point a cloud kind at their own pretend website (hidden setting). */
async function siteOverrides(): Promise<Record<string, string>> {
  const { settings } = (await chrome.storage.local.get('settings')) as { settings?: { testCloudSites?: Record<string, string> } };
  return settings?.testCloudSites ?? {};
}
async function cloudLinks(): Promise<Record<string, string>> {
  return ((await chrome.storage.local.get(LINKS_KEY))[LINKS_KEY] as Record<string, string> | undefined) ?? {};
}
async function linkCloud(cloud: string, slot: string): Promise<void> {
  await chrome.storage.local.set({ [LINKS_KEY]: { ...(await cloudLinks()), [cloud]: slot } });
}

/** "Which Microsoft sign-in is OneDrive 2?": asked once per cloud account, then remembered. */
function SignInChooser({ cloud, url, toast, done }: { cloud: CloudAccount; url: string; toast: (m: string) => void; done: () => void }) {
  const site = siteFor(url)!;
  const [state, setState] = useState<SiteState | null>(null);
  useEffect(() => void allSites().then((all) => setState(all[site.key] ?? { active: null, slots: [] })), [site.key]);
  if (!state) return null;
  const name = cloudName(cloud);

  const useSlot = async (slot: string | null) => {
    if (!(await allowSite(site))) return toast(`Switching sign-ins needs your OK for ${cloud.label}'s site.`);
    const id = slot ?? (await ensureCurrentSlot(site));
    if (slot && state.active !== slot) {
      const err = await switchSiteAccount(site, slot);
      if (err) return toast(err);
    }
    await linkCloud(cloud.name, id);
    done();
    void openUrl(url);
  };
  const fresh = async () => {
    if (!(await allowSite(site))) return toast(`Switching sign-ins needs your OK for ${cloud.label}'s site.`);
    const r = await addSiteAccount(site, name);
    if (r.error) return toast(r.error);
    await linkCloud(cloud.name, r.id);
    done();
    toast(`Signed ${site.label} out here so you can sign in as ${name}'s account. From now on its tile opens with that sign-in.`);
    void openUrl(url);
  };

  return (
    <div className="card stack" data-testid="signin-chooser">
      <strong>Which {site.label} sign-in is {name}?</strong>
      <small className="muted">Each cloud tile then opens with its own account, kept separate.</small>
      <div className="row wrap">
        {state.slots.length ? (
          state.slots.map((s) => (
            <button key={s.id} type="button" onClick={() => void useSlot(s.id)} data-testid="signin-pick">
              {s.name}
              {s.id === state.active ? ' (signed in now)' : ''}
            </button>
          ))
        ) : (
          <button type="button" onClick={() => void useSlot(null)} data-testid="signin-current">
            The one signed in now
          </button>
        )}
        <button type="button" className="primary" onClick={() => void fresh()} data-testid="signin-new">
          + A new sign-in for {name}
        </button>
        <button type="button" className="ghost" onClick={done}>
          Cancel
        </button>
      </div>
    </div>
  );
}
/** Mega: it has no sign-in page for apps, so you type your Mega email and password here (sent only to
 *  this PC's launcher, which stores them for rclone). */
function MegaForm({ toast, done }: { toast: (m: string) => void; done: (added: boolean) => void }) {
  const [user, setUser] = useState('');
  const [pass, setPass] = useState('');
  const [busy, setBusy] = useState(false);
  const go = async () => {
    setBusy(true);
    const error = await addMega(user, pass);
    setBusy(false);
    setPass('');
    if (error) return toast(error);
    toast('Mega added to your clouds.');
    done(true);
  };
  return (
    <div className="card stack" data-testid="mega-form">
      <strong>Add a Mega account</strong>
      <small className="muted">Mega has no sign-in page for apps, so type your Mega email and password. They stay on this PC, in rclone's settings.</small>
      <input type="email" placeholder="Mega email" autoComplete="username" value={user} onChange={(e) => setUser(e.target.value)} data-testid="mega-user" />
      <input type="password" placeholder="Mega password" autoComplete="current-password" value={pass} onChange={(e) => setPass(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && void go()} data-testid="mega-pass" />
      <div className="row">
        <button type="button" className="primary" disabled={busy || !user.trim() || !pass} onClick={() => void go()} data-testid="mega-add">
          {busy ? 'Checking with Mega…' : 'Add Mega'}
        </button>
        <button type="button" className="ghost" onClick={() => done(false)}>
          Cancel
        </button>
      </div>
    </div>
  );
}