import { app } from 'electron';
import type { ID, ViewEvent } from '@acc/contracts';
import type { Repo } from '../db/repo';
import { DEFAULT_GRACE, pickHibernations, type GuardCandidate } from './memory-policy';
import type { ViewManager } from './view-manager';

/** Samples memory and hibernates background views per the idle / count / budget rules. */
export class MemoryGuard {
  private timer: NodeJS.Timeout | null = null;
  private debounce: NodeJS.Timeout | null = null;
  private running = false;

  constructor(
    private readonly views: ViewManager,
    private readonly repo: Repo,
    private readonly emit: (e: ViewEvent) => void,
  ) {}

  start(intervalMs = 30_000): void {
    this.timer = setInterval(() => void this.run(), intervalMs);
  }

  stop(): void {
    if (this.timer) clearInterval(this.timer);
    if (this.debounce) clearTimeout(this.debounce);
  }

  /** Debounced run after tab switches and view creation. */
  schedule(): void {
    if (this.debounce) clearTimeout(this.debounce);
    this.debounce = setTimeout(() => void this.run(), 1500);
  }

  private sampleMemory(): Map<ID, number> {
    const byPid = new Map<number, number>();
    for (const m of app.getAppMetrics()) byPid.set(m.pid, m.memory.workingSetSize / 1024); // KB → MB
    const live = this.views.liveViews();
    const pidOf = new Map<ID, number>();
    const perPid = new Map<number, number>();
    for (const mv of live) {
      const wc = mv.view?.webContents;
      if (!wc || wc.isDestroyed()) continue;
      const pid = wc.getOSProcessId();
      pidOf.set(mv.tabId, pid);
      perPid.set(pid, (perPid.get(pid) ?? 0) + 1);
    }
    // Views that share a renderer process split its memory evenly.
    const out = new Map<ID, number>();
    for (const [tabId, pid] of pidOf) out.set(tabId, (byPid.get(pid) ?? 0) / (perPid.get(pid) ?? 1));
    return out;
  }

  async run(grace: { graceMs: number; inputGraceMs: number } = DEFAULT_GRACE): Promise<ID[]> {
    if (this.running) return [];
    this.running = true;
    try {
      const mem = this.sampleMemory();
      const live = this.views.liveViews();
      const samples = live.map((mv) => ({ tabId: mv.tabId, workingSetMB: Math.round(mem.get(mv.tabId) ?? 0) }));
      const usedMB = samples.reduce((s, x) => s + x.workingSetMB, 0);
      this.emit({ type: 'memory', liveViews: live.length, usedMB, samples });

      const settings = this.repo.getAppSettings().hibernation;
      const candidates: GuardCandidate[] = live.map((mv) => {
        const tab = this.repo.findTab(mv.tabId);
        const wc = mv.view?.webContents;
        return {
          tabId: mv.tabId,
          state: mv.state === 'active' ? 'active' : 'background',
          backgroundSince: mv.backgroundSince,
          lastInputAt: mv.lastInputAt,
          keepAlive: tab?.keepAlive ?? false,
          audible: wc && !wc.isDestroyed() ? wc.isCurrentlyAudible() : false,
          loading: mv.loading,
          pendingDispatch: mv.pendingDispatch > 0,
          memoryMB: mem.get(mv.tabId) ?? 0,
        };
      });
      const ids = pickHibernations(candidates, { ...settings, ...grace }, Date.now());
      for (const id of ids) await this.views.hibernate(id);
      if (ids.length) {
        const after = this.views.liveViews();
        this.emit({
          type: 'memory',
          liveViews: after.length,
          usedMB: Math.round(after.reduce((s, mv) => s + (mem.get(mv.tabId) ?? 0), 0)),
          samples: after.map((mv) => ({ tabId: mv.tabId, workingSetMB: Math.round(mem.get(mv.tabId) ?? 0) })),
        });
      }
      return ids;
    } finally {
      this.running = false;
    }
  }
}
