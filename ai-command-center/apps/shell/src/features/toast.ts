import { setState, type Toast } from '@/core/store';
import { errorMessage } from '@/shared/api';

let seq = 0;
let timer: ReturnType<typeof setTimeout> | null = null;

export function showToast(text: string, kind: Toast['kind'] = 'info', ms = 3500): void {
  const id = ++seq;
  setState({ toast: { id, text, kind } });
  if (timer) clearTimeout(timer);
  timer = setTimeout(() => setState((s) => (s.toast?.id === id ? { toast: null } : {})), ms);
}

export function toastError(err: unknown): void {
  showToast(errorMessage(err), 'error', 5000);
}
