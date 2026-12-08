'use client';

import * as RDialog from '@radix-ui/react-dialog';
import { Command } from 'cmdk';
import { FileText, Hash, Layers, MessageSquare, Plus, Sparkles, Zap } from 'lucide-react';
import type { ReactNode } from 'react';
import { formatShortcut, type ShortcutId } from '@acc/contracts';
import { focusedTab, getState, runtimeOf, setState, useApp } from '@/core/store';
import { runAction } from '@/features/actions';
import { applyTemplate } from '@/features/composer';
import { useOverlay } from '@/features/overlay';
import { activateTab, hibernateTab, openPage, openPinned, openSession, switchSpace, toggleKeepAlive } from '@/features/tabs';
import { showToast, toastError } from '@/features/toast';
import { ProfileDot, ProviderIcon } from '@/entities/ProviderIcon';
import { host } from '@/shared/host';
import { Kbd } from '@/shared/ui';

interface PaletteAction {
  label: string;
  shortcut?: ShortcutId;
  run: () => void;
}

function actions(): PaletteAction[] {
  const tab = focusedTab();
  const list: PaletteAction[] = [
    { label: 'Toggle split view', shortcut: 'split.toggle', run: () => runAction('split.toggle') },
    { label: 'Toggle right drawer', shortcut: 'drawer.toggle', run: () => runAction('drawer.toggle') },
    { label: 'Open prompt composer', shortcut: 'drawer.composer', run: () => runAction('drawer.composer') },
    { label: 'Open context notes', shortcut: 'drawer.notes', run: () => runAction('drawer.notes') },
    { label: 'Toggle sidebar', shortcut: 'sidebar.toggle', run: () => runAction('sidebar.toggle') },
    { label: 'New session', shortcut: 'tab.new', run: () => runAction('tab.new') },
    { label: 'Reopen closed tab', shortcut: 'tab.reopen', run: () => runAction('tab.reopen') },
    { label: 'New space', run: () => setState({ dialog: { kind: 'new-space' } }) },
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
    { label: 'Keyboard shortcuts', run: () => openPage('settings') },
  ];
  if (tab) {
    list.push(
      { label: 'Close tab', shortcut: 'tab.close', run: () => runAction('tab.close') },
      { label: 'Open URL in this session', shortcut: 'tab.openUrl', run: () => runAction('tab.openUrl') },
      { label: 'Pin current chat', shortcut: 'chat.pin', run: () => runAction('chat.pin') },
      { label: 'Hibernate this tab', shortcut: 'tab.hibernate', run: () => runAction('tab.hibernate') },
      { label: tab.keepAlive ? 'Allow this tab to hibernate' : 'Keep this tab awake', run: () => void toggleKeepAlive(tab.id) },
      { label: 'Reload', shortcut: 'nav.reload', run: () => runAction('nav.reload') },
      { label: 'Pop out into its own window', run: () => void host().openManagedWindow(tab.id).catch(toastError) },
      { label: 'Open in system browser', run: () => void host().openExternal(tab.url).catch(toastError) },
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
      className="flex h-9 cursor-default items-center gap-2.5 rounded-md px-2.5 text-text data-[selected=true]:bg-panel-3"
    >
      {icon}
      <span className="min-w-0 flex-1 truncate">{children}</span>
      {hint}
    </Command.Item>
  );
}

const groupClass =
  'mb-1 [&_[cmdk-group-heading]]:px-2.5 [&_[cmdk-group-heading]]:pb-1 [&_[cmdk-group-heading]]:pt-2 [&_[cmdk-group-heading]]:text-[11px] [&_[cmdk-group-heading]]:font-semibold [&_[cmdk-group-heading]]:uppercase [&_[cmdk-group-heading]]:tracking-wide [&_[cmdk-group-heading]]:text-faint';

export function CommandPalette() {
  const palette = useApp((s) => s.palette);
  const platform = useApp((s) => s.platform);
  const tabs = useApp((s) => s.tabs);
  const spaces = useApp((s) => s.spaces);
  const providers = useApp((s) => s.providers);
  const profiles = useApp((s) => s.profiles);
  const pinned = useApp((s) => s.pinned);
  const templates = useApp((s) => s.templates);
  const notes = useApp((s) => s.notes);
  useOverlay(palette.open);

  const close = () => setState((s) => ({ palette: { ...s.palette, open: false } }));
  const run = (fn: () => void) => {
    close();
    setTimeout(fn, 0);
  };
  const sessionsOnly = palette.mode === 'sessions';
  const providerOf = (id: string) => providers.find((p) => p.id === id);
  const profileOf = (id: string) => profiles.find((p) => p.id === id);

  return (
    <RDialog.Root open={palette.open} onOpenChange={(open) => setState((s) => ({ palette: { ...s.palette, open } }))}>
      <RDialog.Portal>
        <RDialog.Overlay className="fixed inset-0 z-40 bg-black/40" />
        <RDialog.Content
          aria-describedby={undefined}
          className="fixed left-1/2 top-[12%] z-50 w-[640px] -translate-x-1/2 overflow-hidden rounded-xl border border-border-strong bg-panel shadow-2xl"
          data-testid="command-palette"
        >
          <RDialog.Title className="sr-only">Command palette</RDialog.Title>
          <Command loop>
            <Command.Input
              autoFocus
              placeholder={sessionsOnly ? 'Switch to a session…' : 'Search tabs, sessions, prompts, notes, actions…'}
              className="h-11 w-full border-b border-border bg-transparent px-4 text-[14px] text-text placeholder:text-faint focus:outline-none"
              data-testid="palette-input"
            />
            <Command.List className="max-h-[430px] overflow-y-auto p-1.5">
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
                        hint={a.shortcut ? <Kbd>{formatShortcut(a.shortcut, platform)}</Kbd> : null}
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
                </>
              ) : null}
            </Command.List>
          </Command>
        </RDialog.Content>
      </RDialog.Portal>
    </RDialog.Root>
  );
}
