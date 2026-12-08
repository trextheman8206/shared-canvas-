// Pure header classification for the preflight check. Used by the Electron main process
// (and by the Phase 2 web route), and unit-tested on its own.

/** One source list per policy that contains a frame-ancestors directive. */
export function parseFrameAncestors(cspHeaders: string[]): string[][] {
  const lists: string[][] = [];
  for (const header of cspHeaders) {
    // A header may carry several comma-separated policies; each one is enforced.
    for (const policy of header.split(',')) {
      for (const directive of policy.split(';')) {
        const parts = directive.trim().split(/\s+/).filter(Boolean);
        if (parts[0]?.toLowerCase() === 'frame-ancestors') {
          lists.push(parts.slice(1));
          break; // only the first occurrence in a policy counts
        }
      }
    }
  }
  return lists;
}

function defaultPort(scheme: string): string {
  return scheme === 'https' || scheme === 'wss' ? '443' : '80';
}

/**
 * Does one frame-ancestors source allow `embedder` to frame `target`?
 * `embedder` null means "an unknown third-party page": only `*` allows that.
 */
export function sourceAllows(source: string, embedder: URL | null, target: URL): boolean {
  const s = source.trim().toLowerCase();
  if (s === "'none'") return false;
  if (s === '*') return embedder === null || embedder.protocol === 'http:' || embedder.protocol === 'https:';
  if (embedder === null) return false;
  if (s === "'self'") return embedder.origin === target.origin;

  const embedderScheme = embedder.protocol.slice(0, -1);
  if (/^[a-z][a-z0-9+.-]*:$/.test(s)) {
    const scheme = s.slice(0, -1);
    return scheme === embedderScheme || (scheme === 'http' && embedderScheme === 'https');
  }

  const m = s.match(/^(?:([a-z][a-z0-9+.-]*):\/\/)?([^/:]+)(?::(\d+|\*))?/);
  if (!m) return false;
  const scheme = m[1];
  const host = m[2] ?? '';
  const port = m[3];

  const wantScheme = scheme ?? target.protocol.slice(0, -1);
  const schemeOk = wantScheme === embedderScheme || (wantScheme === 'http' && embedderScheme === 'https');
  if (!schemeOk) return false;

  const embedderHost = embedder.hostname.toLowerCase();
  if (host.startsWith('*.')) {
    if (!embedderHost.endsWith(host.slice(1))) return false;
  } else if (host !== embedderHost) {
    return false;
  }

  const embedderPort = embedder.port || defaultPort(embedderScheme);
  if (port === '*') return true;
  return (port ?? defaultPort(wantScheme)) === embedderPort;
}

export function xfoAllows(xfo: string | null, embedder: URL | null, target: URL): boolean {
  if (!xfo) return true;
  const v = xfo.trim().toLowerCase();
  if (v === 'deny') return false;
  if (v === 'sameorigin') return embedder !== null && embedder.origin === target.origin;
  if (v.startsWith('allow-from')) return false; // obsolete; modern browsers treat it as unknown → we stay conservative
  return true; // invalid values are ignored by browsers
}

export interface FramingVerdict {
  frameable: boolean;
  cspFrameAncestors: string[] | null;
}

/** CSP frame-ancestors, when present in any policy, overrides X-Frame-Options. */
export function evaluateFraming(input: {
  xFrameOptions: string | null;
  csp: string[];
  embedderOrigin: string | null;
  targetUrl: string;
}): FramingVerdict {
  const target = new URL(input.targetUrl);
  const embedder = input.embedderOrigin ? new URL(input.embedderOrigin) : null;
  const lists = parseFrameAncestors(input.csp);
  if (lists.length > 0) {
    const frameable = lists.every((list) => list.some((src) => sourceAllows(src, embedder, target)));
    return { frameable, cspFrameAncestors: [...new Set(lists.flat())] };
  }
  return { frameable: xfoAllows(input.xFrameOptions, embedder, target), cspFrameAncestors: null };
}

/** A bot/anti-abuse challenge makes the result inconclusive rather than "broken". */
export function detectChallenge(status: number | null, header: (name: string) => string | null): boolean {
  if ((header('cf-mitigated') ?? '').toLowerCase() === 'challenge') return true;
  if (status === 403 || status === 503) {
    const server = (header('server') ?? '').toLowerCase();
    if (server.includes('cloudflare') || server.includes('ddos-guard')) return true;
  }
  return false;
}
