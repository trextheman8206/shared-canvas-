'use client';

import { AppWindow, Copy, Globe, Moon, PlugZap, RefreshCw, ShieldAlert, SquareArrowOutUpRight, TriangleAlert } from 'lucide-react';
import { useShallow } from 'zustand/react/shallow';
import { chatKey, describeLoadError, hostOf, type Provider, type StageState, type Tab } from '@acc/contracts';
import { profileById, setState, useApp } from '@/core/store';
import { openInBrowser, switchToBrowser, useBrowserLabel, switchToApp } from '@/features/browser';
import { notesForChatKey } from '@/features/notes';
import { wakeIfNeeded } from '@/features/tabs';
import { showToast, toastError } from '@/features/toast';
import { ProviderIcon } from '@/entities/ProviderIcon';
import { api } from '@/shared/api';
import { host } from '@/shared/host';
import { firstLine } from '@/shared/lib';
import { Button } from '@/shared/ui';

export function HibernatedCard({ tabId, snapshotUrl }: { tabId: string; snapshotUrl: string | null }) {
  return (
    <div className="absolute inset-0" data-testid="hibernated-card">
      {snapshotUrl ? <img src={snapshotUrl} alt="" className="h-full w-full object-cover object-left-top opacity-30" /> : null}
      <div className="absolute inset-0 flex items-center justify-center">
        <button
          type="button"
          onClick={() => wakeIfNeeded(tabId)}
          className="flex items-center gap-2 rounded-full border border-border-strong bg-panel-2 px-4 py-2 shadow-lg hover:bg-panel-3"
          data-testid="wake-button"
        >
          <Moon className="h-4 w-4 text-accent" />
          Hibernated to save memory. Click to wake.
        </button>
      </div>
    </div>
  );
}

type FallbackStage = Exclude<StageState, { kind: 'live' } | { kind: 'loading' } | { kind: 'hibernated' }>;

function copy(text: string): void {
  void api('clipboard.writeText', { text })
    .then(() => showToast('Copied.', 'ok'))
    .catch(toastError);
}

