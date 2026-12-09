'use client';

import { AppWindow, Globe, Moon, Pin, SquareArrowOutUpRight, TriangleAlert, X } from 'lucide-react';
import { useRef, type CSSProperties } from 'react';
import { deriveStageState, resolveEmbedMode, type ID } from '@acc/contracts';
import { EMPTY_RUNTIME, SLOT_OF, getState, setState, useApp, type InternalPage, type PaneIndex } from '@/core/store';
import { openInBrowser, useBrowserLabel } from '@/features/browser';
import { pushOverlay } from '@/features/overlay';
import { activateTab, hibernateTab, setSplitRatio, toggleKeepAlive, toggleSplit } from '@/features/tabs';
import { toastError } from '@/features/toast';
import { ProviderIcon } from '@/entities/ProviderIcon';
import { host } from '@/shared/host';
import { cn } from '@/shared/lib';
import { IconButton, Spinner } from '@/shared/ui';
import { NewSessionPage } from '../pages/NewSessionPage';
import { NotesPage } from '../pages/NotesPage';
import { PromptsPage } from '../pages/PromptsPage';
import { SettingsPage } from '../pages/SettingsPage';
import { FallbackCard, HibernatedCard } from './StageCards';
import { ViewSlot } from './ViewSlot';

const DRAG_TYPE = 'application/x-acc-tab';
const PAGE_TITLES: Record<InternalPage, string> = {
  'new-session': 'New session',
  prompts: 'Prompt library',
  notes: 'Notes',
  settings: 'Settings',
};

function dropTabHandlers(index: PaneIndex) {
  return {
    onDragOver: (e: React.DragEvent) => {
      if (e.dataTransfer.types.includes(DRAG_TYPE)) e.preventDefault();
    },
    onDrop: (e: React.DragEvent) => {
      const id = e.dataTransfer.getData(DRAG_TYPE);
      if (id) activateTab(id, index);
    },
  };
}

function PaneHeader({ tabId, index }: { tabId: ID; index: PaneIndex }) {
  const tab = useApp((s) => s.tabs[tabId]);
  const rt = useApp((s) => s.runtime[tabId] ?? EMPTY_RUNTIME);
  const provider = useApp((s) => s.providers.find((p) => p.id === tab?.providerId));
  const profile = useApp((s) => s.profiles.find((p) => p.id === tab?.profileId));
  const split = useApp((s) => s.split.enabled);
  const focused = useApp((s) => s.focusedPane === index);
  const hasBrowser = useApp((s) => s.browser !== null);
  const browserLabel = useBrowserLabel();
  if (!tab) return null;
  return (
    <div
      className="flex h-8 shrink-0 items-center gap-2 border-b border-border bg-panel px-2"
      style={split && focused ? { boxShadow: `inset 0 -2px 0 ${provider?.color ?? 'var(--color-accent)'}` } : undefined}
      data-testid={`pane-header-${index}`}
      {...dropTabHandlers(index)}
    >
      <ProviderIcon provider={provider} faviconUrl={tab.faviconUrl} size={14} />
      <span className="min-w-0 truncate text-[12px]">{tab.title || provider?.name}</span>
      <span className="shrink-0 text-[11px] text-faint">{profile?.name}</span>
      {rt.loading ? <Spinner /> : null}
      {rt.unresponsive ? (
        <span className="flex items-center gap-1 text-[11px] text-warn">
          <TriangleAlert className="h-3 w-3" /> Not responding
          <button type="button" className="underline" onClick={() => host().history(tabId, 'reload')}>
            Reload
          </button>
        </span>
      ) : null}
      <div className="flex-1" />
      {rt.memoryMB ? <span className="text-[10px] text-faint">{rt.memoryMB} MB</span> : null}
      <IconButton
        label={tab.keepAlive ? 'Allow hibernation' : 'Keep awake (never hibernate)'}
        active={tab.keepAlive}
        className="h-6 w-6"
        onClick={() => void toggleKeepAlive(tabId)}
      >
        <Pin className="h-3.5 w-3.5" />
      </IconButton>
      <IconButton label="Hibernate tab" className="h-6 w-6" onClick={() => void hibernateTab(tabId)}>
        <Moon className="h-3.5 w-3.5" />
      </IconButton>
      {hasBrowser ? (
        <IconButton
          label={`Open in its own ${browserLabel} window (for sign-ins and passkeys that won't work here)`}
          className="h-6 w-6"
          onClick={() => void openInBrowser(tabId)}
          data-testid={`pane-browser-${index}`}
        >
          <AppWindow className="h-3.5 w-3.5" />
        </IconButton>
      ) : null}
      <IconButton label="Pop out into its own window" className="h-6 w-6" onClick={() => void host().openManagedWindow(tabId).catch(toastError)}>
        <SquareArrowOutUpRight className="h-3.5 w-3.5" />
      </IconButton>
      <IconButton label="Open in system browser" className="h-6 w-6" onClick={() => void host().openExternal(tab.url).catch(toastError)}>
        <Globe className="h-3.5 w-3.5" />
      </IconButton>
      {split && index === 1 ? (
        <IconButton label="Close pane" className="h-6 w-6" onClick={toggleSplit}>
          <X className="h-3.5 w-3.5" />
        </IconButton>
      ) : null}
    </div>
  );
}

