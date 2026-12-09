// Downloads uBlock Origin Lite (the Manifest V3 uBlock Origin, GPL-3.0, https://github.com/uBlockOrigin/uBOL-home)
// for Chromium from its official GitHub release, and unpacks it into .ublock/<version>/ (not committed).
// The browser loads it next to AI Command Center as its ad blocker.
//   node scripts/fetch-ublock.mjs [version]     (default: the latest release)
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

const want = process.argv[2];
const api = `https://api.github.com/repos/uBlockOrigin/uBOL-home/releases/${want ? `tags/${want}` : 'latest'}`;
const rel = await (await fetch(api, { headers: { 'User-Agent': 'acc-browser-build', Accept: 'application/vnd.github+json' } })).json();
const asset = rel.assets?.find((a) => /^uBOLite_.*\.chromium\.zip$/.test(a.name));
if (!asset) throw new Error(`No Chromium build in uBOL release ${rel.tag_name ?? want}.`);

const dir = path.join('.ublock', rel.tag_name);
if (fs.existsSync(path.join(dir, 'manifest.json'))) {
  console.log(`uBlock Origin Lite ${rel.tag_name} is already in ${dir}`);
  process.exit(0);
}
fs.mkdirSync(dir, { recursive: true });
const zip = path.join('.ublock', asset.name);
console.log(`Downloading ${asset.name} (${(asset.size / 1048576).toFixed(1)} MB) from GitHub…`);
const res = await fetch(asset.browser_download_url, { headers: { 'User-Agent': 'acc-browser-build' } });
if (!res.ok) throw new Error(`Download failed: ${res.status}`);
fs.writeFileSync(zip, Buffer.from(await res.arrayBuffer()));
if (fs.statSync(zip).size !== asset.size) throw new Error('The download is incomplete.');
// Windows' own tar unpacks zips.
execFileSync('tar', ['-xf', zip, '-C', dir], { stdio: 'inherit' });
fs.rmSync(zip);
if (!fs.existsSync(path.join(dir, 'manifest.json'))) throw new Error('No manifest.json in the download.');
console.log(`uBlock Origin Lite ${rel.tag_name} ready in ${dir}`);
