// Bundles the Electron main process and the shell preload with esbuild, then copies the built
// shell UI (apps/shell/out) into dist/shell so the app and the installer carry one folder.
// better-sqlite3 stays external: it loads its Node-API binary at runtime.
import { build } from 'esbuild';
import fs from 'node:fs';
import path from 'node:path';

const common = {
  bundle: true,
  platform: 'node',
  target: 'node24',
  format: 'cjs',
  sourcemap: true,
  logLevel: 'info',
};

fs.rmSync('dist', { recursive: true, force: true });

await Promise.all([
  build({
    ...common,
    entryPoints: ['src/main/index.ts'],
    outfile: 'dist/main.js',
    external: ['electron', 'better-sqlite3'],
  }),
  build({
    ...common,
    entryPoints: ['src/preload/shell.ts'],
    outfile: 'dist/preload.js',
    external: ['electron'],
  }),
]);

const shellOut = path.resolve('..', 'shell', 'out');
if (fs.existsSync(path.join(shellOut, 'index.html'))) {
  fs.cpSync(shellOut, path.join('dist', 'shell'), { recursive: true });
  console.log('Copied the shell UI into dist/shell');
} else {
  console.warn('apps/shell/out is missing: run `npm run build` from the repo root to build the UI first.');
}
