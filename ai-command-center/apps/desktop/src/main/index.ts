import { BrowserWindow, Menu, app } from 'electron';
import fs from 'node:fs';
import path from 'node:path';
import type { ViewEvent } from '@acc/contracts';
import { openDatabase } from './db/client';
import { Repo } from './db/repo';
import { SHELL_ORIGIN, env, preloadPath, shellDir, snapshotsDir } from './env';
import { registerIpc } from './ipc';
import { registerProtocols, registerSchemes } from './protocol';
import { chromiumUserAgent } from './user-agent';
import { MemoryGuard } from './views/memory-guard';
import { PopupPolicy } from './views/popups';
import { SessionRegistry } from './views/sessions';
import { SnapshotStore } from './views/snapshots';
import { ViewManager } from './views/view-manager';
import { createMainWindow } from './window';

// Tests and side-by-side installs get their own data folder.
if (process.env.ACC_USER_DATA) app.setPath('userData', path.resolve(process.env.ACC_USER_DATA));

registerSchemes();

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    const win = BrowserWindow.getAllWindows()[0];
    if (win && !env.hidden) {
      if (win.isMinimized()) win.restore();
      win.show();
      win.focus();
    }
  });
  app.on('window-all-closed', () => app.quit());
  app.on('web-contents-created', (_e, contents) => {
    // No <webview> tags anywhere; provider pages are WebContentsViews we create ourselves.
    contents.on('will-attach-webview', (e) => e.preventDefault());
  });
  void app.whenReady().then(main);
}

function applicationMenu(): void {
  if (process.platform !== 'darwin') {
    Menu.setApplicationMenu(null);
    return;
  }
  // macOS needs an Edit menu for copy/paste to work in text fields.
  Menu.setApplicationMenu(
    Menu.buildFromTemplate([{ role: 'appMenu' }, { role: 'editMenu' }, { role: 'windowMenu' }]),
  );
}

async function main(): Promise<void> {
  applicationMenu();

  const userData = app.getPath('userData');
  fs.mkdirSync(userData, { recursive: true });
  const { db, sqlite } = openDatabase(path.join(userData, 'acc.sqlite'));
  const repo = new Repo(db);
  repo.seed();

  const snapshots = new SnapshotStore(snapshotsDir());
  for (const file of repo.purgeClosedTabs(7 * 86_400_000)) void snapshots.remove(file);

  if (repo.getAppSettings().userAgent === 'chromium') {
    app.userAgentFallback = chromiumUserAgent(process.platform, process.versions.chrome);
  }

  registerProtocols(shellDir(), snapshots);

  const startUrl = env.shellUrl ?? `${SHELL_ORIGIN}/`;
  const win = createMainWindow({ hidden: env.hidden, preload: preloadPath(), startUrl });

  const emit = (e: ViewEvent): void => {
    if (!win.isDestroyed()) win.webContents.send('view.event', e);
  };
  const sessions = new SessionRegistry(repo, () => (win.isDestroyed() ? null : win), !env.hidden);
  const popups = new PopupPolicy(repo, win, emit, env.hidden);
  let guard: MemoryGuard | null = null;
  const views = new ViewManager({
    win,
    repo,
    emit,
    snapshots,
    sessions,
    popups,
    platform: process.platform === 'darwin' ? 'darwin' : process.platform === 'win32' ? 'win32' : 'linux',
    hidden: env.hidden,
    onActivity: () => guard?.schedule(),
  });
  guard = new MemoryGuard(views, repo, emit);
  guard.start();

  const allowedPrefixes = [`${SHELL_ORIGIN}/`];
  if (env.shellUrl) allowedPrefixes.push(new URL(env.shellUrl).origin + '/');
  registerIpc({ repo, views, guard, sessions, snapshots, allowedPrefixes });

  if (env.test) {
    // Test hook only: lets the e2e script inspect main-process state.
    (globalThis as Record<string, unknown>).__acc = { repo, views, guard, win, sqlite };
  }

  win.on('closed', () => {
    guard?.stop();
    sqlite.close();
  });
}
