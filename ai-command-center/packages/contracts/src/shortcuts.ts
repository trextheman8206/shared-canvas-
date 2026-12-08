// One shortcut table, two entry points: the shell's own keydown handler and the main
// process's before-input-event hook on provider views. Matching uses physical key codes
// (KeyboardEvent.code) so shortcuts work on every keyboard layout.

export type Platform = 'win32' | 'darwin' | 'linux';
export type ShortcutScope = 'global' | 'composer';

export type ShortcutId =
  | 'palette.open'
  | 'palette.openAlways'
  | 'tab.goto.1' | 'tab.goto.2' | 'tab.goto.3' | 'tab.goto.4'
  | 'tab.goto.5' | 'tab.goto.6' | 'tab.goto.7' | 'tab.goto.8'
  | 'tab.goto.last'
  | 'split.toggle'
  | 'drawer.toggle'
  | 'drawer.composer'
  | 'drawer.notes'
  | 'sidebar.toggle'
  | 'focus.next'
  | 'focus.prev'
  | 'tab.new'
  | 'tab.close'
  | 'tab.reopen'
  | 'tab.openUrl'
  | 'tab.hibernate'
  | 'nav.back'
  | 'nav.forward'
  | 'nav.reload'
  | 'chat.pin'
  | 'zoom.in'
  | 'zoom.out'
  | 'zoom.reset'
  | 'composer.dispatch'
  | 'composer.stage'
  | 'composer.copy';

export interface ShortcutDef {
  id: ShortcutId;
  label: string;
  /** Accelerators like 'Mod+Shift+KeyK'. 'Mod' is Ctrl on Windows/Linux and Cmd on macOS. */
  keys: string[];
  /** macOS-specific accelerators when they differ. */
  macKeys?: string[];
  scope: ShortcutScope;
}

export interface KeyInput {
  code: string;
  ctrl: boolean;
  shift: boolean;
  alt: boolean;
  meta: boolean;
}

const tabGoto = (n: 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8): ShortcutDef => ({
  id: `tab.goto.${n}`,
  label: `Go to tab ${n}`,
  keys: [`Alt+Digit${n}`],
  macKeys: [`Mod+Digit${n}`],
  scope: 'global',
});

export const SHORTCUTS: readonly ShortcutDef[] = [
  { id: 'palette.open', label: 'Command palette', keys: ['Mod+KeyK'], scope: 'global' },
  { id: 'palette.openAlways', label: 'Command palette (always works)', keys: ['Mod+Shift+KeyK'], scope: 'global' },
  tabGoto(1), tabGoto(2), tabGoto(3), tabGoto(4), tabGoto(5), tabGoto(6), tabGoto(7), tabGoto(8),
  { id: 'tab.goto.last', label: 'Go to last tab', keys: ['Alt+Digit9'], macKeys: ['Mod+Digit9'], scope: 'global' },
  { id: 'split.toggle', label: 'Toggle split view', keys: ['Mod+Backslash'], scope: 'global' },
  { id: 'drawer.toggle', label: 'Toggle right drawer', keys: ['Mod+Period'], scope: 'global' },
  { id: 'drawer.composer', label: 'Open prompt composer', keys: ['Mod+Shift+Digit1'], scope: 'global' },
  { id: 'drawer.notes', label: 'Open context notes', keys: ['Mod+Shift+Digit2'], scope: 'global' },
  { id: 'sidebar.toggle', label: 'Toggle sidebar', keys: ['Mod+Shift+KeyB'], scope: 'global' },
  { id: 'focus.next', label: 'Focus next region', keys: ['F6'], scope: 'global' },
  { id: 'focus.prev', label: 'Focus previous region', keys: ['Shift+F6'], scope: 'global' },
  { id: 'tab.new', label: 'New session', keys: ['Mod+KeyT'], scope: 'global' },
  { id: 'tab.close', label: 'Close tab', keys: ['Mod+KeyW'], scope: 'global' },
  { id: 'tab.reopen', label: 'Reopen closed tab', keys: ['Mod+Shift+KeyT'], scope: 'global' },
  { id: 'tab.openUrl', label: 'Open URL in this session', keys: ['Mod+KeyL'], scope: 'global' },
  { id: 'tab.hibernate', label: 'Hibernate tab', keys: ['Mod+Shift+KeyH'], scope: 'global' },
  { id: 'nav.back', label: 'Back', keys: ['Alt+ArrowLeft'], macKeys: ['Mod+BracketLeft'], scope: 'global' },
  { id: 'nav.forward', label: 'Forward', keys: ['Alt+ArrowRight'], macKeys: ['Mod+BracketRight'], scope: 'global' },
  { id: 'nav.reload', label: 'Reload', keys: ['Mod+KeyR', 'F5'], scope: 'global' },
  { id: 'chat.pin', label: 'Pin current chat', keys: ['Mod+KeyD'], scope: 'global' },
  { id: 'zoom.in', label: 'Zoom in', keys: ['Mod+Equal', 'Mod+Shift+Equal', 'Mod+NumpadAdd'], scope: 'global' },
  { id: 'zoom.out', label: 'Zoom out', keys: ['Mod+Minus', 'Mod+NumpadSubtract'], scope: 'global' },
  { id: 'zoom.reset', label: 'Reset zoom', keys: ['Mod+Digit0', 'Mod+Numpad0'], scope: 'global' },
  { id: 'composer.dispatch', label: 'Paste prompt into target pane(s)', keys: ['Mod+Enter'], scope: 'composer' },
  { id: 'composer.stage', label: 'Stage prompt to history', keys: ['Mod+KeyS'], scope: 'composer' },
  { id: 'composer.copy', label: 'Copy rendered prompt', keys: ['Mod+Shift+KeyC'], scope: 'composer' },
];

