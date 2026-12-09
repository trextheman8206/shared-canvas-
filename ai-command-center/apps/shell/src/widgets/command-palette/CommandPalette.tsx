'use client';

import * as RDialog from '@radix-ui/react-dialog';
import { Command } from 'cmdk';
import { AppWindow, FileText, Hash, History, Layers, MessageSquare, Plus, Scissors, Search, Sparkles, Zap } from 'lucide-react';
import { useEffect, useState, type ReactNode } from 'react';
import {
  SEARCH_MARK_CLOSE,
  SEARCH_MARK_OPEN,
  formatShortcut,
  type SearchHit,
  type SearchKind,
  type ShortcutId,
} from '@acc/contracts';
import { focusedTab, getState, runtimeOf, setState, useApp } from '@/core/store';
import { runAction } from '@/features/actions';
import { browserLabel, openInBrowser, opensInBrowser, switchToBrowser } from '@/features/browser';
import { applyTemplate } from '@/features/composer';
import { backupNow, exportData, importData, restoreFromBackup } from '@/features/data';
import { useOverlay } from '@/features/overlay';
import { openHit, searchHits } from '@/features/search';
import { activateTab, hibernateTab, openPage, openPinned, openSession, switchSpace, toggleKeepAlive } from '@/features/tabs';
import { showToast, toastError } from '@/features/toast';
import { addSessionFavorite, createFolder } from '@/features/workspace';
import { ProfileDot, ProviderIcon } from '@/entities/ProviderIcon';
import { host } from '@/shared/host';
import { firstLine } from '@/shared/lib';
import { Kbd, Spinner } from '@/shared/ui';

interface PaletteAction {
  label: string;
  shortcut?: ShortcutId;
  run: () => void;
}

function showShortcutSettings(): void {
  openPage('settings');
  setTimeout(() => document.getElementById('settings-shortcuts')?.scrollIntoView({ block: 'start' }), 60);
}

function actions(): PaletteAction[] {
  const tab = focusedTab();
  const list: PaletteAction[] = [
    { label: 'Search everything', shortcut: 'search.global', run: () => runAction('search.global') },
    { label: 'Toggle split view', shortcut: 'split.toggle', run: () => runAction('split.toggle') },
    { label: 'Toggle right drawer', shortcut: 'drawer.toggle', run: () => runAction('drawer.toggle') },
    { label: 'Open prompt composer', shortcut: 'drawer.composer', run: () => runAction('drawer.composer') },
    { label: 'Open context notes', shortcut: 'drawer.notes', run: () => runAction('drawer.notes') },
    { label: 'Open clips', shortcut: 'drawer.clips', run: () => runAction('drawer.clips') },
    { label: 'Toggle sidebar', shortcut: 'sidebar.toggle', run: () => runAction('sidebar.toggle') },
    { label: 'New session', shortcut: 'tab.new', run: () => runAction('tab.new') },
    { label: 'Reopen closed tab', shortcut: 'tab.reopen', run: () => runAction('tab.reopen') },
    { label: 'New space', run: () => setState({ dialog: { kind: 'new-space' } }) },
    { label: 'New folder in this space', run: () => void createFolder() },
    {
      label: 'Hibernate all background tabs',
      run: () => {
        const ids = Object.keys(getState().runtime).filter((id) => runtimeOf(id).lifecycle === 'background');
        for (const id of ids) void hibernateTab(id);
        showToast(ids.length ? `Hibernating ${ids.length} tab(s).` : 'No background tabs.');
      },
    },
    { label: 'Open Settings', run: () => openPage('settings') },
    { label: 'Open Prompt Library', run: () => openPage('prompts') },
    { label: 'Open Notes', run: () => openPage('notes') },
    { label: 'Keyboard shortcuts', run: showShortcutSettings },
    { label: 'Export everything as JSON…', run: () => void exportData('json') },
    { label: 'Export notes, clips and prompts as Markdown…', run: () => void exportData('markdown') },
    { label: 'Import a JSON export…', run: () => void importData() },
    { label: 'Back up now', run: () => void backupNow() },
    { label: 'Restore from a backup…', run: () => void restoreFromBackup() },
  ];
  if (tab) {
    list.push(
      { label: 'Close tab', shortcut: 'tab.close', run: () => runAction('tab.close') },
      { label: 'Open URL in this session', shortcut: 'tab.openUrl', run: () => runAction('tab.openUrl') },
      { label: 'Pin current chat', shortcut: 'chat.pin', run: () => runAction('chat.pin') },
      { label: 'Save selected text to Clips', shortcut: 'clip.selection', run: () => runAction('clip.selection', tab.id) },
      { label: 'Add this session to favorites', run: () => void addSessionFavorite(tab) },
      { label: 'Move this tab to a new folder', run: () => void createFolder('New folder', tab.id) },
      { label: 'Hibernate this tab', shortcut: 'tab.hibernate', run: () => runAction('tab.hibernate') },
      { label: tab.keepAlive ? 'Allow this tab to hibernate' : 'Keep this tab awake', run: () => void toggleKeepAlive(tab.id) },
      { label: 'Reload', shortcut: 'nav.reload', run: () => runAction('nav.reload') },
      { label: 'Pop out into its own window', run: () => void host().openManagedWindow(tab.id).catch(toastError) },
      { label: 'Open in system browser', run: () => void host().openExternal(tab.url).catch(toastError) },
      ...(getState().browser
        ? (() => {
            const provider = getState().providers.find((p) => p.id === tab.providerId);
            const name = provider?.name ?? 'this AI';
            const out: PaletteAction[] = [{ label: `Open ${name} in its own ${browserLabel()} window`, run: () => void openInBrowser(tab.id) }];
            if (provider && !opensInBrowser(provider)) {
              out.push({ label: `Always use ${name} in a ${browserLabel()} window (Google sign-in, passkeys)`, run: () => void switchToBrowser(provider.id, tab.id) });
            }
            return out;
          })()
        : []),
      { label: 'Zoom in', shortcut: 'zoom.in', run: () => runAction('zoom.in') },
      { label: 'Zoom out', shortcut: 'zoom.out', run: () => runAction('zoom.out') },
      { label: 'Reset zoom', shortcut: 'zoom.reset', run: () => runAction('zoom.reset') },
    );
  }
  return list;
}

