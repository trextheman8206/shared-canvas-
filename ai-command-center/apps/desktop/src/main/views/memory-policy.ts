// Pure Memory Guard policy (no Electron imports) so it can be unit-tested.

export interface GuardCandidate {
  tabId: string;
  state: 'active' | 'background';
  backgroundSince: number;
  lastInputAt: number;
  keepAlive: boolean;
  audible: boolean;
  loading: boolean;
  pendingDispatch: boolean;
  memoryMB: number;
}

export interface GuardPolicy {
  idleMinutes: number | null;
  maxLiveViews: number;
  memoryBudgetMB: number;
  /** A tab must have been in the background this long before the guard touches it. */
  graceMs: number;
  /** ...and untouched by the user for this long. */
  inputGraceMs: number;
}

export const DEFAULT_GRACE = { graceMs: 60_000, inputGraceMs: 120_000 } as const;

/**
 * Returns the tab ids to hibernate, least recently used first.
 * Rules: idle timeout, then live-view count, then memory budget. Active (visible) tabs are never chosen.
 */
export function pickHibernations(views: readonly GuardCandidate[], p: GuardPolicy, now: number): string[] {
  const eligible = views
    .filter(
      (v) =>
        v.state === 'background' &&
        !v.keepAlive &&
        !v.audible &&
        !v.loading &&
        !v.pendingDispatch &&
        now - v.backgroundSince >= p.graceMs &&
        now - v.lastInputAt >= p.inputGraceMs,
    )
    .sort((a, b) => a.backgroundSince - b.backgroundSince);

  const chosen = new Set<string>();

  if (p.idleMinutes !== null) {
    const idleMs = p.idleMinutes * 60_000;
    for (const v of eligible) if (now - v.backgroundSince >= idleMs) chosen.add(v.tabId);
  }

  let live = views.length - chosen.size;
  for (const v of eligible) {
    if (live <= p.maxLiveViews) break;
    if (!chosen.has(v.tabId)) {
      chosen.add(v.tabId);
      live--;
    }
  }

  let used = views.filter((v) => !chosen.has(v.tabId)).reduce((sum, v) => sum + v.memoryMB, 0);
  for (const v of eligible) {
    if (used <= p.memoryBudgetMB) break;
    if (!chosen.has(v.tabId)) {
      chosen.add(v.tabId);
      used -= v.memoryMB;
    }
  }

  return eligible.filter((v) => chosen.has(v.tabId)).map((v) => v.tabId);
}
