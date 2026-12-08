// One shortcut table, two entry points: the shell's own keydown handler and the main
// process's before-input-event hook on provider views. Matching uses physical key codes
// (KeyboardEvent.code) so shortcuts work on every keyboard layout. Users can rebind any
// shortcut (overrides) and hand reserved ones back to AI pages (passthrough).

export type Platform = 'win32' | 'darwin' | 'linux';
export type ShortcutScope = 'global' | 'composer';

export type ShortcutId =
  | 'palette.open'
  | 'palette.openAlways'
  | 'search.global'
  | 'tab.goto.1' | 'tab.goto.2' | 'tab.goto.3' | 'tab.goto.4'
  | 'tab.goto.5' | 'tab.goto.6' | 'tab.goto.7' | 'tab.goto.8'
  | 'tab.goto.last'
  | 'split.toggle'
  | 'drawer.toggle'
  | 'drawer.composer'
  | 'drawer.notes'
  | 'drawer.clips'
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
  | 'clip.selection'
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

/** Accelerators per shortcut that replace the defaults. An empty list turns the shortcut off. */
export type ShortcutOverrides = Partial<Record<ShortcutId, string[]>>;

export interface ShortcutConfig {
  overrides: ShortcutOverrides;
  /** Reserved shortcuts handed back to AI pages: while a page has focus, the page gets the key. */
  passthrough: ShortcutId[];
}

export const DEFAULT_SHORTCUT_CONFIG: ShortcutConfig = { overrides: {}, passthrough: [] };

/** The escape hatch: never handed to pages, so the palette is always reachable. */
export const ALWAYS_RESERVED: readonly ShortcutId[] = ['palette.openAlways'];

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
  { id: 'search.global', label: 'Search everything', keys: ['Mod+Shift+KeyF'], scope: 'global' },
  tabGoto(1), tabGoto(2), tabGoto(3), tabGoto(4), tabGoto(5), tabGoto(6), tabGoto(7), tabGoto(8),
  { id: 'tab.goto.last', label: 'Go to last tab', keys: ['Alt+Digit9'], macKeys: ['Mod+Digit9'], scope: 'global' },
  { id: 'split.toggle', label: 'Toggle split view', keys: ['Mod+Backslash'], scope: 'global' },
  { id: 'drawer.toggle', label: 'Toggle right drawer', keys: ['Mod+Period'], scope: 'global' },
  { id: 'drawer.composer', label: 'Open prompt composer', keys: ['Mod+Shift+Digit1'], scope: 'global' },
  { id: 'drawer.notes', label: 'Open context notes', keys: ['Mod+Shift+Digit2'], scope: 'global' },
  { id: 'drawer.clips', label: 'Open clips', keys: ['Mod+Shift+Digit3'], scope: 'global' },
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
  { id: 'clip.selection', label: 'Save selected text to Clips', keys: ['Mod+Shift+KeyS'], scope: 'global' },
  { id: 'zoom.in', label: 'Zoom in', keys: ['Mod+Equal', 'Mod+Shift+Equal', 'Mod+NumpadAdd'], scope: 'global' },
  { id: 'zoom.out', label: 'Zoom out', keys: ['Mod+Minus', 'Mod+NumpadSubtract'], scope: 'global' },
  { id: 'zoom.reset', label: 'Reset zoom', keys: ['Mod+Digit0', 'Mod+Numpad0'], scope: 'global' },
  { id: 'composer.dispatch', label: 'Paste prompt into target pane(s)', keys: ['Mod+Enter'], scope: 'composer' },
  { id: 'composer.stage', label: 'Stage prompt to history', keys: ['Mod+KeyS'], scope: 'composer' },
  { id: 'composer.copy', label: 'Copy rendered prompt', keys: ['Mod+Shift+KeyC'], scope: 'composer' },
];

const DEF_BY_ID = new Map<ShortcutId, ShortcutDef>(SHORTCUTS.map((d) => [d.id, d]));

export function shortcutDef(id: ShortcutId): ShortcutDef | undefined {
  return DEF_BY_ID.get(id);
}

export function isShortcutId(id: string): id is ShortcutId {
  return DEF_BY_ID.has(id as ShortcutId);
}

/* ── Accelerators ───────────────────────────────────────────────────── */

const MODIFIERS = ['Mod', 'Ctrl', 'Alt', 'Shift', 'Meta'] as const;
const MODIFIER_CODES = /^(Control|Shift|Alt|Meta|OS)(Left|Right)?$|^(CapsLock|Fn|FnLock|NumLock|ScrollLock)$/;
const ACCEL_RE = /^((Mod|Ctrl|Alt|Shift|Meta)\+){0,4}[A-Za-z][A-Za-z0-9]{0,24}$/;

