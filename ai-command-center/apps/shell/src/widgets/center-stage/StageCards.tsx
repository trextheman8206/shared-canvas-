'use client';

import { Copy, Globe, Moon, PlugZap, RefreshCw, ShieldAlert, SquareArrowOutUpRight, TriangleAlert } from 'lucide-react';
import { useShallow } from 'zustand/react/shallow';
import { chatKey, describeLoadError, hostOf, type Provider, type StageState, type Tab } from '@acc/contracts';
import { profileById, setState, useApp } from '@/core/store';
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
    case 'auth-blocked':
      icon = <ShieldAlert className="h-5 w-5 text-warn" />;
      title = 'Sign-in was refused inside the app';
      body =
        "The sign-in provider rejected this embedded browser. We don't work around that. Try another sign-in method (email, Microsoft, Apple, passkey), or use your system browser.";
      actions = (
        <>
          <Button variant="primary" onClick={() => void host().resolveAuthBlock(tab.id).catch(toastError)}>
            Try another sign-in method
          </Button>
          <Button onClick={openSystem}>
            <Globe className="h-4 w-4" /> Open in system browser
          </Button>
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
