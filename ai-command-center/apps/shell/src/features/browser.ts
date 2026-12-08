import { effectiveCapabilities, resolveEmbedMode, type BrowserInfo, type EmbedMode, type ID, type Provider } from '@acc/contracts';
import { getState, setState, useApp } from '@/core/store';
import { api } from '@/shared/api';
import { host } from '@/shared/host';
import { saveProvider } from './catalog';
import { showToast, toastError } from './toast';

// "Browser window" mode: a site that refuses sign-in inside embedded browsers (Google) opens in a
// real Chrome/Edge/Brave app window with its own sign-ins per profile. See main/browser-window.ts.

/** Short name for buttons: "Edge", "Chrome", "Brave", or "browser" when none was found. */
export function browserLabel(b: BrowserInfo | null = getState().browser): string {
  if (!b) return 'browser';
  return b.name === 'Microsoft Edge' ? 'Edge' : b.name === 'Google Chrome' ? 'Chrome' : 'Brave';
}

export function useBrowserLabel(): string {
  return browserLabel(useApp((s) => s.browser));
}

export async function detectBrowser(): Promise<void> {
  try {
    setState({ browser: await api('browser.detect') });
  } catch {
    setState({ browser: null });
  }
}

export function opensInBrowser(provider: Pick<Provider, 'capabilities' | 'capabilityOverride' | 'lastPreflight'>): boolean {
  return resolveEmbedMode(host().capabilities, provider).mode === 'browser';
}

/** Opens the tab's site in its browser window (a new window each time). */
export async function openInBrowser(tabId: ID): Promise<boolean> {
  try {
    const b = await api('browser.open', { tabId });
    setState({ browser: b });
    const tab = getState().tabs[tabId];
    const provider = getState().providers.find((p) => p.id === tab?.providerId);
    showToast(`Opened ${provider?.name ?? 'the site'} in its own ${browserLabel(b)} window.`, 'ok');
    return true;
  } catch (err) {
    toastError(err);
    return false;
  }
}

async function setEmbedMode(provider: Provider, embedMode: EmbedMode): Promise<boolean> {
  const saved = await saveProvider({
    id: provider.id,
    name: provider.name,
    homeUrl: provider.homeUrl,
    color: provider.color,
    capabilityOverride: { ...(provider.capabilityOverride ?? {}), embedMode },
  });
  return !!saved;
}

/** From the "sign-in refused" card: this AI runs in a browser window from now on. */
export async function switchToBrowser(providerId: ID, tabId: ID): Promise<void> {
  const provider = getState().providers.find((p) => p.id === providerId);
  if (!provider) return;
  if (effectiveCapabilities(provider).embedMode !== 'browser' && !(await setEmbedMode(provider, 'browser'))) return;
  await openInBrowser(tabId);
}

/** Back to a view inside the app. */
export async function switchToApp(providerId: ID): Promise<void> {
  const provider = getState().providers.find((p) => p.id === providerId);
  if (provider) await setEmbedMode(provider, 'native');
}