function Item({ value, onSelect, icon, children, hint }: { value: string; onSelect: () => void; icon?: ReactNode; children: ReactNode; hint?: ReactNode }) {
  return (
    <Command.Item
      value={value}
      onSelect={onSelect}
      className="flex min-h-9 cursor-default items-center gap-2.5 rounded-md px-2.5 py-1 text-text data-[selected=true]:bg-panel-3"
    >
      {icon}
      <span className="min-w-0 flex-1 truncate">{children}</span>
      {hint}
    </Command.Item>
  );
}

const groupClass =
  'mb-1 [&_[cmdk-group-heading]]:px-2.5 [&_[cmdk-group-heading]]:pb-1 [&_[cmdk-group-heading]]:pt-2 [&_[cmdk-group-heading]]:text-[11px] [&_[cmdk-group-heading]]:font-semibold [&_[cmdk-group-heading]]:uppercase [&_[cmdk-group-heading]]:tracking-wide [&_[cmdk-group-heading]]:text-faint';

const KINDS: Array<{ kind: SearchKind; label: string; icon: typeof FileText }> = [
  { kind: 'note', label: 'Notes', icon: FileText },
  { kind: 'clip', label: 'Clips', icon: Scissors },
  { kind: 'prompt', label: 'Prompt templates', icon: Sparkles },
  { kind: 'history', label: 'Prompt history', icon: History },
  { kind: 'chat', label: 'Pinned chats', icon: MessageSquare },
  { kind: 'tab', label: 'Open tabs', icon: AppWindow },
];

/** Renders FTS snippet markers as <mark>. */
function Snippet({ text }: { text: string }) {
  const [head, ...rest] = text.split(SEARCH_MARK_OPEN);
  return (
    <>
      {head}
      {rest.map((part, i) => {
        const [hit, tail] = part.split(SEARCH_MARK_CLOSE);
        return (
          <span key={i}>
            <mark className="rounded-sm bg-accent/25 px-0.5 text-text">{hit}</mark>
            {tail}
          </span>
        );
      })}
    </>
  );
}

function hitTitle(hit: SearchHit): string {
  if (hit.title.trim()) return hit.title;
  const plain = hit.snippet.replaceAll(SEARCH_MARK_OPEN, '').replaceAll(SEARCH_MARK_CLOSE, '');
  return hit.kind === 'history' && hit.body ? firstLine(hit.body, 90) : firstLine(plain, 90) || 'Untitled';
}

