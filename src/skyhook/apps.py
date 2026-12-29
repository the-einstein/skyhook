"""Find and start installed applications by the name a person would use."""

from __future__ import annotations

import configparser
import difflib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from . import niri


@dataclass(frozen=True)
class App:
    id: str
    name: str
    words: tuple[str, ...]


def _dirs() -> list[Path]:
    home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    system = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    extra = [str(Path.home() / ".local/share/flatpak/exports/share"), "/var/lib/flatpak/exports/share"]
    return [Path(d) / "applications" for d in dict.fromkeys([home, *system.split(":"), *extra]) if d]


def installed(dirs: list[Path] | None = None) -> list[App]:
    found: dict[str, App | None] = {}
    for d in dirs or _dirs():
        for f in sorted(d.rglob("*.desktop")) if d.is_dir() else ():
            app_id = str(f.relative_to(d)).replace("/", "-").removesuffix(".desktop")
            if app_id in found:
                continue
            cp = configparser.RawConfigParser(strict=False, delimiters=("=",), comment_prefixes=("#",))
            try:
                cp.read_string(f.read_text(errors="replace"))
                e = cp["Desktop Entry"]
            except (OSError, configparser.Error, KeyError):
                continue
            if e.get("Type") != "Application" or "true" in (e.get("NoDisplay"), e.get("Hidden")):
                found[app_id] = None
                continue
            words = (e.get("GenericName", ""), *e.get("Keywords", "").split(";"), app_id.split(".")[-1])
            found[app_id] = App(app_id, e.get("Name", app_id), tuple(w.lower() for w in words if w))
    return [a for a in found.values() if a]


def find(name: str, apps: list[App]) -> App | None:
    q = name.strip().lower()
    for test in (
        lambda a: a.name.lower() == q or a.id.lower() == q,
        lambda a: q in a.words,
        lambda a: re.search(rf"\b{re.escape(q)}\b", a.name.lower()),
    ):
        if hits := [a for a in apps if test(a)]:
            return min(hits, key=lambda a: len(a.name))
    close = difflib.get_close_matches(q, [a.name.lower() for a in apps], 1, 0.75)
    return next((a for a in apps if close and a.name.lower() == close[0]), None)


def _spawn(argv: list[str]) -> None:
    """Through niri, so the app outlives Skyhook and gets the session's environment."""
    niri.action("Spawn", command=argv)


def launch(app: App) -> None:
    _spawn(["gtk-launch", app.id])


def web_url(url: str) -> str:
    """Only plain web addresses: no file:, no custom schemes."""
    url = url.strip()
    if "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    parts.port  # raises ValueError for a bad port, as in "javascript:alert(1)"
    if parts.scheme not in ("http", "https") or not parts.hostname or any(c.isspace() for c in url):
        raise ValueError("only http and https addresses can be opened")
    return url


def open_url(url: str) -> None:
    _spawn(["xdg-open", web_url(url)])
