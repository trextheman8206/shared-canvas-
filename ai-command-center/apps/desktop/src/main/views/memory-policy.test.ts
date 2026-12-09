import { describe, expect, it } from 'vitest';
import { chromiumUserAgent } from '../user-agent';
import { pickHibernations, type GuardCandidate, type GuardPolicy } from './memory-policy';

const NOW = 10_000_000;
const policy: GuardPolicy = { idleMinutes: 15, maxLiveViews: 4, memoryBudgetMB: 2000, graceMs: 60_000, inputGraceMs: 120_000 };

function view(tabId: string, minutesInBackground: number, extra: Partial<GuardCandidate> = {}): GuardCandidate {
  return {
    tabId,
    state: 'background',
    backgroundSince: NOW - minutesInBackground * 60_000,
    lastInputAt: 0,
    keepAlive: false,
    audible: false,
    loading: false,
    pendingDispatch: false,
    memoryMB: 300,
    ...extra,
  };
}

describe('memory guard policy', () => {
  it('hibernates tabs idle past the timeout', () => {
    expect(pickHibernations([view('a', 20), view('b', 5)], policy, NOW)).toEqual(['a']);
  });

  it('never touches active, kept-awake, audible, loading or recently used tabs', () => {
    const views = [
      view('active', 60, { state: 'active' }),
      view('keep', 60, { keepAlive: true }),
      view('audio', 60, { audible: true }),
      view('loading', 60, { loading: true }),
      view('typed', 60, { lastInputAt: NOW - 30_000 }),
      view('dispatch', 60, { pendingDispatch: true }),
    ];
    expect(pickHibernations(views, policy, NOW)).toEqual([]);
  });

  it('enforces the live-view limit, least recently used first', () => {
    const views = [view('a', 3), view('b', 9), view('c', 2), view('d', 5), view('e', 7), view('f', 1, { state: 'active' })];
    expect(pickHibernations(views, { ...policy, idleMinutes: null }, NOW)).toEqual(['b', 'e']);
  });

  it('enforces the memory budget', () => {
    const views = [view('a', 3, { memoryMB: 900 }), view('b', 4, { memoryMB: 900 }), view('c', 2, { memoryMB: 900, state: 'active' })];
    expect(pickHibernations(views, { ...policy, idleMinutes: null, maxLiveViews: 10 }, NOW)).toEqual(['b']);
  });

  it('respects the grace period after a tab leaves the screen', () => {
    expect(pickHibernations([view('a', 0.5), view('b', 0.5), view('c', 0.5)], { ...policy, maxLiveViews: 1 }, NOW)).toEqual([]);
    expect(pickHibernations([view('a', 0.5), view('b', 0.4)], { ...policy, maxLiveViews: 1, graceMs: 0 }, NOW)).toEqual(['a']);
  });
});

describe('user agent', () => {
  it("is Chrome's reduced UA without Electron tokens", () => {
    const ua = chromiumUserAgent('win32', '148.0.7778.97');
    expect(ua).toBe('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36');
    expect(ua).not.toMatch(/Electron/);
  });
});
