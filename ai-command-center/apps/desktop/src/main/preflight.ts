import { detectChallenge, evaluateFraming, normalizeHttpUrl, type PreflightResult } from '@acc/contracts';

// Header preflight for provider URLs. Runs in main with Node's fetch: no cookies, so it
// measures the public response. Framing only matters for the Phase 2 web build; on desktop
// the useful part is reachability (is the local AI server up? does DNS resolve?).

const MAX_REDIRECTS = 5;
const TIMEOUT_MS = 8000;

function errorCode(err: unknown): string {
  const e = err as { name?: string; code?: string; cause?: { code?: string; message?: string }; message?: string };
  if (e?.name === 'TimeoutError' || e?.name === 'AbortError') return 'TIMEOUT';
  const code = e?.cause?.code ?? e?.code;
  if (code) {
    if (/CERT|SSL|TLS/i.test(code)) return 'TLS';
    return code;
  }
  return e?.cause?.message ?? e?.message ?? 'UNKNOWN';
}

export async function runPreflight(rawUrl: string, userAgent: string): Promise<PreflightResult> {
  const start = normalizeHttpUrl(rawUrl);
  const base: PreflightResult = {
    url: rawUrl,
    finalUrl: rawUrl,
    status: null,
    reachable: false,
    xFrameOptions: null,
    cspFrameAncestors: null,
    frameable: false,
    challenge: false,
    error: null,
    checkedAt: Date.now(),
  };
  if (!start) return { ...base, error: 'INVALID_URL' };

  let current = start;
  try {
    for (let hop = 0; hop <= MAX_REDIRECTS; hop++) {
      const res = await fetch(current, {
        method: 'GET',
        redirect: 'manual',
        headers: { accept: 'text/html,application/xhtml+xml;q=0.9,*/*;q=0.8', 'user-agent': userAgent },
        signal: AbortSignal.timeout(TIMEOUT_MS),
      });
      const location = res.headers.get('location');
      if (res.status >= 300 && res.status < 400 && location) {
        await res.body?.cancel();
        current = new URL(location, current).toString();
        continue;
      }
      const header = (name: string) => res.headers.get(name);
      const csp = header('content-security-policy');
      const verdict = evaluateFraming({
        xFrameOptions: header('x-frame-options'),
        csp: csp ? [csp] : [],
        embedderOrigin: null,
        targetUrl: current,
      });
      await res.body?.cancel();
      return {
        ...base,
        url: start,
        finalUrl: current,
        status: res.status,
        reachable: true,
        xFrameOptions: header('x-frame-options'),
        cspFrameAncestors: verdict.cspFrameAncestors,
        frameable: verdict.frameable,
        challenge: detectChallenge(res.status, header),
        checkedAt: Date.now(),
      };
    }
    return { ...base, url: start, finalUrl: current, error: 'TOO_MANY_REDIRECTS', checkedAt: Date.now() };
  } catch (err) {
    return { ...base, url: start, finalUrl: current, error: errorCode(err), checkedAt: Date.now() };
  }
}
