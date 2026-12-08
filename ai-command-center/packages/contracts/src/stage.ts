import type { EmbedMode, PreflightResult, Provider, ProviderCapabilities } from './domain';
import type { HostCapabilities, ViewLifecycle } from './view-host';
import { isLoopbackUrl } from './url';

// Fallback Engine: every pane resolves to exactly one stage state, so a pane is never a
// blank white rectangle.

export type StageState =
  | { kind: 'loading' }
  | { kind: 'live' }
  | { kind: 'hibernated'; snapshotUrl: string | null }
  | { kind: 'external'; reason: 'provider-setting' | 'not-frameable' }
  | { kind: 'browser' }
  | { kind: 'auth-blocked'; url: string }
  | {
      kind: 'load-failed';
      code: number;
      description: string;
      url: string;
      isLoopback: boolean;
      retryInMs: number | null;
    }
  | { kind: 'crashed'; reason: string };

export interface StageInputs {
  embedMode: EmbedMode;
  externalReason?: 'provider-setting' | 'not-frameable';
  lifecycle: ViewLifecycle | 'none';
  authBlockedUrl: string | null;
  crashedReason: string | null;
  loadError: { code: number; description: string; url: string; retryInMs: number | null } | null;
  snapshotUrl: string | null;
}

export function deriveStageState(i: StageInputs): StageState {
  if (i.embedMode === 'external') return { kind: 'external', reason: i.externalReason ?? 'provider-setting' };
  if (i.embedMode === 'browser') return { kind: 'browser' };
  if (i.authBlockedUrl) return { kind: 'auth-blocked', url: i.authBlockedUrl };
  if (i.crashedReason) return { kind: 'crashed', reason: i.crashedReason };
  if (i.loadError) {
    return {
      kind: 'load-failed',
      code: i.loadError.code,
      description: i.loadError.description,
      url: i.loadError.url,
      isLoopback: isLoopbackUrl(i.loadError.url),
      retryInMs: i.loadError.retryInMs,
    };
  }
  if (i.lifecycle === 'hibernated') return { kind: 'hibernated', snapshotUrl: i.snapshotUrl };
  if (i.lifecycle === 'active' || i.lifecycle === 'background') return { kind: 'live' };
  return { kind: 'loading' };
}

/** User overrides win over curated/detected capabilities. */
export function effectiveCapabilities(p: Pick<Provider, 'capabilities' | 'capabilityOverride'>): ProviderCapabilities {
  return { ...p.capabilities, ...(p.capabilityOverride ?? {}) };
}

/**
 * Desktop hosts load providers as top-level views, so framing headers don't matter there.
 * A web host can only iframe providers the preflight says are frameable.
 */
export function resolveEmbedMode(
  host: Pick<HostCapabilities, 'nativeTopLevel'>,
  provider: Pick<Provider, 'capabilities' | 'capabilityOverride' | 'lastPreflight'>,
  preflight: PreflightResult | null = provider.lastPreflight,
): { mode: EmbedMode; reason?: 'provider-setting' | 'not-frameable' } {
  const caps = effectiveCapabilities(provider);
  if (caps.embedMode === 'external') return { mode: 'external', reason: 'provider-setting' };
  // Only the desktop host can start a browser; the web build falls back to the launcher card.
  if (caps.embedMode === 'browser') return host.nativeTopLevel ? { mode: 'browser' } : { mode: 'external', reason: 'provider-setting' };
  if (host.nativeTopLevel) return { mode: 'native' };
  if (preflight && preflight.reachable && preflight.frameable && !preflight.challenge) return { mode: 'iframe' };
  return { mode: 'external', reason: 'not-frameable' };
}

/** Human text for Chromium net error codes we expect to see. */
export function describeLoadError(code: number, fallback: string): string {
  switch (code) {
    case -102:
      return 'The connection was refused.';
    case -105:
      return "The address couldn't be found (DNS).";
    case -106:
      return "You're offline.";
    case -118:
    case -7:
      return 'The connection timed out.';
    case -200:
    case -201:
    case -202:
      return "The site's security certificate isn't valid.";
    case -21:
      return 'The network changed while loading.';
    default:
      return fallback || `Load failed (${code}).`;
  }
}
