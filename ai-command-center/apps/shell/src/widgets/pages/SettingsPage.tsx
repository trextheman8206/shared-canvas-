'use client';

import { Download, FolderOpen, HardDriveDownload, RefreshCw, RotateCcw, Trash2, Upload, X } from 'lucide-react';
import { useEffect, useState, type ReactNode } from 'react';
import {
  PROFILE_COLORS,
  SHORTCUTS,
  acceleratorFromKey,
  bindingProblem,
  effectiveCapabilities,
  findConflicts,
  formatAccelerator,
  hostOf,
  normalizeHttpUrl,
  shortcutKeys,
  shortcutsUsing,
  type DataInfo,
  type DispatchMode,
  type EmbedMode,
  type Provider,
  type ShortcutDef,
  type ShortcutId,
} from '@acc/contracts';
import { setState, useApp } from '@/core/store';
import { useBrowserLabel } from '@/features/browser';
import { createProfile, deleteProfile, deleteProvider, recheckProvider, saveProvider, updateSettings } from '@/features/catalog';
import { backupNow, chooseBackupDir, clearSnapshots, exportData, importData, restoreFromBackup } from '@/features/data';
import { bindShortcut, canPassThrough, disableShortcut, resetAllShortcuts, resetShortcut, setPassthrough } from '@/features/shortcuts';
import { ProfileDot, ProviderIcon } from '@/entities/ProviderIcon';
import { api } from '@/shared/api';
import { timeAgo } from '@/shared/lib';
import { Button, IconButton, Input, Kbd, Select } from '@/shared/ui';
import { confirmAction } from '../dialogs/AppDialogs';

function Section({ title, description, children, id }: { title: string; description?: string; children: ReactNode; id?: string }) {
  return (
    <section className="scroll-mt-4 border-b border-border py-6" id={id}>
      <h2 className="text-[15px] font-semibold">{title}</h2>
      {description ? <p className="mt-1 max-w-2xl text-muted">{description}</p> : null}
      <div className="mt-3">{children}</div>
    </section>
  );
}

function ProfilesSection() {
  const profiles = useApp((s) => s.profiles);
  const [name, setName] = useState('');
  const color = PROFILE_COLORS[profiles.length % PROFILE_COLORS.length] ?? '#7aa2f7';
  return (
    <Section
      title="Profiles"
      description="Each profile has its own cookies and sign-ins, like a separate browser profile. Every AI site you open in Work is signed in separately from Personal."
    >
      <div className="flex flex-col gap-1">
        {profiles.map((p) => (
          <div key={p.id} className="flex h-9 items-center gap-2 rounded-md px-2 hover:bg-panel-2">
            <ProfileDot color={p.color} />
            <span className="flex-1">{p.name}</span>
            {p.isDefault ? <span className="text-[11px] text-faint">Default</span> : null}
            {!p.isDefault ? (
              <IconButton
                label={`Delete profile ${p.name}`}
                onClick={() =>
                  confirmAction({
                    title: `Delete profile "${p.name}"?`,
                    body: 'Its tabs close and every site in it is signed out: cookies and site data for this profile are wiped. Notes stay. This cannot be undone.',
                    confirmLabel: 'Delete profile and sign-ins',
                    danger: true,
                    onConfirm: () => deleteProfile(p.id),
                  })
                }
              >
                <Trash2 className="h-3.5 w-3.5" />
              </IconButton>
            ) : null}
          </div>
        ))}
      </div>
      <form
        className="mt-2 flex max-w-md gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          if (!name.trim()) return;
          void createProfile(name.trim(), color);
          setName('');
        }}
      >
        <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="New profile name, e.g. Client A" />
        <Button type="submit" disabled={!name.trim()}>
          Add profile
        </Button>
      </form>
    </Section>
  );
}

