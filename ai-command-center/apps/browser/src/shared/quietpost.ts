// Sign in with Quiet Post instead of Gmail: the browser fills your Quiet Post address into a
// site's "continue with email" box, then Quiet Post hands over the sign-in code (or link) that
// arrives, so you can paste it without switching apps.
//
// The browser and Quiet Post talk through Chromium native messaging: Quiet Post registers a
// small helper (HKCU\Software\Chromium\NativeMessagingHosts\com.quietpost.signin) that only this
// extension may start. No network port, no password, and Quiet Post decides what it shares:
// only recent sign-in codes and links, never whole emails.
//
// Protocol (one JSON request, one JSON reply):
//   {"type":"ping"}
//     → {"ok":true,"app":"Quiet Post","version":"…","addresses":["you@your-domain", …]}
//   {"type":"signin-messages","since":<epoch ms>,"limit":10}
//     → {"ok":true,"messages":[{"id","from","to","subject","receivedAt","codes":["123456"],"links":["https://…"]}]}
//   failures → {"ok":false,"error":"…"}

export const QUIETPOST_HOST = 'com.quietpost.signin';

export interface QuietpostStatus {
  connected: boolean;
  version: string | null;
  /** Addresses Quiet Post can receive internet mail at (empty until a public address is set up). */
  addresses: string[];
  error: string | null;
}

export interface SigninMessage {
  id: string;
  from: string;
  to: string;
  subject: string;
  receivedAt: number;
  codes: string[];
  links: string[];
}

type Reply = { ok: true; [k: string]: unknown } | { ok: false; error: string };

async function ask(message: Record<string, unknown>): Promise<Reply> {
  try {
    const reply = (await chrome.runtime.sendNativeMessage(QUIETPOST_HOST, message)) as Reply | undefined;
    return reply ?? { ok: false, error: 'Quiet Post sent no answer.' };
  } catch (err) {
    const text = err instanceof Error ? err.message : String(err);
    return { ok: false, error: /not found|not registered|Specified native messaging host/i.test(text) ? 'not-installed' : text };
  }
}

export async function quietpostStatus(): Promise<QuietpostStatus> {
  const r = await ask({ type: 'ping' });
  if (!r.ok) return { connected: false, version: null, addresses: [], error: r.error };
  const addresses = Array.isArray(r['addresses']) ? (r['addresses'] as unknown[]).filter((a): a is string => typeof a === 'string') : [];
  return { connected: true, version: typeof r['version'] === 'string' ? r['version'] : null, addresses, error: null };
}

/** Sign-in emails Quiet Post received after `since` (newest first). */
export async function signinMessages(since: number): Promise<SigninMessage[]> {
  const r = await ask({ type: 'signin-messages', since, limit: 10 });
  if (!r.ok || !Array.isArray(r['messages'])) return [];
  const str = (v: unknown) => (typeof v === 'string' ? v : '');
  const list = (v: unknown) => (Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : []);
  return (r['messages'] as Array<Record<string, unknown>>)
    .map((m) => ({
      id: str(m['id']),
      from: str(m['from']),
      to: str(m['to']),
      subject: str(m['subject']),
      receivedAt: typeof m['receivedAt'] === 'number' ? m['receivedAt'] : 0,
      codes: list(m['codes']).filter((c) => /^[A-Za-z0-9-]{4,12}$/.test(c)),
      links: list(m['links']).filter((l) => /^https:\/\//i.test(l)),
    }))
    .filter((m) => m.id && (m.codes.length || m.links.length))
    .sort((a, b) => b.receivedAt - a.receivedAt);
}
