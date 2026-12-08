// Bundles the Electron main process and the shell preload with esbuild.
// better-sqlite3 stays external: it loads its Node-API binary at runtime.
import { build } from 'esbuild';

const common = {
  bundle: true,
  platform: 'node',
  target: 'node24',
  format: 'cjs',
  sourcemap: true,
  logLevel: 'info',
};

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
