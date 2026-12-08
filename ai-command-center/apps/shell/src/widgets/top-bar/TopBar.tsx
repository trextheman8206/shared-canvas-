'use client';

import { ArrowLeft, ArrowRight, ChevronDown, Columns2, Globe, Lock, PanelLeft, PanelRight, RotateCw, Search } from 'lucide-react';
import { AnimatePresence, motion } from 'motion/react';
import { formatShortcut, hostOf } from '@acc/contracts';
import { paneTabId, setState, useApp } from '@/core/store';
import { toggleDrawer, toggleSidebar, toggleSplit } from '@/features/tabs';
import { ProfileDot, ProviderIcon } from '@/entities/ProviderIcon';
import { host } from '@/shared/host';
import { cn } from '@/shared/lib';
import { IconButton, Kbd, Spinner } from '@/shared/ui';

function ToastView() {
  const toast = useApp((s) => s.toast);
  return (
    <AnimatePresence>
      {toast ? (
        <motion.div
          key={toast.id}
          role="status"
          data-testid="toast"
          initial={{ opacity: 0, y: -4 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.15 }}
          className={cn(
            'max-w-[520px] truncate rounded-md border px-3 py-1 text-[12px]',
            toast.kind === 'error' && 'border-danger/40 bg-danger/10 text-danger',
            toast.kind === 'ok' && 'border-ok/30 bg-ok/10 text-ok',
            toast.kind === 'info' && 'border-border bg-panel-2 text-text',
          )}
        >
          {toast.text}
        </motion.div>
      ) : null}
    </AnimatePresence>
  );
}

export function TopBar() {
  const platform = useApp((s) => s.platform);
  const overrides = useApp((s) => s.settings.shortcuts.overrides);
  const tabId = useApp((s) => paneTabId(s, s.focusedPane));
  const tab = useApp((s) => (tabId ? s.tabs[tabId] : undefined));
  const rt = useApp((s) => (tabId ? s.runtime[tabId] : undefined));
  const provider = useApp((s) => (tab ? s.providers.find((p) => p.id === tab.providerId) : undefined));
  const profile = useApp((s) => (tab ? s.profiles.find((p) => p.id === tab.profileId) : undefined));
  const split = useApp((s) => s.split.enabled);
  const drawerOpen = useApp((s) => s.drawer.open);
  const sidebarOpen = useApp((s) => s.sidebarOpen);
  const secure = tab?.url.startsWith('https://');

  return (
    <header className="flex h-11 shrink-0 items-center gap-1 border-b border-border bg-panel px-2">
      <IconButton label={`Toggle sidebar (${formatShortcut('sidebar.toggle', platform, overrides)})`} active={sidebarOpen} onClick={toggleSidebar}>
        <PanelLeft className="h-4 w-4" />
      </IconButton>

      <button
        type="button"
        data-testid="quick-switcher"
        onClick={() => setState({ palette: { open: true, mode: 'sessions', query: '' } })}
        className="ml-1 flex h-7 max-w-[260px] items-center gap-2 rounded-md px-2 hover:bg-panel-3"
        title="Switch AI session"
      >
        {tab ? <ProviderIcon provider={provider} faviconUrl={tab.faviconUrl} /> : null}
        <span className="truncate font-medium">{tab ? `${provider?.name ?? '?'} — ${profile?.name ?? '?'}` : 'No session'}</span>
        <ChevronDown className="h-3.5 w-3.5 text-muted" />
      </button>

      <IconButton label="Back" disabled={!rt?.canGoBack} onClick={() => tabId && host().history(tabId, 'back')}>
        <ArrowLeft className="h-4 w-4" />
      </IconButton>
      <IconButton label="Forward" disabled={!rt?.canGoForward} onClick={() => tabId && host().history(tabId, 'forward')}>
        <ArrowRight className="h-4 w-4" />
      </IconButton>
      <IconButton label="Reload" disabled={!tabId} onClick={() => tabId && host().history(tabId, 'reload')}>
        {rt?.loading ? <Spinner /> : <RotateCw className="h-3.5 w-3.5" />}
      </IconButton>

      {tab ? (
        <button
          type="button"
          onClick={() => setState({ dialog: { kind: 'open-url' } })}
          className="ml-1 flex h-7 min-w-0 max-w-[280px] items-center gap-1.5 rounded-md border border-border bg-panel-2 px-2 text-[12px] text-muted hover:text-text"
          title={`${tab.url}\nClick to open a URL in this session (${formatShortcut('tab.openUrl', platform, overrides)})`}
          data-testid="domain-pill"
        >
          {secure ? <Lock className="h-3 w-3 shrink-0" /> : <Globe className="h-3 w-3 shrink-0" />}
          <span className="truncate">{hostOf(tab.url)}</span>
        </button>
      ) : null}

      <div className="flex min-w-0 flex-1 justify-center px-2">
        <ToastView />
      </div>

      <IconButton label={`Split view (${formatShortcut('split.toggle', platform, overrides)})`} active={split} onClick={toggleSplit} data-testid="split-toggle">
        <Columns2 className="h-4 w-4" />
      </IconButton>
      {profile ? (
        <span className="flex h-7 items-center gap-1.5 rounded-md px-2 text-[12px] text-muted" title="Profile of the focused pane">
          <ProfileDot color={profile.color} />
          {profile.name}
        </span>
      ) : null}
      <button
        type="button"
        onClick={() => setState({ palette: { open: true, mode: 'all', query: '' } })}
        className="flex h-7 w-56 items-center gap-2 rounded-md border border-border bg-panel-2 px-2 text-muted hover:text-text"
        data-testid="palette-trigger"
      >
        <Search className="h-3.5 w-3.5" />
        <span className="flex-1 text-left text-[12px]">Search or run…</span>
        <Kbd>{formatShortcut('palette.open', platform, overrides)}</Kbd>
      </button>
      <IconButton label={`Right drawer (${formatShortcut('drawer.toggle', platform, overrides)})`} active={drawerOpen} onClick={() => toggleDrawer()}>
        <PanelRight className="h-4 w-4" />
      </IconButton>
    </header>
  );
}
