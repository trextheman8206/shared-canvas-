import type { SearchHit } from '@acc/contracts';
import { getState, setState } from '@/core/store';
import { api } from '@/shared/api';
import { applyTemplate, setComposer } from './composer';
import { activateTab, openPage, openPinned } from './tabs';
import { showToast } from './toast';

// Global search (Ctrl+Shift+F): SQLite FTS5 over notes, clips, prompts, prompt history,
// pinned chats and open tabs. Runs in the main process; nothing leaves the computer.

export function openSearch(query = ''): void {
  setState({ palette: { open: true, mode: 'search', query } });
}

export function searchHits(q: string): Promise<SearchHit[]> {
  return q.trim() ? api('search.query', { q, limit: 60 }) : Promise.resolve([]);
}

export async function openHit(hit: SearchHit): Promise<void> {
  const s = getState();
  switch (hit.kind) {
    case 'note':
      setState({ selectedNoteId: hit.refId });
      openPage('notes');
      return;
    case 'prompt':
      applyTemplate(hit.refId);
      return;
    case 'history':
      if (hit.body) {
        setComposer({ body: hit.body, templateId: null, vars: {} });
        setState({ drawer: { open: true, tab: 'composer' } });
      }
      return;
    case 'clip':
      setState({ drawer: { open: true, tab: 'clips' }, selectedClipId: hit.refId });
      return;
    case 'chat': {
      const pin = s.pinned.find((p) => p.id === hit.refId);
      if (pin) await openPinned(pin);
      return;
    }
    case 'tab':
      if (s.tabs[hit.refId]) activateTab(hit.refId);
      else showToast('That tab is closed now.');
      return;
  }
}
