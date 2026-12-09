import type { ViewEvent } from '@acc/contracts';
import { EMPTY_RUNTIME, getState, paneTabId, patchRuntime, patchTab, runtimeOf, setState, visiblePanes } from '@/core/store';
import { runAction } from './actions';
import { saveClipFromRequest } from './clips';
import { openSession } from './tabs';

/** Main-process view events → store. */
export function applyViewEvent(e: ViewEvent): void {
  switch (e.type) {
    case 'navigated':
      patchTab(e.tabId, { url: e.url });
      return;
    case 'title':
      patchTab(e.tabId, { title: e.title });
      return;
    case 'favicon':
      patchTab(e.tabId, { faviconUrl: e.url });
      return;
    case 'zoom':
      patchTab(e.tabId, { zoomFactor: e.factor });
      return;
    case 'loading':
      patchRuntime(e.tabId, { loading: e.loading });
      return;
    case 'history':
      patchRuntime(e.tabId, { canGoBack: e.canGoBack, canGoForward: e.canGoForward });
      return;
    case 'load-failed':
      patchRuntime(e.tabId, {
        loadError: { code: e.code, description: e.description, url: e.url, retryInMs: e.retryInMs },
      });
      return;
    case 'load-recovered':
      patchRuntime(e.tabId, { loadError: null });
      return;
    case 'crashed':
      patchRuntime(e.tabId, { crashed: e.reason || 'crashed', loading: false });
      return;
    case 'responsiveness':
      patchRuntime(e.tabId, { unresponsive: !e.responsive });
      return;
    case 'auth-blocked':
      patchRuntime(e.tabId, { authBlockedUrl: e.url });
      return;
    case 'lifecycle': {
      const cur = runtimeOf(e.tabId);
      patchRuntime(e.tabId, {
        lifecycle: e.state,
        snapshotUrl: e.snapshotUrl ?? cur.snapshotUrl,
        crashed: e.state === 'hibernated' ? cur.crashed : null,
        loading: e.state === 'hibernated' ? false : cur.loading,
      });
      return;
    }
    case 'focus': {
      const s = getState();
      for (const i of visiblePanes(s)) if (paneTabId(s, i) === e.tabId && s.focusedPane !== i) setState({ focusedPane: i });
      return;
    }
    case 'shortcut':
      runAction(e.actionId, e.tabId);
      return;
    case 'clip-request':
      void saveClipFromRequest(e);
      return;
    case 'open-request': {
      if (!e.providerId) return;
      const s = getState();
      const pane = s.split.enabled ? (s.focusedPane === 0 ? 1 : 0) : s.focusedPane;
      void openSession({ providerId: e.providerId, profileId: e.profileId, url: e.url, pane });
      return;
    }
    case 'memory':
      setState((s) => {
        const runtime = { ...s.runtime };
        for (const sample of e.samples) {
          runtime[sample.tabId] = { ...(runtime[sample.tabId] ?? EMPTY_RUNTIME), memoryMB: sample.workingSetMB };
        }
        return { memory: { liveViews: e.liveViews, usedMB: e.usedMB }, runtime };
      });
      return;
  }
}