function TabPane({ tabId, index }: { tabId: ID; index: PaneIndex }) {
  const tab = useApp((s) => s.tabs[tabId]);
  const provider = useApp((s) => s.providers.find((p) => p.id === tab?.providerId));
  const rt = useApp((s) => s.runtime[tabId] ?? EMPTY_RUNTIME);
  if (!tab || !provider) return <PagePane page="new-session" index={index} />;

  const embed = resolveEmbedMode(host().capabilities, provider);
  const stage = deriveStageState({
    embedMode: embed.mode,
    ...(embed.reason ? { externalReason: embed.reason } : {}),
    lifecycle: rt.lifecycle,
    authBlockedUrl: rt.authBlockedUrl,
    crashedReason: rt.crashed,
    loadError: rt.loadError,
    snapshotUrl: rt.snapshotUrl,
  });

  return (
    <>
      <PaneHeader tabId={tabId} index={index} />
      <div className="relative min-h-0 flex-1" data-stage={stage.kind} data-testid={`stage-${index}`} {...dropTabHandlers(index)}>
        {stage.kind === 'live' || stage.kind === 'loading' ? (
          <ViewSlot slot={SLOT_OF[index]} tabId={tabId} snapshotUrl={rt.snapshotUrl} />
        ) : stage.kind === 'hibernated' ? (
          <HibernatedCard tabId={tabId} snapshotUrl={stage.snapshotUrl} />
        ) : (
          <FallbackCard stage={stage} tab={tab} provider={provider} />
        )}
      </div>
    </>
  );
}

function PagePane({ page, index }: { page: InternalPage; index: PaneIndex }) {
  const split = useApp((s) => s.split.enabled);
  return (
    <>
      <div className="flex h-8 shrink-0 items-center gap-2 border-b border-border bg-panel px-3 text-[12px] text-muted" {...dropTabHandlers(index)}>
        <span className="font-medium text-text">{PAGE_TITLES[page]}</span>
        <div className="flex-1" />
        {split && index === 1 ? (
          <IconButton label="Close pane" className="h-6 w-6" onClick={toggleSplit}>
            <X className="h-3.5 w-3.5" />
          </IconButton>
        ) : null}
      </div>
      <div className="relative min-h-0 flex-1 overflow-hidden" data-testid={`page-${page}`}>
        {page === 'new-session' ? <NewSessionPage pane={index} /> : null}
        {page === 'prompts' ? <PromptsPage /> : null}
        {page === 'notes' ? <NotesPage /> : null}
        {page === 'settings' ? <SettingsPage /> : null}
      </div>
    </>
  );
}

function Pane({ index, style }: { index: PaneIndex; style: CSSProperties }) {
  const content = useApp((s) => s.panes[index]);
  const highlight = useApp((s) => s.split.enabled && s.focusedPane === index);
  return (
    <section
      data-region={`pane-${index}`}
      tabIndex={-1}
      className={cn('relative flex min-w-0 flex-col outline-none', highlight && 'ring-1 ring-inset ring-border-strong')}
      style={style}
      onMouseDown={() => {
        if (getState().focusedPane !== index) setState({ focusedPane: index });
      }}
    >
      {content.kind === 'tab' ? <TabPane tabId={content.tabId} index={index} /> : <PagePane page={content.page} index={index} />}
    </section>
  );
}

export function CenterStage() {
  const split = useApp((s) => s.split);
  const ref = useRef<HTMLElement>(null);

  // Dragging the divider passes over native views, which would swallow the mouse.
  // Hide them behind snapshots for the duration of the drag.
  const startDrag = (e: React.PointerEvent<HTMLDivElement>) => {
    const el = ref.current;
    if (!el) return;
    e.preventDefault();
    const release = pushOverlay();
    const target = e.currentTarget;
    target.setPointerCapture(e.pointerId);
    const rect = el.getBoundingClientRect();
    const move = (ev: PointerEvent) => setSplitRatio((ev.clientX - rect.left) / rect.width);
    const up = () => {
      target.removeEventListener('pointermove', move);
      target.removeEventListener('pointerup', up);
      target.removeEventListener('pointercancel', up);
      release();
    };
    target.addEventListener('pointermove', move);
    target.addEventListener('pointerup', up);
    target.addEventListener('pointercancel', up);
  };

  return (
    <main ref={ref} className="relative flex min-w-0 flex-1 bg-bg" data-testid="center-stage">
      <Pane index={0} style={split.enabled ? { flex: `0 0 calc(${split.ratio * 100}% - 3px)` } : { flex: '1 1 0%' }} />
      {split.enabled ? (
        <>
          <div
            role="separator"
            aria-orientation="vertical"
            aria-label="Resize panes"
            onPointerDown={startDrag}
            onDoubleClick={() => setSplitRatio(0.5)}
            className="group relative w-1.5 shrink-0 cursor-col-resize bg-panel"
          >
            <div className="absolute inset-y-0 left-1/2 w-px -translate-x-1/2 bg-border group-hover:bg-accent" />
          </div>
          <Pane index={1} style={{ flex: '1 1 0%' }} />
        </>
      ) : null}
    </main>
  );
}
