"""The virtual keyboard's own US keymap, independent of the user's layout.

Characters a US keyboard lacks (Cyrillic, accents, emoji) are mapped onto the
F13 to F24 keycodes, twelve distinct ones at a time.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterator

_ROWS = {
    2: ("1234567890-=", "!@#$%^&*()_+"),
    16: ("qwertyuiop[]", "QWERTYUIOP{}"),
    30: ("asdfghjkl;'`", 'ASDFGHJKL:"~'),
    43: ("\\zxcvbnm,./", "|ZXCVBNM<>?"),
}
CHARS: dict[str, tuple[int, bool]] = {" ": (57, False), "\n": (28, False), "\t": (15, False)}
for _start, (_plain, _shifted) in _ROWS.items():
    for _i, (_a, _b) in enumerate(zip(_plain, _shifted, strict=True)):
        CHARS[_a] = (_start + _i, False)
        CHARS[_b] = (_start + _i, True)

EXTRA_CODES = tuple(range(183, 195))  # evdev F13 to F24

MODIFIERS = {"shift": (42, 1), "ctrl": (29, 4), "alt": (56, 8), "super": (125, 64)}
_MOD_ALIASES = {
    "control": "ctrl", "ctl": "ctrl", "option": "alt", "win": "super", "meta": "super", "cmd": "super", "mod": "super",
}  # fmt: skip
NAMED = {
    "enter": 28, "return": 28, "esc": 1, "escape": 1, "backspace": 14, "tab": 15, "space": 57,
    "delete": 111, "del": 111, "insert": 110, "home": 102, "end": 107, "pageup": 104, "pagedown": 109,
    "page_up": 104, "page_down": 109, "up": 103, "down": 108, "left": 105, "right": 106,
    "minus": 12, "plus": 13, "equal": 13, "menu": 127, "print": 99,
    **{f"f{n}": 58 + n for n in range(1, 11)}, "f11": 87, "f12": 88,
}  # fmt: skip


def normalise(combo: str) -> tuple[tuple[str, ...], str]:
    """`Ctrl+Shift+T` -> (("ctrl", "shift"), "t"). Raises ValueError."""
    combo = combo.strip().lower()
    parts = [p.strip() for p in combo.split("+")]
    if combo.endswith("+") and len(combo) > 1:
        parts = [p for p in parts if p] + ["plus"]
    if not parts or not all(parts):
        raise ValueError(f"unknown key combination {combo!r}")
    *mods, key = [_MOD_ALIASES.get(p, p) for p in parts]
    for m in mods:
        if m not in MODIFIERS:
            raise ValueError(f"unknown modifier {m!r} in {combo!r}")
    if key == "return":
        key = "enter"
    if key not in NAMED and key not in MODIFIERS and key not in CHARS:
        raise ValueError(f"unknown key {key!r}")
    return tuple(dict.fromkeys(mods)), key


def parse_chord(combo: str) -> tuple[list[str], int]:
    mods, key = normalise(combo)
    out = list(mods)
    if key in MODIFIERS:
        return out, MODIFIERS[key][0]
    if key in NAMED:
        if key == "plus" and "shift" not in out:
            out.append("shift")
        return out, NAMED[key]
    code, shift = CHARS[key]
    if shift and "shift" not in out:
        out.append("shift")
    return out, code


def clean(text: str) -> str:
    text = unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cs"))


def chunks(text: str) -> Iterator[tuple[str, tuple[str, ...]]]:
    """Split text so that each part needs at most twelve extra characters."""
    part, extra = "", []
    for ch in clean(text):
        if ch not in CHARS and ch not in extra:
            if len(extra) == len(EXTRA_CODES):
                yield part, tuple(extra)
                part, extra = "", []
            extra.append(ch)
        part += ch
    if part:
        yield part, tuple(extra)


def key_for(ch: str, extra: tuple[str, ...]) -> tuple[int, bool]:
    if ch in CHARS:
        return CHARS[ch]
    return EXTRA_CODES[extra.index(ch)], False


def xkb(extra: tuple[str, ...]) -> str:
    keys = "".join(
        f'    replace key <FK{13 + i}> {{ type = "ONE_LEVEL", symbols[Group1] = [ U{ord(c):04X} ] }};\n'
        for i, c in enumerate(extra)
    )
    return (
        "xkb_keymap {\n"
        '  xkb_keycodes { include "evdev+aliases(qwerty)" };\n'
        '  xkb_types { include "complete" };\n'
        '  xkb_compat { include "complete" };\n'
        '  xkb_symbols {\n    include "pc+us+inet(evdev)"\n' + keys + "  };\n};\n"
    )
