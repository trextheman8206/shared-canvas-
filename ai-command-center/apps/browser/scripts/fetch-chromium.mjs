// Downloads Google's official Chromium build for Windows x64 into .chromium/<revision>/chrome-win.
//   node scripts/fetch-chromium.mjs            the newest build
//   node scripts/fetch-chromium.mjs 1765862    a specific build
// Source: https://commondatastorage.googleapis.com/chromium-browser-snapshots/Win_x64/
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

const base = 'https://commondatastorage.googleapis.com/chromium-browser-snapshots/Win_x64';
const revision = process.argv[2] ?? (await (await fetch(`${base}/LAST_CHANGE`)).text()).trim();
if (!/^\d+$/.test(revision)) throw new Error(`Not a build number: ${revision}`);
const dir = path.resolve('.chromium', revision);
if (fs.existsSync(path.join(dir, 'chrome-win', 'chrome.exe'))) {
  console.log(`Chromium ${revision} is already in ${dir}`);
  process.exit(0);
}
fs.mkdirSync(dir, { recursive: true });
const zip = path.join(dir, 'chrome-win.zip');
console.log(`Downloading Chromium ${revision}…`);
const res = await fetch(`${base}/${revision}/chrome-win.zip`);
if (!res.ok) throw new Error(`Download failed: HTTP ${res.status}`);
fs.writeFileSync(zip, Buffer.from(await res.arrayBuffer()));
execFileSync('powershell.exe', ['-NoProfile', '-Command', `Expand-Archive -LiteralPath '${zip}' -DestinationPath '${dir}' -Force`], { stdio: 'inherit' });
fs.rmSync(zip);
console.log(`Chromium ${revision} is in ${path.join(dir, 'chrome-win')}`);
