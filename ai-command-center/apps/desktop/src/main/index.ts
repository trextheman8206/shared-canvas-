import { BrowserWindow, Menu, app } from 'electron';
import fs from 'node:fs';
import path from 'node:path';
import type { ViewEvent } from '@acc/contracts';
import { BrowserLauncher } from './browser-window';
import { backupTo, fileStamp, inspectBackupFile, replaceDatabase } from './data';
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
  const dbFile = path.join(userData, 'acc.sqlite');
  const { db, sqlite } = openDatabase(dbFile);
  const repo = new Repo(db);
  repo.seed();
  repo.pruneFavorites();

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
  views.setShortcutConfig(repo.getAppSettings().shortcuts);
  // Real-browser windows for sites that refuse embedded sign-in, one data folder per profile.
  const browser = new BrowserLauncher(path.join(userData, 'browser-profiles'));
  // A hidden app (tests) must not put a browser window on screen.
  if (env.hidden) browser.spawn = (exe) => console.log(`[browser] hidden mode: not starting ${exe}`);

  const backup = async (dir: string): Promise<string> => {
    const file = await backupTo(sqlite, dir, repo.getAppSettings().backup.keepDaily);
    repo.updateAppSettings({ backup: { lastBackupAt: Date.now() } });
    return file;
  };

  let restoring = false;
  const restore = async (file: string): Promise<void> => {
    inspectBackupFile(file);
    // A safety copy of the current data first, outside the user's backup rotation.
    const safety = path.join(userData, 'backups', `before-restore-${fileStamp()}.sqlite`);
    fs.mkdirSync(path.dirname(safety), { recursive: true });
    await sqlite.backup(safety);
    restoring = true;
    guard?.stop();
    setTimeout(() => {
      try {
        sqlite.close();
        replaceDatabase(dbFile, file);
      } catch (err) {
        console.error('Restore failed; the previous database is kept.', err);
      }
      if (!env.test) app.relaunch(); // tests relaunch the app themselves
      app.exit(0);
    }, 100);
  };

  // Daily automatic backup, once a backup folder has been chosen.
  const autoBackup = async (): Promise<void> => {
    const s = repo.getAppSettings().backup;
    if (restoring || !s.auto || !s.dir || (s.lastBackupAt && Date.now() - s.lastBackupAt < 23 * 3_600_000)) return;
    await backup(s.dir).catch((err) => console.error('Automatic backup failed:', err));
  };
  if (!env.test) {
    setTimeout(() => void autoBackup(), 60_000).unref();
    setInterval(() => void autoBackup(), 3_600_000).unref();
  }

  const allowedPrefixes = [`${SHELL_ORIGIN}/`];
  if (env.shellUrl) allowedPrefixes.push(new URL(env.shellUrl).origin + '/');
  registerIpc({
    repo,
    views,
    guard,
    sessions,
    snapshots,
    browser,
    win,
    platform: process.platform === 'darwin' ? 'darwin' : process.platform === 'win32' ? 'win32' : 'linux',
    dbFile,
    backup,
    restore,
    allowedPrefixes,
  });

  if (env.test) {
    // Test hook only: lets the e2e script inspect main-process state.
    (globalThis as Record<string, unknown>).__acc = { repo, views, guard, win, sqlite, browser };
  }

  win.on('closed', () => {
    guard?.stop();
    if (!restoring && sqlite.open) sqlite.close();
  });
}
