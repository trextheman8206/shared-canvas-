import {
  ALWAYS_RESERVED,
  DEFAULT_SHORTCUT_CONFIG,
  formatShortcut,
  rebind,
  type ShortcutConfig,
  type ShortcutId,
} from '@acc/contracts';
import { getState, setState, useApp } from '@/core/store';
import { api } from '@/shared/api';
import { showToast, toastError } from './toast';

// The shortcut editor: rebind, turn off, reset, and hand reserved shortcuts back to AI pages.

async function save(cfg: ShortcutConfig): Promise<void> {
  const prev = getState().settings;
  setState({ settings: { ...prev, shortcuts: cfg } }); // optimistic: checkboxes and labels update at once
  try {
    const settings = await api('settings.setShortcuts', cfg);
    setState({ settings });
  } catch (err) {
    setState({ settings: prev });
    toastError(err);
  }
}

const cfg = () => getState().settings.shortcuts;

/** Binds `accel` to `id`; any other shortcut using it loses it (the editor warns first). */
export function bindShortcut(id: ShortcutId, accel: string): Promise<void> {
  const c = cfg();
  return save({ ...c, overrides: rebind(getState().platform, c.overrides, id, accel) });
}

export function disableShortcut(id: ShortcutId): Promise<void> {
  const c = cfg();
  return save({ ...c, overrides: { ...c.overrides, [id]: [] } });
}

export function resetShortcut(id: ShortcutId): Promise<void> {
  const c = cfg();
  const overrides = { ...c.overrides };
  delete overrides[id];
  return save({ ...c, overrides });
}

export async function resetAllShortcuts(): Promise<void> {
  await save(DEFAULT_SHORTCUT_CONFIG);
  showToast('Shortcuts are back to their defaults.', 'ok');
}

export function canPassThrough(id: ShortcutId): boolean {
  return !ALWAYS_RESERVED.includes(id) && !id.startsWith('composer.');
}

export function setPassthrough(id: ShortcutId, toPage: boolean): Promise<void> {
  const c = cfg();
  const passthrough = toPage ? [...new Set([...c.passthrough, id])] : c.passthrough.filter((x) => x !== id);
  return save({ ...c, passthrough });
}

/** Current label for a shortcut, following the user's bindings. */
export function useShortcutLabel(id: ShortcutId): string {
  return useApp((s) => formatShortcut(id, s.platform, s.settings.shortcuts.overrides));
}

export function shortcutLabel(id: ShortcutId): string {
  const s = getState();
  return formatShortcut(id, s.platform, s.settings.shortcuts.overrides);
}
