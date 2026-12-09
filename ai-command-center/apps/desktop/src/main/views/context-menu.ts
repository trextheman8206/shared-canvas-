import {
  Menu,
  clipboard,
  type BrowserWindow,
  type ContextMenuParams,
  type MenuItemConstructorOptions,
  type WebContents,
} from 'electron';
import { sameSite, type Provider } from '@acc/contracts';

export interface ContextMenuActions {
  openInNewTab(url: string, providerId: string): void;
  openExternal(url: string): void;
  /** Save the user's selection to Clips; withNote opens the clip's note for writing. */
  clip(withNote: boolean): void;
}

/** Native context menu for provider views. Everything it does is a user action on the page. */
export function showViewContextMenu(
  win: BrowserWindow,
  wc: WebContents,
  params: ContextMenuParams,
  providers: Provider[],
  actions: ContextMenuActions,
): void {
  const items: MenuItemConstructorOptions[] = [];
  const sep = (): void => {
    if (items.length && items[items.length - 1]?.type !== 'separator') items.push({ type: 'separator' });
  };

  if (params.misspelledWord) {
    for (const s of params.dictionarySuggestions.slice(0, 5)) {
      items.push({ label: s, click: () => wc.replaceMisspelling(s) });
    }
    items.push({
      label: 'Add to dictionary',
      click: () => wc.session.addWordToSpellCheckerDictionary(params.misspelledWord),
    });
    sep();
  }

  if (params.linkURL && /^https?:/i.test(params.linkURL)) {
    const link = params.linkURL;
    const provider = providers.find((p) => p.enabled && sameSite(link, p.homeUrl));
    if (provider) items.push({ label: `Open link in new ${provider.name} tab`, click: () => actions.openInNewTab(link, provider.id) });
    items.push({ label: 'Open link in system browser', click: () => actions.openExternal(link) });
    items.push({ label: 'Copy link address', click: () => void clipboard.writeText(link) });
    sep();
  }

  if (params.selectionText.trim()) {
    items.push(
      { label: 'Save selection to Clips', click: () => actions.clip(false) },
      { label: 'Save selection to Clips with a note…', click: () => actions.clip(true) },
    );
    sep();
  }

  if (params.isEditable) {
    items.push(
      { role: 'undo', enabled: params.editFlags.canUndo },
      { role: 'redo', enabled: params.editFlags.canRedo },
      { type: 'separator' },
      { role: 'cut', enabled: params.editFlags.canCut },
      { role: 'copy', enabled: params.editFlags.canCopy },
      { role: 'paste', enabled: params.editFlags.canPaste },
      { role: 'selectAll' },
    );
    sep();
  } else if (params.selectionText) {
    items.push({ role: 'copy' });
    sep();
  }

  items.push(
    { label: 'Back', enabled: wc.navigationHistory.canGoBack(), click: () => wc.navigationHistory.goBack() },
    { label: 'Forward', enabled: wc.navigationHistory.canGoForward(), click: () => wc.navigationHistory.goForward() },
    { label: 'Reload', click: () => wc.reload() },
  );

  Menu.buildFromTemplate(items).popup({ window: win });
}