function PreflightBadge({ provider }: { provider: Provider }) {
  const pf = provider.lastPreflight;
  if (!pf) return <span className="text-[11px] text-faint">Not checked</span>;
  const label = pf.reachable ? `HTTP ${pf.status}${pf.challenge ? ' · bot check' : ''}` : (pf.error ?? 'unreachable');
  return (
    <span className={pf.reachable ? 'text-[11px] text-ok' : 'text-[11px] text-danger'} title={`Checked ${timeAgo(pf.checkedAt)}. Frameable by other sites: ${pf.frameable ? 'yes' : 'no'}.`}>
      {label}
    </span>
  );
}

function ProviderRow({ provider }: { provider: Provider }) {
  const caps = effectiveCapabilities(provider);
  const browserLabel = useBrowserLabel();
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(provider.name);
  const [url, setUrl] = useState(provider.homeUrl);
  const [color, setColor] = useState(provider.color);
  const base = { id: provider.id, name: provider.name, homeUrl: provider.homeUrl, color: provider.color };
  const override = (patch: { embedMode?: EmbedMode; dispatchMode?: DispatchMode }) =>
    void saveProvider({ ...base, capabilityOverride: { ...(provider.capabilityOverride ?? {}), ...patch } });

  return (
    <div className="rounded-md border border-border p-2" data-testid={`provider-row-${provider.slug}`}>
      <div className="flex items-center gap-2">
        <input
          type="checkbox"
          aria-label={`Enable ${provider.name}`}
          checked={provider.enabled}
          onChange={(e) => void saveProvider({ ...base, enabled: e.target.checked })}
        />
        <ProviderIcon provider={provider} size={18} />
        <span className="w-36 truncate font-medium">{provider.name}</span>
        <span className="min-w-0 flex-1 truncate text-[12px] text-faint">{hostOf(provider.homeUrl)}</span>
        <PreflightBadge provider={provider} />
        <Select
          aria-label="How it opens"
          value={caps.embedMode === 'iframe' ? 'native' : caps.embedMode}
          onChange={(e) => override({ embedMode: e.target.value as EmbedMode })}
          className="h-7 text-[12px]"
          title="Use a browser window for sites whose sign-in (Google, passkeys) refuses to work inside the app"
          data-testid="provider-embed-mode"
        >
          <option value="native">In the app</option>
          <option value="browser">In a {browserLabel} window</option>
          <option value="external">Outside (launcher)</option>
        </Select>
        <Select
          aria-label="Prompt paste mode"
          value={caps.dispatchMode}
          onChange={(e) => override({ dispatchMode: e.target.value as DispatchMode })}
          className="h-7 text-[12px]"
          title="How the composer puts prompts into this site"
        >
          <option value="paste">Paste</option>
          <option value="insertText">Type in</option>
          <option value="disabled">Don’t paste</option>
        </Select>
        <IconButton label="Re-check" onClick={() => void recheckProvider(provider.id)}>
          <RefreshCw className="h-3.5 w-3.5" />
        </IconButton>
        {provider.kind === 'custom' ? (
          <>
            <Button size="sm" variant="ghost" onClick={() => setEditing((v) => !v)}>
              Edit
            </Button>
            <IconButton
              label={`Delete ${provider.name}`}
              onClick={() =>
                confirmAction({
                  title: `Delete provider "${provider.name}"?`,
                  body: 'Its open tabs and pinned chats are removed. Sign-ins in your profiles stay until you delete the profile.',
                  confirmLabel: 'Delete provider',
                  danger: true,
                  onConfirm: () => deleteProvider(provider.id),
                })
              }
            >
              <Trash2 className="h-3.5 w-3.5" />
            </IconButton>
          </>
        ) : null}
      </div>
      {caps.authRestricted ? (
        <p className="mt-1 pl-6 text-[11px] text-warn">Google may refuse sign-in inside the app. If it does, use another sign-in method or the system browser.</p>
      ) : null}
      {editing ? (
        <form
          className="mt-2 flex gap-2 pl-6"
          onSubmit={(e) => {
            e.preventDefault();
            void saveProvider({ id: provider.id, name, homeUrl: url, color }).then((p) => p && setEditing(false));
          }}
        >
          <Input value={name} onChange={(e) => setName(e.target.value)} className="w-40" />
          <Input value={url} onChange={(e) => setUrl(e.target.value)} />
          <input type="color" value={color} onChange={(e) => setColor(e.target.value)} className="h-8 w-10 rounded bg-transparent" aria-label="Color" />
          <Button type="submit" variant="primary" disabled={!normalizeHttpUrl(url)}>
            Save
          </Button>
        </form>
      ) : null}
    </div>
  );
}

