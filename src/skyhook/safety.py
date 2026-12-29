"""What needs the user's yes before it happens, decided outside the model.

These checks look at the key, the text, the focused app and the label Claude
gave for a click. They cannot see what a button really does: a click with a
misleading label passes, which is why Claude is also told to flag risky steps.
"""

from __future__ import annotations

import re

from .keymap import normalise

TERMINALS = re.compile(
    r"alacritty|kitty|foot|ghostty|wezterm|konsole|gnome-terminal|ptyxis|console|xterm|terminator|tilix|"
    r"\bst\b|urxvt|warp|rio|yakuake|blackbox",
    re.I,
)
VAULTS = re.compile(
    r"keepass|bitwarden|1password|proton.?pass|dashlane|lastpass|enpass|seahorse|kwallet|polkit|pinentry|gcr-prompter",
    re.I,
)
CHATS = re.compile(
    r"telegram|slack|discord|vesktop|signal|whatsapp|element|messenger|teams|thunderbird|geary|evolution|"
    r"gmail|outlook|proton mail|instagram|linkedin|\bX\b|twitter|facebook",
    re.I,
)
RISKY_LABEL = re.compile(
    r"\b(send|delete|remove|trash|erase|wipe|format (?:disk|drive|partition|volume)|uninstall|install|pay|payment|buy|purchase|order|checkout|"
    r"check out|subscribe|unsubscribe|donate|transfer|withdraw|submit|publish|post|tweet|"
    r"sign (?:in|out|up)|log ?(?:in|out)|authori[sz]e|allow|grant|accept|agree|approve|confirm|book|reserve|"
    r"discard|don'?t save|overwrite|replace|reset|shut ?down|restart|reboot|power off|merge|deploy|push)\b",
    re.I,
)
QUIT = {("alt",): {"f4"}, ("ctrl",): {"q"}, ("ctrl", "shift"): {"w", "q"}}


def vault(app: str) -> bool:
    return bool(VAULTS.search(app))


def terminal(app: str) -> bool:
    return bool(TERMINALS.search(app))


def click_reason(label: str) -> str | None:
    m = RISKY_LABEL.search(label)
    return f"Click “{label}”" if m else None


def type_reason(text: str, app: str, title: str) -> str | None:
    if "\n" not in text:
        return None
    if terminal(app):
        return f"Run in the terminal: {text.strip()}"
    if CHATS.search(app) or CHATS.search(title):
        return f"Send in {title or app}: {text.strip()}"
    return None


def key_reason(combo: str, app: str, title: str, pending: str = "") -> str | None:
    """`pending` is what was typed into this window since the last Enter."""
    mods, key = normalise(combo)
    plain = tuple(sorted(mods))
    if key == "enter" or (terminal(app) and plain == ("ctrl",) and key in ("j", "m", "o")):
        if terminal(app):
            return f"Run in the terminal: {pending.strip() or 'the command on the current line'}"
        if CHATS.search(app) or CHATS.search(title):
            return f"Send in {title or app}" + (f": {pending.strip()}" if pending.strip() else "")
        if "ctrl" in mods:
            return "Press Ctrl+Enter, which usually sends or submits"
    if key in ("delete", "del") and re.search(r"nautilus|dolphin|thunar|nemo|pcmanfm|files", app, re.I):
        return "Delete the selected files"
    if key in QUIT.get(plain, ()):
        return f"Close {title or app} (unsaved work could be lost)"
    return None