/** The Fallback Engine's launcher card: shown instead of a broken or blank view. */
export function FallbackCard({ stage, tab, provider }: { stage: FallbackStage; tab: Tab; provider: Provider }) {
  const notes = useApp(useShallow((s) => notesForChatKey(s, chatKey(tab.url))));
  const recent = useApp(useShallow((s) => s.history.slice(0, 3)));
  const profile = profileById(tab.profileId);
  const hasBrowser = useApp((s) => s.browser !== null);
  const label = useBrowserLabel();
  const openSystem = () => void host().openExternal(tab.url).catch(toastError);
  const popout = () => void host().openManagedWindow(tab.id).catch(toastError);

  let icon = <TriangleAlert className="h-5 w-5 text-warn" />;
  let title = '';
  let body = '';
  let actions = null;

  switch (stage.kind) {
    case 'external':
      icon = <SquareArrowOutUpRight className="h-5 w-5 text-accent" />;
      title = `${provider.name} opens outside the app`;
      body =
        stage.reason === 'not-frameable'
          ? `${hostOf(tab.url)} doesn't allow being embedded here.`
          : `${provider.name} is set to open in its own window. You can change that in Settings → Providers.`;
      actions = (
        <>
          <Button variant="primary" onClick={openSystem}>
            <Globe className="h-4 w-4" /> Open in system browser
          </Button>
          <Button onClick={popout}>Open managed window</Button>
        </>
      );
      break;
    case 'browser':
      icon = <AppWindow className="h-5 w-5 text-accent" />;
      title = hasBrowser ? `${provider.name} runs in its own ${label} window` : `${provider.name} needs Chrome or Edge`;
      body = hasBrowser
        ? `${provider.name}'s sign-in doesn't work inside apps like this one, so it opens in a real ${label} window with its own sign-ins for the ${profile?.name ?? 'current'} profile. Passkeys, Windows Hello and "use your phone" work there like in normal ${label}. Prompts you send from the composer are copied for you to paste there.`
        : `${provider.name}'s sign-in doesn't work inside apps like this one. Install Chrome or Edge to give it its own browser window, or open it in your system browser.`;
      actions = (
        <>
          {hasBrowser ? (
            <Button variant="primary" onClick={() => void openInBrowser(tab.id)} data-testid="browser-open">
              <AppWindow className="h-4 w-4" /> Open {provider.name} in {label}
            </Button>
          ) : (
            <Button variant="primary" onClick={openSystem}>
              <Globe className="h-4 w-4" /> Open in system browser
            </Button>
          )}
          <Button onClick={() => void switchToApp(provider.id)} data-testid="browser-use-app">
            Try it inside the app instead
          </Button>
        </>
      );
      break;
    case 'auth-blocked':
      icon = <ShieldAlert className="h-5 w-5 text-warn" />;
      title = 'Sign-in was refused inside the app';
      body = `This sign-in (usually Google) doesn't allow apps built on an embedded browser, and the app doesn't disguise itself to get around that. It works in a real ${label} window, where passkeys and Windows Hello work too. Or go back and sign in with your email address instead.`;
      actions = (
        <>
          {hasBrowser ? (
            <Button variant="primary" onClick={() => void switchToBrowser(provider.id, tab.id)} data-testid="auth-use-browser">
              <AppWindow className="h-4 w-4" /> Use {provider.name} in {label}
            </Button>
          ) : (
            <Button variant="primary" onClick={openSystem}>
              <Globe className="h-4 w-4" /> Open in system browser
            </Button>
          )}
          <Button onClick={() => void host().resolveAuthBlock(tab.id).catch(toastError)}>Sign in another way</Button>
        </>
      );
      break;
    case 'load-failed':
      icon = stage.isLoopback ? <PlugZap className="h-5 w-5 text-warn" /> : <TriangleAlert className="h-5 w-5 text-warn" />;
      title = `Can't reach ${hostOf(stage.url)}`;
      body = stage.isLoopback
        ? `${describeLoadError(stage.code, stage.description)} Is the local AI server running?${
            stage.retryInMs ? ` Retrying automatically in ${Math.round(stage.retryInMs / 1000)}s.` : ''
          }`
        : describeLoadError(stage.code, stage.description);
      actions = (
        <>
          <Button variant="primary" onClick={() => host().history(tab.id, 'reload')}>
            <RefreshCw className="h-4 w-4" /> Retry now
          </Button>
          <Button onClick={openSystem}>
            <Globe className="h-4 w-4" /> Open in system browser
          </Button>
        </>
      );
      break;
    case 'crashed':
      title = 'This page stopped working';
      body = `The page's process ended (${stage.reason}). Your chat is safe on ${provider.name}'s side; reload to continue.`;
      actions = (
        <Button variant="primary" onClick={() => wakeIfNeeded(tab.id)}>
          <RefreshCw className="h-4 w-4" /> Reload
        </Button>
      );
      break;
  }

  return (
    <div className="absolute inset-0 flex items-start justify-center overflow-auto p-10">
      <div className="w-full max-w-xl rounded-xl border border-border bg-panel p-5 shadow-xl" data-testid="fallback-card" data-kind={stage.kind}>
        <div className="mb-3 flex items-center gap-2 text-muted">
          <ProviderIcon provider={provider} faviconUrl={tab.faviconUrl} />
          <span>
            {provider.name} — {profile?.name}
          </span>
        </div>
        <div className="flex items-start gap-3">
          {icon}
          <div className="min-w-0 flex-1">
            <h2 className="text-[15px] font-semibold">{title}</h2>
            <p className="mt-1 leading-relaxed text-muted">{body}</p>
            <div className="mt-4 flex flex-wrap gap-2">{actions}</div>
          </div>
        </div>
        <div className="mt-5 grid grid-cols-2 gap-4 border-t border-border pt-4">
          <div>
            <h3 className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-faint">Notes for this chat ({notes.length})</h3>
            {notes.slice(0, 3).map((n) => (
              <button
                key={n.id}
                type="button"
                className="block w-full truncate rounded px-1 py-0.5 text-left text-muted hover:bg-panel-2 hover:text-text"
                onClick={() => setState({ drawer: { open: true, tab: 'notes' }, notesScope: 'chat', selectedNoteId: n.id })}
              >
                {n.title || 'Untitled'}
              </button>
            ))}
            {notes.length === 0 ? <p className="text-[12px] text-faint">None yet.</p> : null}
          </div>
          <div>
            <h3 className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-faint">Recent prompts</h3>
            {recent.map((h) => (
              <button
                key={h.id}
                type="button"
                className="flex w-full items-center gap-1.5 rounded px-1 py-0.5 text-left text-muted hover:bg-panel-2 hover:text-text"
                onClick={() => copy(h.body)}
                title="Copy"
              >
                <Copy className="h-3 w-3 shrink-0" />
                <span className="truncate">{firstLine(h.body, 60)}</span>
              </button>
            ))}
            {recent.length === 0 ? <p className="text-[12px] text-faint">None yet.</p> : null}
          </div>
        </div>
      </div>
    </div>
  );
}