/** Syntactic check: modifiers from the known set, each once, then one key code. */
export function isValidAccelerator(accel: string): boolean {
  if (!ACCEL_RE.test(accel)) return false;
  const parts = accel.split('+');
  const mods = parts.slice(0, -1);
  return new Set(mods).size === mods.length && !MODIFIER_CODES.test(parts[parts.length - 1] ?? '');
}

function parseAccelerator(accel: string, platform: Platform): KeyInput {
  const parts = accel.split('+');
  const code = parts.pop() ?? '';
  const out: KeyInput = { code, ctrl: false, shift: false, alt: false, meta: false };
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

const sameKey = (a: KeyInput, b: KeyInput) =>
  a.code === b.code && a.ctrl === b.ctrl && a.shift === b.shift && a.alt === b.alt && a.meta === b.meta;

/** The accelerator a key press would record, or null for a bare modifier press. */
export function acceleratorFromKey(input: KeyInput, platform: Platform): string | null {
  if (!input.code || MODIFIER_CODES.test(input.code)) return null;
  const mods: string[] = [];
  if (platform === 'darwin') {
    if (input.meta) mods.push('Mod');
    if (input.ctrl) mods.push('Ctrl');
  } else {
    if (input.ctrl) mods.push('Mod');
    if (input.meta) mods.push('Meta');
  }
  if (input.alt) mods.push('Alt');
  if (input.shift) mods.push('Shift');
  return [...mods, input.code].join('+');
}

/** Why a recorded accelerator can't be used, or null when it can. */
export function bindingProblem(accel: string, platform: Platform): string | null {
  if (!isValidAccelerator(accel)) return 'That key can’t be used for a shortcut.';
  const k = parseAccelerator(accel, platform);
  const fnKey = /^F([1-9]|1[0-9]|2[0-4])$/.test(k.code);
  if (!fnKey && !k.ctrl && !k.alt && !k.meta) {
    return 'Add Ctrl, Alt or ⌘: a key without one of them would stop you typing it in AI pages.';
  }
  if (k.code === 'Escape' || k.code === 'Tab') return 'Esc and Tab stay reserved for dialogs and focus.';
  return null;
}

/* ── Effective bindings ─────────────────────────────────────────────── */

export function defaultKeys(id: ShortcutId, platform: Platform): string[] {
  const def = DEF_BY_ID.get(id);
  if (!def) return [];
  return platform === 'darwin' && def.macKeys ? def.macKeys : def.keys;
}

/** Accelerators in effect for a shortcut: the user's override, else the defaults. */
export function shortcutKeys(id: ShortcutId, platform: Platform, overrides?: ShortcutOverrides): string[] {
  const o = overrides?.[id];
  return o ? o.filter(isValidAccelerator) : defaultKeys(id, platform);
}

type Compiled = Array<{ id: ShortcutId; accel: KeyInput }>;
const defaultCache = new Map<string, Compiled>();
const overrideCache = new WeakMap<ShortcutOverrides, Map<string, Compiled>>();

function compiled(platform: Platform, scope: ShortcutScope, overrides?: ShortcutOverrides): Compiled {
  const cacheKey = `${platform}:${scope}`;
  let bucket = defaultCache;
  if (overrides) {
    bucket = overrideCache.get(overrides) ?? new Map();
    overrideCache.set(overrides, bucket);
  }
  let list = bucket.get(cacheKey);
  if (!list) {
    list = [];
    for (const def of SHORTCUTS) {
      if (def.scope !== scope) continue;
      for (const k of shortcutKeys(def.id, platform, overrides)) list.push({ id: def.id, accel: parseAccelerator(k, platform) });
    }
    bucket.set(cacheKey, list);
  }
  return list;
}

/** Returns the shortcut a key press triggers in the given scope, or null. Modifiers must match exactly. */
export function matchShortcut(
  input: KeyInput,
  platform: Platform,
  scope: ShortcutScope = 'global',
  overrides?: ShortcutOverrides,
): ShortcutId | null {
  for (const { id, accel } of compiled(platform, scope, overrides)) {
    if (sameKey(accel, input)) return id;
  }
  return null;
}

/** Shortcuts (any scope) that would fire for this accelerator, excluding `except`. */
export function shortcutsUsing(accel: string, platform: Platform, overrides?: ShortcutOverrides, except?: ShortcutId): ShortcutId[] {
  if (!isValidAccelerator(accel)) return [];
  const target = parseAccelerator(accel, platform);
  const out: ShortcutId[] = [];
  for (const def of SHORTCUTS) {
    if (def.id === except) continue;
    if (shortcutKeys(def.id, platform, overrides).some((k) => sameKey(parseAccelerator(k, platform), target))) out.push(def.id);
  }
  return out;
}

/** Every accelerator bound to more than one shortcut. Scopes overlap (the composer is inside the shell), so they're checked together. */
export function findConflicts(platform: Platform, overrides?: ShortcutOverrides): Array<{ accel: string; ids: ShortcutId[] }> {
  const seen = new Map<string, { accel: string; ids: ShortcutId[] }>();
  for (const def of SHORTCUTS) {
    for (const k of shortcutKeys(def.id, platform, overrides)) {
      const p = parseAccelerator(k, platform);
      const key = `${p.code}|${+p.ctrl}${+p.shift}${+p.alt}${+p.meta}`;
      const entry = seen.get(key) ?? { accel: k, ids: [] };
      if (!entry.ids.includes(def.id)) entry.ids.push(def.id);
      seen.set(key, entry);
    }
  }
  return [...seen.values()].filter((e) => e.ids.length > 1);
}

/**
 * Binds `accel` to `id` (replacing its keys), removing it from any other shortcut that used it.
 * Returns new overrides; the input is not modified.
 */
export function rebind(platform: Platform, overrides: ShortcutOverrides, id: ShortcutId, accel: string): ShortcutOverrides {
  const next: ShortcutOverrides = { ...overrides, [id]: [accel] };
  for (const other of shortcutsUsing(accel, platform, next, id)) {
    const target = parseAccelerator(accel, platform);
    next[other] = shortcutKeys(other, platform, next).filter((k) => !sameKey(parseAccelerator(k, platform), target));
  }
  return next;
}

/** Drops overrides that equal the defaults, so a reset shortcut follows future default changes. */
export function normalizeOverrides(platform: Platform, overrides: ShortcutOverrides): ShortcutOverrides {
  const out: ShortcutOverrides = {};
  for (const [id, keys] of Object.entries(overrides) as Array<[ShortcutId, string[] | undefined]>) {
    if (!keys || !isShortcutId(id)) continue;
    const valid = keys.filter(isValidAccelerator);
    const defaults = defaultKeys(id, platform);
    const same = valid.length === defaults.length && valid.every((k, i) => k === defaults[i]);
    if (!same) out[id] = valid;
  }
  return out;
}

/* ── Labels ─────────────────────────────────────────────────────────── */

const CODE_LABELS: Record<string, string> = {
  Backslash: '\\',
  Slash: '/',
  Period: '.',
  Comma: ',',
  Semicolon: ';',
  Quote: "'",
  Backquote: '`',
  Equal: '=',
  Minus: '-',
  BracketLeft: '[',
  BracketRight: ']',
  ArrowLeft: '←',
  ArrowRight: '→',
  ArrowUp: '↑',
  ArrowDown: '↓',
  Enter: 'Enter',
  Escape: 'Esc',
  Space: 'Space',
  Backspace: 'Backspace',
  Delete: 'Del',
  PageUp: 'PgUp',
  PageDown: 'PgDn',
  NumpadAdd: 'Num+',
  NumpadSubtract: 'Num-',
  NumpadMultiply: 'Num*',
  NumpadDivide: 'Num/',
  NumpadEnter: 'NumEnter',
};

function codeLabel(code: string): string {
  if (code.startsWith('Key')) return code.slice(3);
  if (code.startsWith('Digit')) return code.slice(5);
  if (/^Numpad\d$/.test(code)) return `Num${code.slice(6)}`;
  return CODE_LABELS[code] ?? code;
}

/** Human label for one accelerator, e.g. "Ctrl+Shift+K" or "⌘⇧K". */
export function formatAccelerator(accel: string, platform: Platform): string {
  const parts = accel.split('+');
  const code = parts.pop() ?? '';
  const ordered = MODIFIERS.filter((m) => parts.includes(m));
  if (platform === 'darwin') {
    const sym: Record<string, string> = { Mod: '⌘', Ctrl: '⌃', Shift: '⇧', Alt: '⌥', Meta: '⌘' };
    return ordered.map((p) => sym[p] ?? p).join('') + codeLabel(code);
  }
  const names: Record<string, string> = { Mod: 'Ctrl', Ctrl: 'Ctrl', Shift: 'Shift', Alt: 'Alt', Meta: 'Win' };
  return [...ordered.map((p) => names[p] ?? p), codeLabel(code)].join('+');
}

/** Label for the first accelerator of a shortcut, or '' when it has none. */
export function formatShortcut(id: ShortcutId, platform: Platform, overrides?: ShortcutOverrides): string {
  const first = shortcutKeys(id, platform, overrides)[0];
  return first ? formatAccelerator(first, platform) : '';
}
