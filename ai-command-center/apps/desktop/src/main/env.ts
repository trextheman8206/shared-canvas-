import { app } from 'electron';
import path from 'node:path';

/**
 * Runtime switches. Tests set ACC_HIDDEN/ACC_TEST/ACC_USER_DATA; dev can point ACC_SHELL_URL at `next dev`.
 * An installed (packaged) app ignores the developer switches: it always loads its own UI from the
 * asar and never exposes test hooks. ACC_HIDDEN and ACC_USER_DATA still work there.
 */
const dev = !app.isPackaged;
export const env = {
  hidden: process.env.ACC_HIDDEN === '1',
  test: dev && process.env.ACC_TEST === '1',
  shellUrl: dev ? (process.env.ACC_SHELL_URL ?? null) : null,
};

export const SHELL_ORIGIN = 'app://shell';
export const BG_COLOR = '#0f1014';

/** The built shell UI. build.mjs copies it into dist/shell, which is what the installer ships. */
export function shellDir(): string {
  return (dev && process.env.ACC_SHELL_DIR) || path.join(app.getAppPath(), 'dist', 'shell');
}

export function snapshotsDir(): string {
  return path.join(app.getPath('userData'), 'snapshots');
}

export function preloadPath(): string {
  return path.join(app.getAppPath(), 'dist', 'preload.js');
}