function ProvidersSection() {
  const providers = useApp((s) => s.providers);
  const [name, setName] = useState('');
  const [url, setUrl] = useState('');
  const [color, setColor] = useState('#7dcfff');
  const valid = name.trim() && normalizeHttpUrl(url);
  return (
    <Section
      title="Providers"
      description="Built-in AI sites plus your own: self-hosted Open WebUI, Ollama front-ends or intranet tools. New addresses are checked once (reachable? can it load here?) with a cookie-less request."
    >
      <div className="flex flex-col gap-1.5">
        {providers.map((p) => (
          <ProviderRow key={p.id} provider={p} />
        ))}
      </div>
      <form
        className="mt-3 flex max-w-3xl gap-2"
        data-testid="add-provider-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (!valid) return;
          void saveProvider({ name: name.trim(), homeUrl: url, color }).then((p) => {
            if (p) {
              setName('');
              setUrl('');
            }
          });
        }}
      >
        <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Name, e.g. Open WebUI" className="w-48" data-testid="provider-name" />
        <Input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="http://localhost:3000" data-testid="provider-url" />
        <input type="color" value={color} onChange={(e) => setColor(e.target.value)} className="h-8 w-10 rounded bg-transparent" aria-label="Color" />
        <Button type="submit" variant="primary" disabled={!valid} data-testid="provider-add">
          Add provider
        </Button>
      </form>
    </Section>
  );
}

function NumberField({ label, value, onCommit, min, max, suffix }: { label: string; value: number; onCommit: (v: number) => void; min: number; max: number; suffix: string }) {
  const [text, setText] = useState(String(value));
  return (
    <label className="flex items-center gap-2">
      <span className="w-56 text-muted">{label}</span>
      <Input
        type="number"
        min={min}
        max={max}
        value={text}
        onChange={(e) => setText(e.target.value)}
        onBlur={() => {
          const n = Number(text);
          if (Number.isFinite(n) && n >= min && n <= max) onCommit(Math.round(n));
          else setText(String(value));
        }}
        className="w-28"
      />
      <span className="text-faint">{suffix}</span>
    </label>
  );
}

function MemorySection() {
  const h = useApp((s) => s.settings.hibernation);
  const memory = useApp((s) => s.memory);
  return (
    <Section
      title="Memory guard"
      description={`Background tabs hibernate to free memory: the page is closed, and its address, title and a snapshot are kept. Waking a tab reloads it, and chat sites reopen at your latest message. Right now: ${memory.liveViews} live views, about ${memory.usedMB} MB.`}
    >
      <div className="flex flex-col gap-2">
        <label className="flex items-center gap-2">
          <span className="w-56 text-muted">Hibernate idle background tabs</span>
          <input
            type="checkbox"
            checked={h.idleMinutes !== null}
            onChange={(e) => void updateSettings({ hibernation: { idleMinutes: e.target.checked ? 15 : null } })}
          />
        </label>
        {h.idleMinutes !== null ? (
          <NumberField
            key={`idle-${h.idleMinutes}`}
            label="…after this long in the background"
            value={h.idleMinutes}
            min={1}
            max={1440}
            suffix="minutes"
            onCommit={(v) => void updateSettings({ hibernation: { idleMinutes: v } })}
          />
        ) : null}
        <NumberField
          key={`max-${h.maxLiveViews}`}
          label="Keep at most this many live tabs"
          value={h.maxLiveViews}
          min={1}
          max={32}
          suffix="tabs"
          onCommit={(v) => void updateSettings({ hibernation: { maxLiveViews: v } })}
        />
        <NumberField
          key={`budget-${h.memoryBudgetMB}`}
          label="Memory budget for AI tabs"
          value={h.memoryBudgetMB}
          min={256}
          max={65536}
          suffix="MB"
          onCommit={(v) => void updateSettings({ hibernation: { memoryBudgetMB: v } })}
        />
        <label className="flex items-center gap-2">
          <span className="w-56 text-muted">Keep snapshots of hibernated tabs</span>
          <input type="checkbox" checked={h.snapshots} onChange={(e) => void updateSettings({ hibernation: { snapshots: e.target.checked } })} />
          <span className="text-[12px] text-faint">Snapshots show on-screen chat content and stay on this computer.</span>
        </label>
      </div>
    </Section>
  );
}

