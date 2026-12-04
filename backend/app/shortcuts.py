"""The app's keyboard shortcuts: what they are, what they can be changed to, and turning them into what Windows understands."""
from __future__ import annotations

DEFAULTS = {"talk": "ctrl+v", "type": "ctrl+c", "notes": "ctrl+n", "arrow": "ctrl+s", "fullscreen": "f11"}
MODIFIERS = ("ctrl", "alt", "shift", "win")
NAMED = {"space": 0x20, "enter": 0x0D, "backspace": 0x08, "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "pause": 0x13,
         ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0, "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE}
# Windows needs these for itself, or they'd lock you out of something.
RESERVED = {"alt+f4", "alt+tab", "alt+shift+tab", "ctrl+alt+delete", "ctrl+shift+esc", "win+l", "win+d", "win+tab", "win+r", "win+e", "win+x", "win+i", "win+shift+s"}


def _key_code(key: str) -> int | None:
    if len(key) == 1 and (key.isascii() and key.isalnum()):
        return ord(key.upper())
    if key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        return 0x6F + int(key[1:])
    return NAMED.get(key)


def parse(text: str) -> tuple[list[str], int]:
    """'Ctrl+Shift+V' -> (['ctrl', 'shift'], 0x56). Raises ValueError if it can't be a shortcut."""
    parts = [p.strip().lower() for p in str(text).split("+") if p.strip()]
    if str(text).strip().endswith("+") and "=" not in parts:
        raise ValueError("That isn't a whole shortcut")
    mods = [m for m in MODIFIERS if m in parts]
    keys = [p for p in parts if p not in MODIFIERS]
    if len(keys) != 1 or len(mods) + 1 != len(parts):
        raise ValueError("Use one main key, with Ctrl, Alt, Shift or Win if you like")
    code = _key_code(keys[0])
    if code is None:
        raise ValueError(f"{keys[0]} can't be used in a shortcut")
    if not mods and not (0x70 <= code <= 0x87):
        raise ValueError("That would take over a key you type with. Add Ctrl, Alt or Win, or use an F key")
    return mods, code


def normal(text: str) -> str:
    mods, _ = parse(text)
    return "+".join([*mods, [p.strip().lower() for p in str(text).split("+") if p.strip() and p.strip().lower() not in MODIFIERS][0]])


def clean(value) -> dict:
    """A full set of shortcuts, or ValueError saying what's wrong with them."""
    found = dict(DEFAULTS)
    for name, text in (value if isinstance(value, dict) else {}).items():
        if name in DEFAULTS:
            found[name] = normal(text)
    for name, text in found.items():
        if text in RESERVED:
            raise ValueError(f"{label(text)} belongs to Windows, so it can't be used")
    combos, voice_keys = {}, {}
    for name, text in found.items():
        if text in combos:
            raise ValueError(f"{label(text)} is already used for something else here")
        combos[text] = name
        if name in ("talk", "type", "notes"):
            code = parse(text)[1]
            if code in voice_keys:
                raise ValueError("The voice shortcuts each need a different main key")
            voice_keys[code] = name
    return found


def label(text: str) -> str:
    return " + ".join(p.capitalize() if len(p) > 1 else p.upper() for p in str(text).split("+") if p)
