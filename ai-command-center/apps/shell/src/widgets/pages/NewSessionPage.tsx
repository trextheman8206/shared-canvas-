'use client';

import { AppWindow, ExternalLink, ShieldAlert } from 'lucide-react';
import { useEffect, useState } from 'react';
import { effectiveCapabilities, hostOf, normalizeHttpUrl, sameSite } from '@acc/contracts';
import { useApp, type PaneIndex } from '@/core/store';
import { useBrowserLabel } from '@/features/browser';
import { openPage, openSession } from '@/features/tabs';
import { showToast } from '@/features/toast';
import { ProfileDot, ProviderIcon } from '@/entities/ProviderIcon';
import { cn } from '@/shared/lib';
import { Button, Input } from '@/shared/ui';

export function NewSessionPage({ pane }: { pane: PaneIndex }) {
  const providers = useApp((s) => s.providers);
  const profiles = useApp((s) => s.profiles);
  const spaceDefault = useApp((s) => s.spaces.find((sp) => sp.id === s.activeSpaceId)?.defaultProfileId ?? null);
  const [profileId, setProfileId] = useState('');
  const [isolated, setIsolated] = useState(false);
  const [address, setAddress] = useState('');
  const browserLabel = useBrowserLabel();

  useEffect(() => {
    setProfileId((cur) => cur || spaceDefault || profiles.find((p) => p.isDefault)?.id || profiles[0]?.id || '');
  }, [spaceDefault, profiles]);

  const enabled = providers.filter((p) => p.enabled);
  const url = normalizeHttpUrl(address);
  const matched = url ? providers.find((p) => sameSite(url, p.homeUrl)) : undefined;

  const open = (providerId: string, target?: string) =>
    void openSession({ providerId, profileId, pane, isolated, ...(target ? { url: target } : {}) });

  return (
    <div className="h-full overflow-y-auto p-8">
      <div className="mx-auto max-w-3xl">
        <h1 className="text-lg font-semibold">New session</h1>
        <p className="mt-1 text-muted">
          Pick an AI and a profile. You sign in on each site yourself, and nothing in this app sees your password.
        </p>

        <div className="mt-5 flex flex-wrap items-center gap-2">
          <span className="text-[12px] text-muted">Profile</span>
          {profiles.map((p) => (
            <button
              key={p.id}
              type="button"
              onClick={() => setProfileId(p.id)}
              aria-pressed={profileId === p.id}
              className={cn(
                'flex h-7 items-center gap-1.5 rounded-full border px-3 text-[12px]',
                profileId === p.id ? 'border-accent bg-accent/10 text-text' : 'border-border text-muted hover:text-text',
              )}
            >
              <ProfileDot color={p.color} />
              {p.name}
            </button>
          ))}
          <label className="ml-3 flex items-center gap-1.5 text-[12px] text-muted" title="Give this tab its own cookie jar instead of the profile's shared one">
            <input type="checkbox" checked={isolated} onChange={(e) => setIsolated(e.target.checked)} />
            Isolated cookies for this tab
          </label>
        </div>

        <div className="mt-5 grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-4">
          {enabled.map((p) => {
            const caps = effectiveCapabilities(p);
            return (
              <button
                key={p.id}
                type="button"
                data-testid={`new-session-${p.slug}`}
                onClick={() => open(p.id)}
                disabled={!profileId}
                className="group flex flex-col items-start gap-2 rounded-lg border border-border bg-panel p-3 text-left hover:border-border-strong hover:bg-panel-2"
              >
                <div className="flex w-full items-center gap-2">
                  <ProviderIcon provider={p} size={22} />
                  <span className="min-w-0 flex-1 truncate font-medium">{p.name}</span>
                </div>
                <span className="w-full truncate text-[11px] text-faint">{hostOf(p.homeUrl)}</span>
                <div className="flex flex-wrap gap-1">
                  {caps.embedMode === 'external' ? (
                    <span className="flex items-center gap-1 rounded bg-panel-3 px-1.5 py-0.5 text-[10px] text-muted">
                      <ExternalLink className="h-2.5 w-2.5" /> Opens outside
                    </span>
                  ) : null}
                  {caps.embedMode === 'browser' ? (
                    <span
                      className="flex items-center gap-1 rounded bg-accent/10 px-1.5 py-0.5 text-[10px] text-accent"
                      title="Its sign-in only works in a real browser, so it opens in its own window with this profile's own sign-ins."
                    >
                      <AppWindow className="h-2.5 w-2.5" /> Opens in a {browserLabel} window
                    </span>
                  ) : null}
                  {caps.authRestricted && caps.embedMode !== 'browser' ? (
                    <span
                      className="flex items-center gap-1 rounded bg-warn/10 px-1.5 py-0.5 text-[10px] text-warn"
                      title="Google may refuse sign-in inside embedded apps. If it does, the app offers a real browser window instead."
                    >
                      <ShieldAlert className="h-2.5 w-2.5" /> Google sign-in may be refused
                    </span>
                  ) : null}
                  {p.kind === 'custom' ? <span className="rounded bg-panel-3 px-1.5 py-0.5 text-[10px] text-muted">Custom</span> : null}
                </div>
              </button>
            );
          })}
        </div>

        <form
          className="mt-6 flex flex-col gap-2 rounded-lg border border-border p-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (!url) return;
            if (!matched) {
              showToast('That site isn’t a provider yet. Add it in Settings → Providers first.');
              openPage('settings', pane);
              return;
            }
            open(matched.id, url);
          }}
        >
          <span className="text-[12px] text-muted">Open any address in this profile (for example a chat link or a magic sign-in link)</span>
          <div className="flex gap-2">
            <Input value={address} onChange={(e) => setAddress(e.target.value)} placeholder="https://…" data-testid="new-session-address" />
            <Button type="submit" variant="primary" disabled={!url}>
              {matched ? `Open in ${matched.name}` : 'Open'}
            </Button>
          </div>
        </form>

        <p className="mt-4 text-[12px] text-faint">
          Need Open WebUI, an Ollama front-end or an intranet tool?{' '}
          <button type="button" className="text-accent hover:underline" onClick={() => openPage('settings', pane)}>
            Add a custom provider
          </button>
          .
        </p>
      </div>
    </div>
  );
}