interface ParsedAccelerator extends KeyInput {}

function parseAccelerator(accel: string, platform: Platform): ParsedAccelerator {
  const parts = accel.split('+');
  const code = parts.pop() ?? '';
  const out: ParsedAccelerator = { code, ctrl: false, shift: false, alt: false, meta: false };
  for (const p of parts) {
    if (p === 'Mod') {
      if (platform === 'darwin') out.meta = true;
      else out.ctrl = true;
    } else if (p === 'Ctrl') out.ctrl = true;
    else if (p === 'Shift') out.shift = true;
    else if (p === 'Alt') out.alt = true;
    else if (p === 'Meta') out.meta = true;
    else throw new Error(`Unknown modifier "${p}" in accelerator "${accel}"`);
  }
  return out;
}

function keysFor(def: ShortcutDef, platform: Platform): string[] {
  return platform === 'darwin' && def.macKeys ? def.macKeys : def.keys;
}

const cache = new Map<string, Array<{ def: ShortcutDef; accel: ParsedAccelerator }>>();

function compiled(platform: Platform, scope: ShortcutScope) {
  const cacheKey = `${platform}:${scope}`;
  let list = cache.get(cacheKey);
  if (!list) {
    list = [];
    for (const def of SHORTCUTS) {
      if (def.scope !== scope) continue;
      for (const k of keysFor(def, platform)) list.push({ def, accel: parseAccelerator(k, platform) });
    }
    cache.set(cacheKey, list);
  }
  return list;
}

/** Returns the shortcut a key press triggers in the given scope, or null. Modifiers must match exactly. */
export function matchShortcut(input: KeyInput, platform: Platform, scope: ShortcutScope = 'global'): ShortcutId | null {
  for (const { def, accel } of compiled(platform, scope)) {
    if (
      accel.code === input.code &&
      accel.ctrl === input.ctrl &&
      accel.shift === input.shift &&
      accel.alt === input.alt &&
      accel.meta === input.meta
    ) {
      return def.id;
    }
  }
  return null;
}

const CODE_LABELS: Record<string, string> = {
  Backslash: '\\',
  Period: '.',
  Equal: '=',
  Minus: '-',
  BracketLeft: '[',
  BracketRight: ']',
  ArrowLeft: '←',
  ArrowRight: '→',
  Enter: 'Enter',
  Escape: 'Esc',
  NumpadAdd: 'Num+',
  NumpadSubtract: 'Num-',
  Numpad0: 'Num0',
};

function codeLabel(code: string): string {
  if (code.startsWith('Key')) return code.slice(3);
  if (code.startsWith('Digit')) return code.slice(5);
  return CODE_LABELS[code] ?? code;
}

/** Human label for the first accelerator of a shortcut, e.g. "Ctrl+Shift+K" or "⌘⇧K". */
export function formatShortcut(id: ShortcutId, platform: Platform): string {
  const def = SHORTCUTS.find((d) => d.id === id);
  if (!def) return '';
  const first = keysFor(def, platform)[0] ?? '';
  const parts = first.split('+');
  const code = parts.pop() ?? '';
  if (platform === 'darwin') {
    const sym: Record<string, string> = { Mod: '⌘', Ctrl: '⌃', Shift: '⇧', Alt: '⌥', Meta: '⌘' };
    return parts.map((p) => sym[p] ?? p).join('') + codeLabel(code);
  }
  const names: Record<string, string> = { Mod: 'Ctrl', Ctrl: 'Ctrl', Shift: 'Shift', Alt: 'Alt', Meta: 'Win' };
  return [...parts.map((p) => names[p] ?? p), codeLabel(code)].join('+');
}
