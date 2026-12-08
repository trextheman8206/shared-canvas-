'use client';

import { RefreshCw, Trash2 } from 'lucide-react';
import { useState, type ReactNode } from 'react';
import {
  PROFILE_COLORS,
  SHORTCUTS,
  effectiveCapabilities,
  formatShortcut,
  hostOf,
  normalizeHttpUrl,
  type DispatchMode,
  type EmbedMode,
  type Provider,
} from '@acc/contracts';
import { useApp } from '@/core/store';
import { createProfile, deleteProfile, deleteProvider, recheckProvider, saveProvider, updateSettings } from '@/features/catalog';
import { ProfileDot, ProviderIcon } from '@/entities/ProviderIcon';
import { timeAgo } from '@/shared/lib';
import { Button, IconButton, Input, Select } from '@/shared/ui';
import { confirmAction } from '../dialogs/AppDialogs';

function Section({ title, description, children }: { title: string; description?: string; children: ReactNode }) {
  return (
    <section className="border-b border-border py-6">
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
          value={caps.embedMode === 'external' ? 'external' : 'native'}
          onChange={(e) => override({ embedMode: e.target.value as EmbedMode })}
          className="h-7 text-[12px]"
        >
          <option value="native">In the app</option>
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

function ShortcutsSection() {
  const platform = useApp((s) => s.platform);
  return (
    <Section title="Keyboard shortcuts" description="These work even while an AI page has focus. Every other key goes to the page.">
      <div className="grid max-w-3xl grid-cols-2 gap-x-8 gap-y-1">
        {SHORTCUTS.map((s) => (
          <div key={s.id} className="flex items-center justify-between border-b border-border/50 py-1">
            <span className="text-muted">{s.label}</span>
            <kbd className="rounded border border-border bg-panel-2 px-1.5 py-px font-mono text-[11px]">{formatShortcut(s.id, platform)}</kbd>
          </div>
        ))}
      </div>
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
        <ShortcutsSection />
      </div>
    </div>
  );
}