function PrivacySection() {
  const settings = useApp((s) => s.settings);
  return (
    <Section title="Privacy & compatibility">
      <div className="flex flex-col gap-2">
        <label className="flex items-center gap-2">
          <span className="w-56 text-muted">User agent</span>
          <Select value={settings.userAgent} onChange={(e) => void updateSettings({ userAgent: e.target.value as 'chromium' | 'electron-default' })}>
            <option value="chromium">Chromium (recommended)</option>
            <option value="electron-default">Electron default</option>
          </Select>
          <span className="text-[12px] text-faint">Takes effect after restart.</span>
        </label>
        <label className="flex items-center gap-2">
          <span className="w-56 text-muted">Restore clipboard after pasting a prompt</span>
          <input
            type="checkbox"
            checked={settings.dispatch.restoreClipboard}
            onChange={(e) => void updateSettings({ dispatch: { restoreClipboard: e.target.checked } })}
          />
        </label>
        <p className="max-w-2xl text-[12px] leading-relaxed text-faint">
          No telemetry: this app sends nothing about you anywhere. Your notes, prompts and layout stay in a local database. AI sites you open run their
          own analytics as they would in any browser. The app never reads chat transcripts, never sees your passwords and never sends a prompt for you.
          Provider names and icons are shown only to identify them; this app isn&apos;t affiliated with any provider.
        </p>
      </div>
    </Section>
  );
}

