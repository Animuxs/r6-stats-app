"""
display_settings.py
===================
How the app looks and where things are, for the person using it: text size, contrast, the colors of a win and a
loss, headings, line spacing, animations, the page width, where the menu and the assistant sit, the page the app
opens on and the pages taken out of the menu.

They're saved on this computer (display.json, next to the stats) for someone using the app on it, and kept for the
visit only for anyone else. Nothing about them is sent anywhere. Each setting only adds CSS when it isn't the
usual one, so the usual look costs nothing.

    Display.load(path), display.save(path), current(), apply(display), display.css()
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any

from menu import KEPT, POSITIONS, START, TITLES

# the choices for each setting, the usual one first
TEXT_SIZES = {"Smaller": 14, "Normal": 16, "Large": 18, "Larger": 20, "Largest": 22}  # the root size, in pixels
CONTRASTS = ("Standard", "High")
# a win and a loss (text on the dark panels, always with a word or a sign too), then their high-contrast shades.
# Blue and orange stay apart for red-green colour blindness (the most common), where green and red can look alike.
RESULT_COLORS = {"Green and red": (("#86b99f", "#e17e69"), ("#a6efc0", "#ffab96")),
                 "Blue and orange": (("#6cb4ee", "#f0a35e"), ("#9fd0ff", "#ffc285"))}
HEADINGS = ("Team style", "Plain")  # condensed capitals, or plain words in the body font
SPACINGS = ("Normal", "Roomy")
WIDTHS = ("Full width", "Centered")
CORNERS = ("Bottom right", "Bottom left")
FILE = "display.json"
_STATE = "display_settings"  # this visit's settings, kept by the Session


def _pick(value: Any, choices: Any, usual: Any) -> Any:
    return value if isinstance(value, str) and value in choices else usual


@dataclass(frozen=True)
class Display:
    """One person's display settings. The defaults are the app's usual look."""

    text: str = "Normal"
    contrast: str = "Standard"
    results: str = "Green and red"
    headings: str = "Team style"
    spacing: str = "Normal"
    motion: bool = True  # animations and transitions
    width: str = "Full width"
    menu: str = "top"
    assistant: str = "Bottom right"
    start: str = START
    hidden: tuple[str, ...] = field(default=())

    @classmethod
    def clean(cls, value: Any) -> Display:
        """Settings from anything (a saved file, a form): each one a known choice, else the usual one."""
        value = value if isinstance(value, dict) else {}
        hidden = value.get("hidden")
        hidden = tuple(dict.fromkeys(p for p in hidden if p in TITLES and p not in KEPT)) \
            if isinstance(hidden, (list, tuple)) else ()
        return cls(text=_pick(value.get("text"), TEXT_SIZES, "Normal"),
                   contrast=_pick(value.get("contrast"), CONTRASTS, "Standard"),
                   results=_pick(value.get("results"), RESULT_COLORS, "Green and red"),
                   headings=_pick(value.get("headings"), HEADINGS, "Team style"),
                   spacing=_pick(value.get("spacing"), SPACINGS, "Normal"),
                   motion=value.get("motion") is not False,
                   width=_pick(value.get("width"), WIDTHS, "Full width"),
                   menu=_pick(value.get("menu"), POSITIONS, "top"),
                   assistant=_pick(value.get("assistant"), CORNERS, "Bottom right"),
                   start=_pick(value.get("start"), TITLES, START),
                   hidden=hidden)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self) | {"hidden": list(self.hidden)}

    def changed(self) -> list[str]:
        """The settings that aren't the usual ones."""
        usual = Display()
        return [f.name for f in fields(self) if getattr(self, f.name) != getattr(usual, f.name)]

    # -------------------------------------------------------------- saving --

    @classmethod
    def load(cls, path: Path) -> Display:
        try:
            return cls.clean(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return cls()

    def save(self, path: Path) -> None:
        from branding import write_json  # written whole, then swapped in, so a crash never leaves half a file

        write_json(self.as_dict(), path)

    # ----------------------------------------------------------------- look --

    def css(self) -> str:
        """The CSS for the settings that aren't the usual ones ("" for the usual look). Colors are set on
        html:root, which wins over the :root the theme sets later on the page."""
        out = []
        if self.text != "Normal":
            out.append(f"html {{font-size:{TEXT_SIZES[self.text]}px;}}")
        high = self.contrast == "High"
        if self.results != "Green and red" or high:
            win, loss = RESULT_COLORS[self.results][high]
            out.append(f"html:root {{--pos:{win};--neg:{loss};}}")
        if high:
            out.append(_HIGH_CONTRAST)
        if self.headings == "Plain":
            out.append(_PLAIN_HEADINGS)
        if self.spacing == "Roomy":
            out.append(_ROOMY)
        if not self.motion:
            out.append(_STILL)
        if self.width == "Centered":
            out.append(".stMainBlockContainer {max-width:1200px!important;margin:0 auto;}")
        if self.assistant == "Bottom left":
            out.append(".st-key-r6_assistant {right:auto!important;left:max(16px,env(safe-area-inset-left,0px));}")
        return "\n".join(out)


# brighter text, borders and outlines, captions as bright as the rest, links underlined, no glow behind the page
_HIGH_CONTRAST = """html:root {--text:#ffffff;--dim:#e3ebf3;--border:#8aa2bf;--panel:#0a1521;--row:#10223a;}
.stApp {background:var(--bg)!important;}
[data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] *, [data-testid="stWidgetLabel"] *,
[data-testid="stMetricLabel"] *, [data-testid="stExpander"] summary * {color:var(--dim)!important;opacity:1!important;}
.stMarkdown a, [data-testid="stCaptionContainer"] a, [data-testid="stPageLink"] a span {text-decoration:underline!important;}
[data-baseweb="select"] > div, [data-baseweb="input"], [data-baseweb="textarea"], button[kind="secondary"],
[data-testid="stExpander"] details {border-color:var(--border)!important;}
*:focus-visible {outline:3px solid #ffffff!important;outline-offset:2px!important;}"""
_PLAIN_HEADINGS = """h1, h2, h3, h4, .identity-name, [data-testid="stTopNav"] a, [data-testid="stTopNavSection"] p,
table.pl th {text-transform:none!important;letter-spacing:normal!important;font-family:var(--sans)!important;}"""
_ROOMY = """.stMarkdown p, .stMarkdown li, [data-testid="stCaptionContainer"] p {line-height:1.8!important;
letter-spacing:.02em;word-spacing:.08em;}
.stMarkdown p, .stMarkdown ul, .stMarkdown ol {margin-bottom:.9em;}"""
_STILL = "*, *::before, *::after {animation:none!important;transition:none!important;scroll-behavior:auto!important;}"


# ------------------------------------------------------------ this visit --

def _path() -> Path:
    from stats_db import default_path  # read when it's needed, so tests can move it

    return default_path().parent / FILE


def saved_here() -> bool:
    """Whether the settings are kept on this computer: for someone using the app on it, never on the website."""
    import sources

    return sources.can_read_local_files()


def _visit():
    from session import Session

    return Session()


def current() -> Display:
    """This visit's settings: read once a visit, from this computer when the person is using it."""
    visit = _visit()
    if not visit.has(_STATE):
        visit.set(_STATE, Display.load(_path()) if saved_here() else Display())
    return visit.get(_STATE)


def apply(display: Display) -> bool:
    """Use these settings from now on; True when they were saved on this computer (else, for this visit)."""
    _visit().set(_STATE, display)
    if not saved_here():
        return False
    display.save(_path())
    return True


def update(**changes: Any) -> Display:
    """The settings with these changed (then cleaned), put to use."""
    display = Display.clean(replace(current(), **changes).as_dict())
    apply(display)
    return display


def adjust(changes: dict[str, Any]) -> Display:
    """The assistant's changes ("make the text bigger"): the text size a step up or down (+1 or -1), or a
    setting's new value."""
    now = current()
    if isinstance(step := changes.get("text"), int) and not isinstance(step, bool):
        sizes = list(TEXT_SIZES)
        changes = changes | {"text": sizes[max(0, min(len(sizes) - 1, sizes.index(now.text) + step))]}
    return update(**changes)
