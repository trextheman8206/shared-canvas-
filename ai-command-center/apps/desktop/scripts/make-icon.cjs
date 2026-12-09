// Renders the app icon (assets/icon.png, 512x512) from inline SVG in a hidden offscreen window.
// Run with: npx electron scripts/make-icon.cjs   (from apps/desktop). The PNG is committed, so
// packaging never needs this script; electron-builder turns the PNG into the Windows .ico.
const { app, BrowserWindow } = require('electron');
const fs = require('node:fs');
const path = require('node:path');

const SIZE = 512;
const SVG = `
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#93b5ff"/>
      <stop offset="1" stop-color="#5b86e5"/>
    </linearGradient>
  </defs>
  <rect x="16" y="16" width="480" height="480" rx="108" fill="#14151b"/>
  <rect x="17.5" y="17.5" width="477" height="477" rx="106.5" fill="none" stroke="#343747" stroke-width="3"/>
  <path fill="url(#g)" d="M160 112H352A64 64 0 0 1 416 176V280A64 64 0 0 1 352 344H228L148 404L160 344A64 64 0 0 1 96 280V176A64 64 0 0 1 160 112Z"/>
  <g fill="none" stroke="#14151b" stroke-width="30" stroke-linecap="round" stroke-linejoin="round">
    <polyline points="178,186 232,228 178,270"/>
    <line x1="258" y1="270" x2="334" y2="270"/>
  </g>
</svg>`;

app.disableHardwareAcceleration();
setTimeout(() => {
  console.error('Timed out waiting for a frame');
  app.exit(1);
}, 20_000).unref();

app.whenReady().then(async () => {
  const win = new BrowserWindow({
    show: false,
    width: SIZE,
    height: SIZE,
    transparent: true,
    frame: false,
    backgroundColor: '#00000000',
    webPreferences: { offscreen: true },
  });
  win.webContents.setFrameRate(5);
  let loaded = false;
  win.webContents.on('paint', (_e, _dirty, image) => {
    // Wait for a full-size frame painted after the page finished loading.
    const { width, height } = image.getSize();
    if (!loaded || width < SIZE || height < SIZE) return;
    const out = path.join(__dirname, '..', 'assets', 'icon.png');
    fs.mkdirSync(path.dirname(out), { recursive: true });
    fs.writeFileSync(out, image.resize({ width: SIZE, height: SIZE, quality: 'best' }).toPNG());
    console.log(`Wrote ${out} (${width}x${height} frame)`);
    app.exit(0);
  });
  const html = `<html><body style="margin:0;background:transparent;overflow:hidden">${SVG}</body></html>`;
  await win.loadURL(`data:text/html;charset=utf-8,${encodeURIComponent(html)}`);
  loaded = true;
  win.webContents.invalidate();
});
