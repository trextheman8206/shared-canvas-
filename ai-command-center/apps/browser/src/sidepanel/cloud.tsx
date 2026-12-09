import { Cloud, FolderOpen, HardDrive, Plus, RefreshCw, Trash2 } from 'lucide-react';
import { useEffect, useState } from 'react';
import { update, type Settings } from '../shared/db';
import { openUrl } from '../shared/actions';
import { addCloudAccount, cachedCloudStatus, CLOUD_KINDS, CLOUD_SITES, cloudName, cloudSearch, cloudStatus, mountCloud, openCloudDrive, openCloudFile, removeCloud, size, unmountCloud, type CloudAccount, type CloudHit, type CloudStatus } from '../shared/cloud';
import { useStore } from '../ui/hooks';

/** Settings → Cloud pool: your cloud accounts (biggest first), the drive, and where downloads go. */
export function CloudPanel({ toast }: { toast: (m: string) => void }) {
  const settings = useStore('settings');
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
          <button key={kind} type="button" disabled={busy || !status.rclone} onClick={() => void add(kind, label)} data-testid={`cloud-add-${kind}`}>
            <Plus size={13} /> {label}
          </button>
        ))}
        <button type="button" className="ghost" title="Check again" onClick={() => void refresh()}>
          <RefreshCw size={13} />
        </button>
      </div>
      <p className="hint">To add a second account of the same kind, sign out of the first one on that site's sign-in page (or use "Use another account").</p>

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
  useEffect(() => {
    void cachedCloudStatus().then((s) => s && setStatus((cur) => cur ?? s));
    void cloudStatus().then((s) => !('error' in s) && setStatus(s));
  }, []);
  if (!status) return <small className="muted">Checking your clouds…</small>;

  const open = (a: CloudAccount) => {
    if (a.path) void openCloudFile({ account: a.name, label: a.label, path: '', size: 0, modified: '' }).then((e) => e && toast(e));
    else if (CLOUD_SITES[a.kind]) void openUrl(CLOUD_SITES[a.kind]!, true);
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
      {adding ? (
        <div className="row wrap card">
          {CLOUD_KINDS.map(([kind, label]) => (
            <button
              key={kind}
              type="button"
              disabled={busy}
              onClick={() => {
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