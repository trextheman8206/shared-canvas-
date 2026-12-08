import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import { BrowserLauncher, browserArgs, browserUrl, dataDirName, findBrowser } from './browser-window';

const env = { ProgramFiles: 'C:\\Program Files', 'ProgramFiles(x86)': 'C:\\Program Files (x86)', LOCALAPPDATA: 'C:\\Users\\u\\AppData\\Local' };
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const CHROME_USER = 'C:\\Users\\u\\AppData\\Local\\Google\\Chrome\\Application\\chrome.exe';

describe('browser windows', () => {
  it('prefers Chrome, then Edge, then Brave, and finds per-user installs', () => {
    expect(findBrowser((p) => p === EDGE, 'win32', env)).toEqual({ name: 'Microsoft Edge', path: EDGE });
    expect(findBrowser((p) => p === EDGE || p === CHROME_USER, 'win32', env)).toEqual({ name: 'Google Chrome', path: CHROME_USER });
    expect(findBrowser(() => false, 'win32', env)).toBeNull();
  });

  it('builds a chromeless app window with its own data folder, never through a shell', () => {
    const args = browserArgs({ url: 'https://gemini.google.com/app', dataDir: 'D:\\data\\acc-01', bounds: { x: 10.4, y: 20, width: 1200, height: 800 } });
    expect(args).toEqual([
      '--user-data-dir=D:\\data\\acc-01',
      '--app=https://gemini.google.com/app',
      '--no-first-run',
      '--no-default-browser-check',
      '--window-size=1200,800',
      '--window-position=10,20',
    ]);
    // Spaces and quotes are percent-encoded, so the URL stays one argument.
    expect(browserUrl('https://x.test/a b"c')).toBe('https://x.test/a%20b%22c');
  });

  it('only opens web pages and plain partition names', () => {
    expect(() => browserUrl('file:///C:/Windows/system32/calc.exe')).toThrow(/web pages/);
    expect(() => browserUrl('javascript:alert(1)')).toThrow();
    expect(() => browserUrl('not a url')).toThrow(/not valid/);
    expect(dataDirName('persist:acc-01JABC')).toBe('acc-01JABC');
    expect(() => dataDirName('persist:../../evil')).toThrow();
  });

  it('launches the found browser and explains when there is none', () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'acc-browser-'));
    try {
      const launcher = new BrowserLauncher(root);
      const calls: Array<{ exe: string; args: string[] }> = [];
      launcher.spawn = (exe, args) => calls.push({ exe, args });
      launcher.find = () => null;
      expect(() => launcher.open('https://gemini.google.com/app', 'persist:acc-01')).toThrow(/No Chrome, Edge or Brave/);
      launcher.find = () => ({ name: 'Microsoft Edge', path: EDGE });
      expect(launcher.open('https://gemini.google.com/app', 'persist:acc-01').name).toBe('Microsoft Edge');
      expect(calls[0]?.exe).toBe(EDGE);
      expect(calls[0]?.args[0]).toBe(`--user-data-dir=${path.join(root, 'acc-01')}`);
      expect(fs.existsSync(path.join(root, 'acc-01'))).toBe(true);
    } finally {
      fs.rmSync(root, { recursive: true, force: true });
    }
  });
});
