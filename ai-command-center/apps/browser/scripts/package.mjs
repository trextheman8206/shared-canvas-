// Puts the app together in release/app: the built extension, the launcher exe (compiled from
// launcher/Launcher.cs with the C# compiler that ships with Windows), its icon, and the
// update/uninstall scripts. Chromium itself is copied in by scripts/install.ps1.
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

const app = path.join('release', 'app');
fs.rmSync('release', { recursive: true, force: true });
fs.mkdirSync(app, { recursive: true });

/** Windows .ico with PNG images inside (supported since Windows Vista). */
function writeIco(pngs, file) {
  const header = Buffer.alloc(6);
  header.writeUInt16LE(0, 0);
  header.writeUInt16LE(1, 2);
  header.writeUInt16LE(pngs.length, 4);
  const entries = [];
  let offset = 6 + 16 * pngs.length;
  for (const { size, data } of pngs) {
    const e = Buffer.alloc(16);
    e.writeUInt8(size >= 256 ? 0 : size, 0);
    e.writeUInt8(size >= 256 ? 0 : size, 1);
    e.writeUInt16LE(1, 4); // planes
    e.writeUInt16LE(32, 6); // bits per pixel
    e.writeUInt32LE(data.length, 8);
    e.writeUInt32LE(offset, 12);
    offset += data.length;
    entries.push(e);
  }
  fs.writeFileSync(file, Buffer.concat([header, ...entries, ...pngs.map((p) => p.data)]));
}
const ico = path.join('release', 'icon.ico');
writeIco(
  [
    { size: 256, data: fs.readFileSync('assets/icon256.png') },
    ...[48, 32, 16].map((size) => ({ size, data: fs.readFileSync(`static/icons/icon${size}.png`) })),
  ],
  ico,
);
fs.copyFileSync(ico, path.join(app, 'icon.ico'));

const csc = path.join(process.env.WINDIR ?? 'C:\\Windows', 'Microsoft.NET', 'Framework64', 'v4.0.30319', 'csc.exe');
if (!fs.existsSync(csc)) throw new Error(`C# compiler not found at ${csc}`);
execFileSync(
  csc,
  ['/nologo', '/target:winexe', '/optimize+', `/win32icon:${ico}`, `/out:${path.join(app, 'AI Command Center Browser.exe')}`, '/r:System.Windows.Forms.dll', '/r:System.Web.Extensions.dll', '/r:System.Management.dll', '/r:System.Security.dll', path.join('launcher', 'Launcher.cs'), path.join('launcher', 'IconPatch.cs'), path.join('launcher', 'Accounts.cs'), path.join('launcher', 'PanelSide.cs'), path.join('launcher', 'Sessions.cs'), path.join('launcher', 'Cloud.cs'), path.join('launcher', 'Bridge.cs'), path.join('launcher', 'Files.cs'), path.join('launcher', 'Browsers.cs')],
  { stdio: 'inherit' },
);

fs.cpSync(path.join('dist', 'extension'), path.join(app, 'extension'), { recursive: true });
// The ad blocker: uBlock Origin Lite (GPL-3.0), from scripts/fetch-ublock.mjs. Kept in a folder with a
// fixed name so Chromium gives it the same id after every update (its settings stay).
const ublock = fs.existsSync('.ublock') ? fs.readdirSync('.ublock').filter((d) => fs.existsSync(path.join('.ublock', d, 'manifest.json'))).sort().pop() : null;
if (ublock) fs.cpSync(path.join('.ublock', ublock), path.join(app, 'ublock'), { recursive: true });
else console.warn('No ad blocker: run node scripts/fetch-ublock.mjs to add uBlock Origin Lite.');
for (const f of ['update-chromium.ps1', 'uninstall.ps1']) fs.copyFileSync(path.join('scripts', f), path.join(app, f));
fs.copyFileSync(path.join('launcher', 'start.html'), path.join(app, 'start.html'));

const revision = fs.readdirSync('.chromium').filter((d) => /^\d+$/.test(d)).sort((a, b) => Number(a) - Number(b)).pop();
if (!revision) throw new Error('No Chromium in .chromium/ (npm run fetch-chromium -w @acc/browser).');
const manifest = JSON.parse(fs.readFileSync(path.join('static', 'manifest.json'), 'utf8'));
fs.writeFileSync(path.join(app, 'version.json'), JSON.stringify({ app: manifest.version, chromiumRevision: Number(revision) }, null, 2));
fs.writeFileSync(path.join('release', 'chromium-path.txt'), path.resolve('.chromium', revision, 'chrome-win'));
console.log(`App ready in ${app} (Chromium ${revision})`);
