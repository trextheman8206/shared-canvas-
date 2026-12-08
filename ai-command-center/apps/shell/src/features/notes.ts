import { chatKey, type ID, type Note, type NoteInput } from '@acc/contracts';
import { focusedTab, getState, providerById, setState, type AppState, type NotesScope } from '@/core/store';
import { api } from '@/shared/api';
import { debounce } from '@/shared/lib';
import { showToast, toastError } from './toast';

// Markdown notes tied to a chat (by normalized URL), a space, or nothing (global).

export interface ChatContext {
  chatKey: string;
  providerId: ID;
  title: string;
}

export function chatContext(s: AppState = getState()): ChatContext | null {
  const tab = focusedTab(s);
  if (!tab) return null;
  return { chatKey: chatKey(tab.url), providerId: tab.providerId, title: tab.title || providerById(tab.providerId)?.name || 'Chat' };
}

export function notesFor(s: AppState, scope: NotesScope): Note[] {
  if (scope === 'chat') {
    const ctx = chatContext(s);
    return ctx ? s.notes.filter((n) => n.scope === 'chat' && n.chatKey === ctx.chatKey) : [];
  }
  if (scope === 'space') return s.notes.filter((n) => n.scope === 'space' && n.spaceId === s.activeSpaceId);
  return s.notes.filter((n) => n.scope === 'global');
}

export function notesForChatKey(s: AppState, key: string): Note[] {
  return s.notes.filter((n) => n.scope === 'chat' && n.chatKey === key);
}

function toInput(n: Note): NoteInput {
  return {
    id: n.id,
    title: n.title,
    bodyMd: n.bodyMd,
    scope: n.scope,
    spaceId: n.spaceId,
    providerId: n.providerId,
    chatKey: n.chatKey,
    tags: n.tags,
  };
}

export async function createNote(scope: NotesScope = getState().notesScope): Promise<Note | null> {
  const s = getState();
  const ctx = chatContext(s);
  if (scope === 'chat' && !ctx) {
    showToast('Focus an AI session to attach a note to its chat.');
    return null;
  }
  try {
    const note = await api('notes.save', {
      title: scope === 'chat' && ctx ? `Notes: ${ctx.title}`.slice(0, 120) : 'Untitled',
      bodyMd: '',
      scope,
      spaceId: scope === 'space' ? s.activeSpaceId : null,
      providerId: scope === 'chat' && ctx ? ctx.providerId : null,
      chatKey: scope === 'chat' && ctx ? ctx.chatKey : null,
    });
    setState((st) => ({ notes: [note, ...st.notes], selectedNoteId: note.id }));
    return note;
  } catch (err) {
    toastError(err);
    return null;
  }
}

const savers = new Map<ID, ReturnType<typeof debounce<[Note]>>>();

function saverFor(id: ID) {
  let s = savers.get(id);
  if (!s) {
    s = debounce((note: Note) => {
      void api('notes.save', toInput(note))
        .then((saved) =>
          setState((st) => ({ notes: st.notes.map((n) => (n.id === saved.id ? { ...n, updatedAt: saved.updatedAt } : n)) })),
        )
        .catch(toastError);
    }, 500);
    savers.set(id, s);
  }
  return s;
}

/** Optimistic local edit, saved after 500 ms of quiet. */
export function editNote(id: ID, patch: Partial<Pick<Note, 'title' | 'bodyMd'>>): void {
  const cur = getState().notes.find((n) => n.id === id);
  if (!cur) return;
  const next = { ...cur, ...patch };
  setState((s) => ({ notes: s.notes.map((n) => (n.id === id ? next : n)) }));
  saverFor(id)(next);
}

export function flushNoteSaves(): void {
  for (const s of savers.values()) s.flush();
}

export async function deleteNote(id: ID): Promise<void> {
  try {
    await api('notes.delete', { id });
    savers.delete(id);
    setState((s) => ({
      notes: s.notes.filter((n) => n.id !== id),
      selectedNoteId: s.selectedNoteId === id ? null : s.selectedNoteId,
    }));
  } catch (err) {
    toastError(err);
  }
}
