import { Cloud, FolderOpen, HardDrive, Plus, RefreshCw, Trash2 } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { update, type Settings } from '../shared/db';
import { addCloud, CLOUD_KINDS, cloudSearch, cloudStatus, mountCloud, openCloudDrive, openCloudFile, removeCloud, size, unmountCloud, type CloudHit, type CloudStatus } from '../shared/cloud';
import { useStore } from '../ui/hooks';

/** Settings → Cloud pool: your cloud accounts (biggest first), the drive, and where downloads go. */
export function CloudPanel({ toast }: { toast: (m: string) => void }) {
  const settings = useStore('settings');
  const [status, setStatus] = useState<CloudStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const waiting = useRef<number | null>(null);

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
    return () => {
      if (waiting.current) clearInterval(waiting.current);
    };
  }, []);

  const add = async (kind: string, label: string) => {
    setBusy(true);
    const r = await addCloud(kind);
    setBusy(false);
    if ('error' in r) return toast(r.error);
    await chrome.tabs.create({ url: r.url });
    toast(`Sign in to the ${label} account you want to add in the new tab. It shows up here when you're done.`);
    // Watch for it for a few minutes.
    const before = status?.accounts.length ?? 0;
    let tries = 0;
    if (waiting.current) clearInterval(waiting.current);
    waiting.current = window.setInterval(() => {
      tries++;
      void refresh().then((s) => {
        if ((!('error' in s) && s.accounts.length > before) || tries > 60) {
          clearInterval(waiting.current!);
          waiting.current = null;
          if (!('error' in s) && s.accounts.length > before) {
            toast(`${label} added to your cloud pool.`);
            // You asked for downloads to go to the clouds: on with your first account (switch off below).
            if (before === 0) void update('settings', (x): Settings => ({ ...x, cloudDownloads: true }));
          }
        }
      });
    }, 3000);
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
              {a.label} <small className="muted">{a.path ? '' : a.name}</small>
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
