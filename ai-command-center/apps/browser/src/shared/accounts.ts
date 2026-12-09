// Several accounts for every site: each account is its own Chromium profile (its own sign-ins and
// cookies), all inside AI Command Center Browser's user-data folder: Main ("Default"), Account 2
// ("Profile 2"), and so on. The extension asks the app's launcher (a native messaging helper,
// com.aicommandcenter.browser) to list accounts, add or rename one, and open a page in one.
//
// Protocol (one JSON request, one JSON reply):
//   {"type":"accounts"}                → {"ok":true,"accounts":[{"dir":"Default","name":"Main"}, …]}
//   {"type":"add","name"?:string}      → {"ok":true,"account":{"dir":"Profile 2","name":"Account 2"}}
//   {"type":"rename","dir","name"}     → {"ok":true}
//   {"type":"open","dir","url"?}       → {"ok":true}   (opens a window in that account)

export const BROWSER_HOST = 'com.aicommandcenter.browser';

export interface Account {
  dir: string;
  name: string;
}

type Reply = { ok: true; [k: string]: unknown } | { ok: false; error: string };

export async function hostName(): Promise<string> {
  const { settings } = (await chrome.storage.local.get('settings')) as { settings?: { accountsHost?: string } };
  const name = settings?.accountsHost;
  return name && /^[a-z0-9_.]+$/.test(name) ? name : BROWSER_HOST;
}

export async function call(message: Record<string, unknown>): Promise<Reply> {
  try {
    const reply = (await chrome.runtime.sendNativeMessage(await hostName(), message)) as Reply | undefined;
    return reply ?? { ok: false, error: 'No answer.' };
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : String(err) };
  }
}

const isAccount = (a: unknown): a is Account =>
  typeof a === 'object' && a !== null && typeof (a as Account).dir === 'string' && typeof (a as Account).name === 'string';

export async function listAccounts(): Promise<{ accounts: Account[]; error: string | null }> {
  const r = await call({ type: 'accounts' });
  if (!r.ok) return { accounts: [], error: r.error };
  return { accounts: Array.isArray(r['accounts']) ? (r['accounts'] as unknown[]).filter(isAccount) : [], error: null };
}

export async function addAccount(name?: string): Promise<Account | null> {
  const r = await call({ type: 'add', ...(name ? { name } : {}) });
  return r.ok && isAccount(r['account']) ? r['account'] : null;
}

export async function renameAccount(dir: string, name: string): Promise<boolean> {
  return (await call({ type: 'rename', dir, name })).ok;
}

/** Opens a window in that account, on `url` (or its start page). */
export async function openInAccount(dir: string, url?: string): Promise<boolean> {
  return (await call({ type: 'open', dir, ...(url ? { url } : {}) })).ok;
}

/** Which account this window belongs to (the launcher tells each account's first page; Main otherwise). */
export async function myAccountDir(): Promise<string> {
  const { account } = (await chrome.storage.local.get('account')) as { account?: string };
  return account ?? 'Default';
}

export type PanelSideChoice = 'left' | 'right';

/** Which side the panel is set to (null when the launcher can't be reached). */
export async function getPanelSide(): Promise<PanelSideChoice | null> {
  const r = await call({ type: 'ui' });
  return r.ok && (r['panelSide'] === 'left' || r['panelSide'] === 'right') ? r['panelSide'] : null;
}

/**
 * Chromium only changes the panel's side while it's closed, so the launcher remembers the choice,
 * closes the browser (it keeps your tabs), sets it in every account, and opens the browser again.
 */
export async function setPanelSide(side: PanelSideChoice, restartNow: boolean): Promise<string | null> {
  const r = await call({ type: 'panel-side', side, restart: restartNow });
  return r.ok ? null : r.error;
}
