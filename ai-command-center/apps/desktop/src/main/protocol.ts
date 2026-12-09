import { protocol } from 'electron';
import fs from 'node:fs';
import path from 'node:path';
import type { SnapshotStore } from './views/snapshots';

// app://shell/...        → the Next.js static export (default session only; provider partitions can't reach it)
// acc-snapshot://snap/…  → hibernation snapshots

export function registerSchemes(): void {
  protocol.registerSchemesAsPrivileged([
    { scheme: 'app', privileges: { standard: true, secure: true, supportFetchAPI: true, codeCache: true } },
    { scheme: 'acc-snapshot', privileges: { standard: true, secure: true, supportFetchAPI: true } },
  ]);
}

const MIME: Record<string, string> = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.txt': 'text/plain; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.ico': 'image/x-icon',
  '.webp': 'image/webp',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.map': 'application/json; charset=utf-8',
};

export const SHELL_CSP = [
  "default-src 'self'",
  // Next's static export bootstraps with inline scripts; the shell loads no remote code.
  "script-src 'self' 'unsafe-inline'",
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob: acc-snapshot: https: http:",
  "font-src 'self' data:",
  "connect-src 'self'",
  "object-src 'none'",
  "base-uri 'none'",
  "frame-src 'none'",
  "form-action 'none'",
].join('; ');

function resolveShellFile(root: string, pathname: string): string | null {
  let rel = decodeURIComponent(pathname);
  if (rel.endsWith('/')) rel += 'index.html';
  const candidates = path.extname(rel) ? [rel] : [`${rel}.html`, `${rel}/index.html`];
  for (const c of candidates) {
    const file = path.normalize(path.join(root, c));
    if (!file.startsWith(root + path.sep)) return null; // path traversal
    if (fs.existsSync(file) && fs.statSync(file).isFile()) return file;
  }
  return null;
}

export function registerProtocols(shellRoot: string, snapshots: SnapshotStore): void {
  const root = path.resolve(shellRoot);

  protocol.handle('app', async (req) => {
    const url = new URL(req.url);
    if (url.host !== 'shell') return new Response('Not found', { status: 404 });
    const file = resolveShellFile(root, url.pathname) ?? resolveShellFile(root, '/404.html');
    if (!file) return new Response('Shell not built. Run `npm run build`.', { status: 404 });
    const ext = path.extname(file).toLowerCase();
    const headers: Record<string, string> = { 'content-type': MIME[ext] ?? 'application/octet-stream' };
    if (ext === '.html') headers['content-security-policy'] = SHELL_CSP;
    return new Response(await fs.promises.readFile(file), { status: 200, headers });
  });

  protocol.handle('acc-snapshot', async (req) => {
    const url = new URL(req.url);
    const file = url.host === 'snap' ? snapshots.resolveRequest(url.pathname) : null;
    if (!file) return new Response('Not found', { status: 404 });
    return new Response(await fs.promises.readFile(file), {
      status: 200,
      headers: { 'content-type': 'image/jpeg', 'cache-control': 'no-store' },
    });
  });
}