function formatBytes(n: number): string {
  if (n < 1024 * 1024) return `${Math.max(1, Math.round(n / 1024))} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

function DataSection() {
  const backup = useApp((s) => s.settings.backup);
  const [info, setInfo] = useState<DataInfo | null>(null);
  const refresh = () => void api('data.info').then(setInfo).catch(() => undefined);
  useEffect(refresh, []);
  return (
    <Section
      title="Your data"
      description="Everything stays on this computer. Exports and backups contain your workspace, notes, clips and prompts. They never contain sign-ins or cookies: those stay with each AI site."
    >
      <div className="flex flex-col gap-4">
        <div className="flex flex-wrap items-center gap-2">
          <span className="w-56 text-muted">Export</span>
          <Button onClick={() => void exportData('json')} data-testid="export-json">
            <Download className="h-3.5 w-3.5" /> Everything as JSON…
          </Button>
          <Button onClick={() => void exportData('markdown')} data-testid="export-markdown">
            <Download className="h-3.5 w-3.5" /> Notes, clips &amp; prompts as Markdown…
          </Button>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className="w-56 text-muted">Import</span>
          <Button onClick={() => void importData()} data-testid="import-json">
            <Upload className="h-3.5 w-3.5" /> Import a JSON export…
          </Button>
          <span className="text-[12px] text-faint">Merges by item; where both have an item, the newer copy wins.</span>
        </div>
        <div className="flex flex-col gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="w-56 text-muted">Backup folder</span>
            <span className="max-w-md truncate font-mono text-[12px]" title={backup.dir ?? ''} data-testid="backup-dir">
              {backup.dir ?? 'Not chosen yet'}
            </span>
            <Button size="sm" onClick={() => void chooseBackupDir()}>
              <FolderOpen className="h-3.5 w-3.5" /> Choose…
            </Button>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span className="w-56 text-muted">Back up the database</span>
            <Button onClick={() => void backupNow().then(refresh)} data-testid="backup-now">
              <HardDriveDownload className="h-3.5 w-3.5" /> Back up now
            </Button>
            <span className="text-[12px] text-faint" data-testid="last-backup">
              Last backup: {backup.lastBackupAt ? new Date(backup.lastBackupAt).toLocaleString() : 'never'}
            </span>
          </div>
          <label className="flex items-center gap-2">
            <span className="w-56 text-muted">Back up automatically every day</span>
            <input type="checkbox" checked={backup.auto} onChange={(e) => void updateSettings({ backup: { auto: e.target.checked } })} />
            <span className="text-[12px] text-faint">{backup.dir ? 'While the app runs.' : 'Once you choose a folder.'}</span>
          </label>
          <NumberField
            key={`keep-${backup.keepDaily}`}
            label="Keep daily backups for"
            value={backup.keepDaily}
            min={1}
            max={365}
            suffix="days (the newest copy of each day)"
            onCommit={(v) => void updateSettings({ backup: { keepDaily: v } })}
          />
          <div className="flex flex-wrap items-center gap-2">
            <span className="w-56 text-muted">Restore</span>
            <Button variant="danger" onClick={() => void restoreFromBackup()} data-testid="restore-backup">
              <RotateCcw className="h-3.5 w-3.5" /> Restore from a backup…
            </Button>
            <span className="text-[12px] text-faint">Shows what&apos;s in the backup and asks before replacing anything.</span>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className="w-56 text-muted">On this computer</span>
          <span className="text-[12px] text-muted">
            Database {info ? formatBytes(info.dbBytes) : '…'} · Snapshots {info ? formatBytes(info.snapshotsBytes) : '…'}
          </span>
          <Button size="sm" variant="ghost" onClick={() => void clearSnapshots().then(refresh)} data-testid="clear-snapshots">
            Clear snapshots
          </Button>
        </div>
        {info ? <p className="select-text font-mono text-[11px] text-faint">{info.userData}</p> : null}
      </div>
    </Section>
  );
}

const PRESS_KEYS = 'Press the new keys… (Esc cancels)';

function ShortcutRow({ def }: { def: ShortcutDef }) {
  const platform = useApp((s) => s.platform);
  const overrides = useApp((s) => s.settings.shortcuts.overrides);
  const toPage = useApp((s) => s.settings.shortcuts.passthrough.includes(def.id));
  const [recording, setRecording] = useState(false);
  const [pending, setPending] = useState<{ accel: string; owners: ShortcutId[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const keys = shortcutKeys(def.id, platform, overrides);
  const custom = overrides[def.id] !== undefined;

  const stop = () => {
    setRecording(false);
    setState({ recordingShortcut: false });
  };
  const start = () => {
    setError(null);
    setPending(null);
    setRecording(true);
    setState({ recordingShortcut: true });
  };
  const onKey = (e: React.KeyboardEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (e.key === 'Escape') return stop();
    const accel = acceleratorFromKey({ code: e.code, ctrl: e.ctrlKey, shift: e.shiftKey, alt: e.altKey, meta: e.metaKey }, platform);
    if (!accel) return; // a modifier on its own: keep listening
    const problem = bindingProblem(accel, platform);
    if (problem) {
      setError(problem);
      return;
    }
    stop();
    const owners = shortcutsUsing(accel, platform, overrides, def.id);
    if (owners.length) setPending({ accel, owners });
    else void bindShortcut(def.id, accel);
  };
  const labelOf = (id: ShortcutId) => SHORTCUTS.find((s) => s.id === id)?.label ?? id;

  return (
    <div className="border-b border-border/50 py-1.5" data-testid={`shortcut-${def.id}`}>
      <div className="flex items-center gap-2">
        <span className="min-w-0 flex-1 truncate text-muted">{def.label}</span>
        {recording ? (
          <button
            type="button"
            autoFocus
            onKeyDown={onKey}
            onBlur={stop}
            className="h-7 rounded-md border border-accent bg-accent/10 px-2 text-[12px] text-accent outline-none"
            data-testid="shortcut-recorder"
          >
            {PRESS_KEYS}
          </button>
        ) : (
          <>
            {keys.length ? (
              keys.map((k) => (
                <Kbd key={k} className="text-[11px]">
                  {formatAccelerator(k, platform)}
                </Kbd>
              ))
            ) : (
              <span className="text-[11px] text-faint">Off</span>
            )}
            {custom ? <span className="text-[10px] text-accent">custom</span> : null}
            <Button size="sm" variant="ghost" onClick={start} data-testid="shortcut-change">
              Change
            </Button>
            {keys.length ? (
              <IconButton label={`Turn off "${def.label}"`} className="h-6 w-6" onClick={() => void disableShortcut(def.id)}>
                <X className="h-3 w-3" />
              </IconButton>
            ) : null}
            {custom ? (
              <IconButton label="Back to the default" className="h-6 w-6" onClick={() => void resetShortcut(def.id)} data-testid="shortcut-reset">
                <RotateCcw className="h-3 w-3" />
              </IconButton>
            ) : null}
          </>
        )}
        {def.scope === 'global' && canPassThrough(def.id) ? (
          <label className="flex w-32 shrink-0 items-center justify-end gap-1.5 text-[11px] text-faint" title="While an AI page has focus, give this key to the page instead">
            <input type="checkbox" checked={toPage} onChange={(e) => void setPassthrough(def.id, e.target.checked)} />
            AI pages get it
          </label>
        ) : (
          <span className="w-32 shrink-0 text-right text-[11px] text-faint">{def.scope === 'composer' ? 'In the composer' : 'Always the app’s'}</span>
        )}
      </div>
      {error ? <p className="mt-1 text-[12px] text-danger">{error}</p> : null}
      {pending ? (
        <div className="mt-1 flex flex-wrap items-center gap-2 rounded-md bg-warn/10 px-2 py-1 text-[12px] text-warn" data-testid="shortcut-conflict">
          <span>
            {formatAccelerator(pending.accel, platform)} is used by “{pending.owners.map(labelOf).join('”, “')}”.
          </span>
          <Button
            size="sm"
            onClick={() => {
              void bindShortcut(def.id, pending.accel);
              setPending(null);
            }}
            data-testid="shortcut-take"
          >
            Use it here instead
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setPending(null)}>
            Cancel
          </Button>
        </div>
      ) : null}
    </div>
  );
}

function ShortcutsSection() {
  const platform = useApp((s) => s.platform);
  const overrides = useApp((s) => s.settings.shortcuts.overrides);
  const conflicts = findConflicts(platform, overrides);
  return (
    <Section
      id="settings-shortcuts"
      title="Keyboard shortcuts"
      description="These work even while an AI page has focus; every other key goes to the page. If a site needs one of these keys itself (many use Ctrl+K), tick “AI pages get it”. The always-on palette key stays with the app."
    >
      {conflicts.length ? (
        <p className="mb-2 text-[12px] text-warn">
          {conflicts.length} key(s) are bound twice; the first match wins. Change one of them to fix it.
        </p>
      ) : null}
      <div className="max-w-3xl">
        {SHORTCUTS.map((s) => (
          <ShortcutRow key={s.id} def={s} />
        ))}
      </div>
      <Button className="mt-3" variant="ghost" onClick={() => void resetAllShortcuts()} data-testid="shortcuts-reset-all">
        <RotateCcw className="h-3.5 w-3.5" /> Reset all shortcuts
      </Button>
    </Section>
  );
}

export function SettingsPage() {
  return (
    <div className="h-full overflow-y-auto px-8 pb-10">
      <div className="mx-auto max-w-4xl">
        <ProfilesSection />
        <ProvidersSection />
        <MemorySection />
        <PrivacySection />
        <DataSection />
        <ShortcutsSection />
      </div>
    </div>
  );
}
