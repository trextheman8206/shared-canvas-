import { spawn } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { AccError, type BrowserInfo } from '@acc/contracts';

// "Browser" mode: some sites (Google above all) refuse sign-in inside embedded browsers such as
// Electron, by policy. Instead of disguising the app, such a site opens in a REAL Chromium
// browser the user already has, as a chromeless app window (--app). Each app profile gets its own
// browser data folder (mirroring its cookie partition), so Personal and Work stay apart and the
// user's everyday browser profile is never touched. Passkeys, Windows Hello and "use your phone"
// work there exactly as in that browser.

type Exists = (p: string) => boolean;

/** Install locations to look at, in order of preference: Chrome, then Edge, then Brave. */
export function browserCandidates(platform: NodeJS.Platform, env: NodeJS.ProcessEnv): Array<{ name: BrowserInfo['name']; paths: string[] }> {
  if (platform === 'win32') {
    const j = path.win32.join;
    const pf = env['ProgramFiles'] || 'C:\\Program Files';
    const pf86 = env['ProgramFiles(x86)'] || 'C:\\Program Files (x86)';
    const local = env['LOCALAPPDATA'] || '';
    const perUser = (...p: string[]) => (local ? [j(local, ...p)] : []);
    return [
      {
        name: 'Google Chrome',
        paths: [j(pf, 'Google', 'Chrome', 'Application', 'chrome.exe'), j(pf86, 'Google', 'Chrome', 'Application', 'chrome.exe'), ...perUser('Google', 'Chrome', 'Application', 'chrome.exe')],
      },
      {
        name: 'Microsoft Edge',
        paths: [j(pf86, 'Microsoft', 'Edge', 'Application', 'msedge.exe'), j(pf, 'Microsoft', 'Edge', 'Application', 'msedge.exe')],
      },
      {
        name: 'Brave',
        paths: [
          j(pf, 'BraveSoftware', 'Brave-Browser', 'Application', 'brave.exe'),
          j(pf86, 'BraveSoftware', 'Brave-Browser', 'Application', 'brave.exe'),
          ...perUser('BraveSoftware', 'Brave-Browser', 'Application', 'brave.exe'),
        ],
      },
    ];
  }
  if (platform === 'darwin') {
    return [
      { name: 'Google Chrome', paths: ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'] },
      { name: 'Microsoft Edge', paths: ['/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge'] },
      { name: 'Brave', paths: ['/Applications/Brave Browser.app/Contents/MacOS/Brave Browser'] },
    ];
  }
  return [
    { name: 'Google Chrome', paths: ['/usr/bin/google-chrome', '/usr/bin/google-chrome-stable'] },
    { name: 'Microsoft Edge', paths: ['/usr/bin/microsoft-edge', '/usr/bin/microsoft-edge-stable'] },
    { name: 'Brave', paths: ['/usr/bin/brave-browser'] },
  ];
}

export function findBrowser(exists: Exists = fs.existsSync, platform: NodeJS.Platform = process.platform, env: NodeJS.ProcessEnv = process.env): BrowserInfo | null {
  for (const c of browserCandidates(platform, env)) {
    const hit = c.paths.find((p) => exists(p));
    if (hit) return { name: c.name, path: hit };
  }
  return null;
}

export interface WindowBounds {
  x: number;
  y: number;
  width: number;
  height: number;
}

/** Only http(s) pages open this way. Returns the normalized URL. */
export function browserUrl(raw: string): string {
  let u: URL;
  try {
    u = new URL(raw);
  } catch {
    throw new AccError('INVALID_URL', 'That address is not valid.');
  }
  if (u.protocol !== 'https:' && u.protocol !== 'http:') throw new AccError('INVALID_URL', 'Only web pages can open in a browser window.');
  return u.href;
}

/** Folder name for a cookie partition: `persist:acc-01H…` → `acc-01H…`. */
export function dataDirName(partition: string): string {
  const name = partition.replace(/^persist:/, '');
  if (!/^[\w-]{1,120}$/.test(name)) throw new AccError('INVALID_PROFILE', 'Unexpected profile partition name.');
  return name;
}

/** Command line for a chromeless app window. Arguments are passed as an array, never through a shell. */
export function browserArgs(o: { url: string; dataDir: string; bounds?: WindowBounds }): string[] {
  const args = [`--user-data-dir=${o.dataDir}`, `--app=${browserUrl(o.url)}`, '--no-first-run', '--no-default-browser-check'];
  if (o.bounds) {
    const b = o.bounds;
    args.push(`--window-size=${Math.round(b.width)},${Math.round(b.height)}`, `--window-position=${Math.round(b.x)},${Math.round(b.y)}`);
  }
  return args;
}

export type SpawnFn = (exe: string, args: string[]) => void;

const spawnDetached: SpawnFn = (exe, args) => {
  const child = spawn(exe, args, { detached: true, stdio: 'ignore' });
  child.on('error', (err) => console.error(`[browser] could not start ${exe}:`, err.message));
  child.unref();
};

export class BrowserLauncher {
  /** Replaced by the e2e test so nothing opens on screen. */
  spawn: SpawnFn = spawnDetached;
  find: () => BrowserInfo | null = () => findBrowser();
  private found: BrowserInfo | null = null;

  /** @param root folder that holds one browser data folder per profile partition */
  constructor(private readonly root: string) {}

  detect(): BrowserInfo | null {
    // Look again while nothing was found: the user may install Chrome or Edge later.
    if (!this.found) this.found = this.find();
    return this.found;
  }

  open(url: string, partition: string, bounds?: WindowBounds): BrowserInfo {
    const browser = this.detect();
    if (!browser) {
      throw new AccError('NO_BROWSER', 'No Chrome, Edge or Brave was found. Install one of them to use browser windows.');
    }
    const dataDir = path.join(this.root, dataDirName(partition));
    fs.mkdirSync(dataDir, { recursive: true });
    this.spawn(browser.path, browserArgs({ url, dataDir, ...(bounds ? { bounds } : {}) }));
    return browser;
  }
}