/** Full-text results, fetched as you type. */
function SearchResults({ query, onPick }: { query: string; onPick: (hit: SearchHit) => void }) {
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let live = true;
    if (!query.trim()) {
      setHits([]);
      return;
    }
    setBusy(true);
    const t = setTimeout(() => {
      searchHits(query)
        .then((h) => live && setHits(h))
        .catch(() => live && setHits([]))
        .finally(() => live && setBusy(false));
    }, 120);
    return () => {
      live = false;
      clearTimeout(t);
    };
  }, [query]);

  if (!query.trim()) {
    return <p className="p-4 text-muted">Type to search your notes, clips, prompts, prompt history, pinned chats and open tabs.</p>;
  }
  if (busy && !hits.length) {
    return (
      <div className="flex items-center gap-2 p-4 text-muted">
        <Spinner /> Searching…
      </div>
    );
  }
  if (!hits.length) return <p className="p-4 text-muted">Nothing found for “{query}”.</p>;
  return (
    <>
      {KINDS.map(({ kind, label, icon: Icon }) => {
        const group = hits.filter((h) => h.kind === kind);
        if (!group.length) return null;
        return (
          <Command.Group key={kind} heading={label} className={groupClass}>
            {group.map((hit) => (
              <Command.Item
                key={`${kind}-${hit.refId}`}
                value={`${kind}-${hit.refId}`}
                onSelect={() => onPick(hit)}
                data-testid="search-hit"
                data-kind={kind}
                className="flex cursor-default items-start gap-2.5 rounded-md px-2.5 py-1.5 text-text data-[selected=true]:bg-panel-3"
              >
                <Icon className="mt-0.5 h-4 w-4 shrink-0 text-faint" />
                <span className="flex min-w-0 flex-1 flex-col">
                  <span className="truncate">{hitTitle(hit)}</span>
                  <span className="line-clamp-2 text-[12px] text-muted">
                    <Snippet text={hit.snippet} />
                  </span>
                </span>
              </Command.Item>
            ))}
          </Command.Group>
        );
      })}
    </>
  );
}

