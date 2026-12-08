import { app } from 'electron';
import path from 'node:path';

/** Runtime switches. Tests set ACC_HIDDEN/ACC_TEST/ACC_USER_DATA; dev can point ACC_SHELL_URL at `next dev`. */
export const env = {
  hidden: process.env.ACC_HIDDEN === '1',
  test: process.env.ACC_TEST === '1',
  shellUrl: process.env.ACC_SHELL_URL ?? null,
};

export const SHELL_ORIGIN = 'app://shell';
export const BG_COLOR = '#0f1014';

export function shellDir(): string {
  return process.env.ACC_SHELL_DIR ?? path.resolve(app.getAppPath(), '..', 'shell', 'out');
}

export function snapshotsDir(): string {
  return path.join(app.getPath('userData'), 'snapshots');
}

export function preloadPath(): string {
  return path.join(app.getAppPath(), 'dist', 'preload.js');
}
