// URL helpers shared by main and the shell.

/** Normalized identity of a chat page: scheme + host + path, no query/hash/trailing slash. */
export function chatKey(url: string): string {
  try {
    const u = new URL(url);
    const path = u.pathname.replace(/\/+$/, '');
    return `${u.protocol}//${u.host.toLowerCase()}${path}`;
  } catch {
    return url;
  }
}

export function isLoopbackUrl(url: string): boolean {
  try {
    const host = new URL(url).hostname.toLowerCase();
    return (
      host === 'localhost' ||
      host.endsWith('.localhost') ||
      host === '[::1]' ||
      host === '::1' ||
      /^127\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(host)
    );
  } catch {
    return false;
  }
}

export function hostOf(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return '';
  }
}

/** Approximate registrable domain: the last two labels (good enough for same-site checks here). */
export function baseDomain(hostname: string): string {
  const h = hostname.toLowerCase().replace(/\.$/, '');
  if (/^\d{1,3}(\.\d{1,3}){3}$/.test(h) || h.startsWith('[')) return h;
  const labels = h.split('.');
  return labels.slice(-2).join('.');
}

export function sameSite(a: string, b: string): boolean {
  try {
    return baseDomain(new URL(a).hostname) === baseDomain(new URL(b).hostname);
  } catch {
    return false;
  }
}

/**
 * Turns user input into an http(s) URL, or null. Bare hosts get https://, except loopback
 * hosts, which get http:// because local AI front-ends rarely serve TLS.
 */
export function normalizeHttpUrl(input: string): string | null {
  const raw = input.trim();
  if (!raw) return null;
  const hasScheme = /^[a-z][a-z0-9+.-]*:\/\//i.test(raw);
  let candidate = raw;
  if (!hasScheme) {
    const looksLocal = /^(localhost|127\.|\[::1\])/i.test(raw);
    candidate = `${looksLocal ? 'http' : 'https'}://${raw}`;
  }
  try {
    const u = new URL(candidate);
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return null;
    if (!u.hostname) return null;
    return u.toString();
  } catch {
    return null;
  }
}
