import { BrowserWindow, app } from 'electron';
import { BG_COLOR } from './env';
import { openExternal } from './views/popups';

export function createMainWindow(opts: { hidden: boolean; preload: string; startUrl: string }): BrowserWindow {
  const win = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 900,
    minHeight: 600,
    show: false,
    title: 'AI Command Center',
    backgroundColor: BG_COLOR,
    autoHideMenuBar: true,
    skipTaskbar: opts.hidden,
    webPreferences: {
      preload: opts.preload,
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
      webviewTag: false,
      spellcheck: true,
      // Keeps rAF-driven bounds sync running even while the window is hidden (tests) or occluded.
      backgroundThrottling: false,
    },
  });

  const startOrigin = new URL(opts.startUrl).origin === 'null' ? 'app://shell/' : new URL(opts.startUrl).origin;
  win.webContents.setWindowOpenHandler(({ url }) => {
    openExternal(url);
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (e, url) => {
    if (!url.startsWith(startOrigin)) e.preventDefault();
  });
  // Pin shell zoom to 1 so CSS px == DIP for view bounds.
  win.webContents.on('zoom-changed', () => win.webContents.setZoomFactor(1));
  win.webContents.on('did-finish-load', () => win.webContents.setZoomFactor(1));

  win.once('ready-to-show', () => {
    if (!opts.hidden) win.show();
  });
  void win.loadURL(opts.startUrl);
  win.on('page-title-updated', (e) => e.preventDefault());
  win.setTitle(`AI Command Center ${app.getVersion()}`);
  return win;
}
