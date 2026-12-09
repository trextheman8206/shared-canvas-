// Builds the AI Command Center extension into dist/extension: bundles the background worker, the
// side panel, the new-tab page and the offscreen helper with esbuild, then copies the static files
// (manifest, HTML, styles, icons).
import { build } from 'esbuild';
import fs from 'node:fs';
import path from 'node:path';

const out = path.join('dist', 'extension');
fs.rmSync('dist', { recursive: true, force: true });
fs.mkdirSync(out, { recursive: true });

await build({
  entryPoints: {
    background: 'src/background.ts',
    sidepanel: 'src/sidepanel/main.tsx',
    newtab: 'src/newtab/main.tsx',
    hub: 'src/hub/main.tsx',
    offscreen: 'src/offscreen.ts',
    startup: 'src/startup.ts',
  },
  outdir: out,
  bundle: true,
  format: 'esm',
  platform: 'browser',
  target: 'chrome120',
  jsx: 'automatic',
  minify: true,
  legalComments: 'none',
  define: { 'process.env.NODE_ENV': '"production"' },
  logLevel: 'info',
});

fs.cpSync('static', out, { recursive: true });
console.log(`Extension ready in ${out}`);
