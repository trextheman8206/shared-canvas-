import type { ID, ShortcutId } from '@acc/contracts';
import { focusedTab, getState, paneTabId, setState } from '@/core/store';
import { host } from '@/shared/host';
import { clipSelection } from './clips';
import { copyPrompt, dispatchPrompt, stagePrompt } from './composer';
import {
  activateByIndex,
  closeTab,
  cycleFocus,
  hibernateTab,
  openPage,
  pinCurrentChat,
  reopenClosedTab,
  toggleDrawer,
  toggleSidebar,
  toggleSplit,
} from './tabs';
import { showToast } from './toast';

/**
 * One place that maps shortcut/palette actions to behaviour. `fromTabId` is set when the key
 * was pressed inside that AI page (main forwarded it).
 */
export function runAction(id: ShortcutId, fromTabId: ID | null = null): void {
  const tab = focusedTab();
  switch (id) {
    case 'palette.open':
    case 'palette.openAlways':
      setState((s) => ({ palette: { open: !s.palette.open || s.palette.mode !== 'all', mode: 'all', query: '' } }));
      return;
    case 'search.global':
      setState((s) => ({ palette: { open: !s.palette.open || s.palette.mode !== 'search', mode: 'search', query: '' } }));
      return;
    case 'drawer.clips':
      toggleDrawer('clips');
      return;
    case 'clip.selection':
      void clipSelection(fromTabId);
      return;
    case 'tab.goto.1':
    case 'tab.goto.2':
    case 'tab.goto.3':
    case 'tab.goto.4':
    case 'tab.goto.5':
    case 'tab.goto.6':
    case 'tab.goto.7':
    case 'tab.goto.8':
      activateByIndex(Number(id.slice(-1)));
      return;
    case 'tab.goto.last':
      activateByIndex('last');
      return;
    case 'split.toggle':
      toggleSplit();
      return;
    case 'drawer.toggle':
      toggleDrawer();
      return;
    case 'drawer.composer':
      toggleDrawer('composer');
      focusDrawerSoon();
      return;
    case 'drawer.notes':
      toggleDrawer('notes');
      focusDrawerSoon();
      return;
    case 'sidebar.toggle':
      toggleSidebar();
      return;
    case 'focus.next':
      cycleFocus(1);
      return;
    case 'focus.prev':
      cycleFocus(-1);
      return;
    case 'tab.new':
      openPage('new-session');
      return;
    case 'tab.close': {
      const s = getState();
      if (tab) void closeTab(tab.id);
      else if (s.split.enabled && s.focusedPane === 1) toggleSplit();
      return;
    }
    case 'tab.reopen':
      void reopenClosedTab();
      return;
    case 'tab.openUrl':
      if (!tab) showToast('Focus an AI session first.');
      else setState({ dialog: { kind: 'open-url' } });
      return;
    case 'tab.hibernate':
      if (tab) void hibernateTab(tab.id);
      return;
    case 'nav.back':
      if (tab) host().history(tab.id, 'back');
      return;
    case 'nav.forward':
      if (tab) host().history(tab.id, 'forward');
      return;
    case 'nav.reload':
      if (tab) host().history(tab.id, 'reload');
      return;
    case 'chat.pin':
      void pinCurrentChat();
      return;
    case 'zoom.in':
      if (tab) host().zoom(tab.id, 'in');
      return;
    case 'zoom.out':
      if (tab) host().zoom(tab.id, 'out');
      return;
    case 'zoom.reset':
      if (tab) host().zoom(tab.id, 'reset');
      return;
    case 'composer.dispatch':
      void dispatchPrompt();
      return;
    case 'composer.stage':
      void stagePrompt();
      return;
    case 'composer.copy':
      void copyPrompt();
      return;
  }
}

function focusDrawerSoon(): void {
  setTimeout(() => document.querySelector<HTMLElement>('[data-region="drawer"] textarea')?.focus(), 30);
}

export function focusedTabId(): string | null {
  const s = getState();
  return paneTabId(s, s.focusedPane);
}