export function CommandPalette() {
  const palette = useApp((s) => s.palette);
  const platform = useApp((s) => s.platform);
  const overrides = useApp((s) => s.settings.shortcuts.overrides);
  const tabs = useApp((s) => s.tabs);
  const spaces = useApp((s) => s.spaces);
  const providers = useApp((s) => s.providers);
  const profiles = useApp((s) => s.profiles);
  const pinned = useApp((s) => s.pinned);
  const templates = useApp((s) => s.templates);
  const notes = useApp((s) => s.notes);
  const [query, setQuery] = useState('');
  useOverlay(palette.open);

  useEffect(() => {
    if (palette.open) setQuery(palette.query);
  }, [palette.open, palette.mode, palette.query]);

  const close = () => setState((s) => ({ palette: { ...s.palette, open: false } }));
  const run = (fn: () => void) => {
    close();
    setTimeout(fn, 0);
  };
  const searching = palette.mode === 'search';
  const sessionsOnly = palette.mode === 'sessions';
  const providerOf = (id: string) => providers.find((p) => p.id === id);
  const profileOf = (id: string) => profiles.find((p) => p.id === id);
  const key = (id: ShortcutId) => formatShortcut(id, platform, overrides);

  return (
    <RDialog.Root open={palette.open} onOpenChange={(open) => setState((s) => ({ palette: { ...s.palette, open } }))}>
      <RDialog.Portal>
        <RDialog.Overlay className="fixed inset-0 z-40 bg-black/40" />
        <RDialog.Content
          aria-describedby={undefined}
          className="fixed left-1/2 top-[12%] z-50 w-[640px] -translate-x-1/2 overflow-hidden rounded-xl border border-border-strong bg-panel shadow-2xl"
          data-testid="command-palette"
          data-mode={palette.mode}
        >
          <RDialog.Title className="sr-only">{searching ? 'Search everything' : 'Command palette'}</RDialog.Title>
          <Command loop shouldFilter={!searching} key={palette.mode}>
            <div className="flex items-center border-b border-border pl-4">
              {searching ? <Search className="h-4 w-4 shrink-0 text-accent" /> : null}
              <Command.Input
                autoFocus
                value={query}
                onValueChange={setQuery}
                placeholder={
                  searching
                    ? 'Search notes, clips, prompts, history, chats…'
                    : sessionsOnly
                      ? 'Switch to a session…'
                      : 'Search tabs, sessions, prompts, notes, actions…'
                }
                className="h-11 w-full bg-transparent px-3 text-[14px] text-text placeholder:text-faint focus:outline-none"
                data-testid="palette-input"
              />
              {searching ? (
                <span className="mr-3 shrink-0 text-[11px] text-faint">
                  <Kbd>{key('palette.open')}</Kbd> commands
                </span>
              ) : null}
            </div>
            <Command.List className="max-h-[430px] overflow-y-auto p-1.5">
              {searching ? (
                <SearchResults query={query} onPick={(hit) => run(() => void openHit(hit))} />
              ) : (
                <>
                  <Command.Empty className="p-4 text-muted">No matches.</Command.Empty>

                  <Command.Group heading="Open tabs" className={groupClass}>
                    {Object.values(tabs).map((t) => {
                      const p = providerOf(t.providerId);
                      const prof = profileOf(t.profileId);
                      const space = spaces.find((sp) => sp.id === t.spaceId);
                      return (
                        <Item
                          key={t.id}
                          value={`tab ${t.title} ${p?.name} ${prof?.name} ${space?.name} ${t.id}`}
                          onSelect={() => run(() => activateTab(t.id))}
                          icon={<ProviderIcon provider={p} faviconUrl={t.faviconUrl} />}
                          hint={
                            <span className="flex items-center gap-1.5 text-[11px] text-faint">
                              <ProfileDot color={prof?.color} />
                              {prof?.name} · {space?.name}
                            </span>
                          }
                        >
                          {t.title || p?.name}
                        </Item>
                      );
                    })}
                  </Command.Group>

                  <Command.Group heading="New session" className={groupClass}>
                    {providers
                      .filter((p) => p.enabled)
                      .flatMap((p) =>
                        profiles.map((prof) => (
                          <Item
                            key={`${p.id}-${prof.id}`}
                            value={`new ${p.name} ${prof.name}`}
                            onSelect={() => run(() => void openSession({ providerId: p.id, profileId: prof.id }))}
                            icon={<Plus className="h-4 w-4 text-faint" />}
                            hint={<ProfileDot color={prof.color} />}
                          >
                            New {p.name} — {prof.name}
                          </Item>
                        )),
                      )}
                  </Command.Group>

                  {!sessionsOnly ? (
                    <>
                      <Command.Group heading="Pinned chats" className={groupClass}>
                        {pinned.map((pin) => (
                          <Item
                            key={pin.id}
                            value={`pinned ${pin.title} ${pin.url}`}
                            onSelect={() => run(() => void openPinned(pin))}
                            icon={<MessageSquare className="h-4 w-4 text-faint" />}
                          >
                            {pin.title}
                          </Item>
                        ))}
                      </Command.Group>

                      <Command.Group heading="Actions" className={groupClass}>
                        {actions().map((a) => (
                          <Item
                            key={a.label}
                            value={`action ${a.label}`}
                            onSelect={() => run(a.run)}
                            icon={<Zap className="h-4 w-4 text-faint" />}
                            hint={a.shortcut && key(a.shortcut) ? <Kbd>{key(a.shortcut)}</Kbd> : null}
                          >
                            {a.label}
                          </Item>
                        ))}
                      </Command.Group>

                      <Command.Group heading="Prompt templates" className={groupClass}>
                        {templates.map((t) => (
                          <Item
                            key={t.id}
                            value={`template ${t.title} ${t.body.slice(0, 200)}`}
                            onSelect={() => run(() => applyTemplate(t.id))}
                            icon={<Sparkles className="h-4 w-4 text-faint" />}
                          >
                            Use template: {t.title}
                          </Item>
                        ))}
                      </Command.Group>

                      <Command.Group heading="Notes" className={groupClass}>
                        {notes.slice(0, 50).map((n) => (
                          <Item
                            key={n.id}
                            value={`note ${n.title} ${n.bodyMd.slice(0, 200)}`}
                            onSelect={() =>
                              run(() => {
                                setState({ selectedNoteId: n.id });
                                openPage('notes');
                              })
                            }
                            icon={<FileText className="h-4 w-4 text-faint" />}
                          >
                            {n.title || 'Untitled'}
                          </Item>
                        ))}
                      </Command.Group>

                      <Command.Group heading="Spaces" className={groupClass}>
                        {spaces.map((sp) => (
                          <Item
                            key={sp.id}
                            value={`space ${sp.name}`}
                            onSelect={() => run(() => switchSpace(sp.id))}
                            icon={<Layers className="h-4 w-4" style={{ color: sp.color }} />}
                            hint={<Hash className="h-3 w-3 text-faint" />}
                          >
                            Switch to {sp.name}
                          </Item>
                        ))}
                      </Command.Group>

                      {query.trim() ? (
                        <Command.Group heading="Everything" className={groupClass} forceMount>
                          <Command.Item
                            value={`search-everything ${query}`}
                            forceMount
                            onSelect={() => setState({ palette: { open: true, mode: 'search', query } })}
                            className="flex h-9 cursor-default items-center gap-2.5 rounded-md px-2.5 text-text data-[selected=true]:bg-panel-3"
                            data-testid="palette-search-everything"
                          >
                            <Search className="h-4 w-4 text-accent" />
                            <span className="min-w-0 flex-1 truncate">Search notes, clips and history for “{query}”</span>
                            {key('search.global') ? <Kbd>{key('search.global')}</Kbd> : null}
                          </Command.Item>
                        </Command.Group>
                      ) : null}
                    </>
                  ) : null}
                </>
              )}
            </Command.List>
          </Command>
        </RDialog.Content>
      </RDialog.Portal>
    </RDialog.Root>
  );
}
