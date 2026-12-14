"""
menu.py
=======
The app's pages in its menu: their groups, names and icons, and the menu itself, laid out the way the person using
the app likes it (display_settings.py): along the top or in the sidebar, opening on the page they pick, and
without the pages they've taken out of it (each still a link or a question to the assistant away).
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

import streamlit as st

from tab import PAGES


@dataclass(frozen=True)
class MenuPage:
    name: str  # its key in tab.PAGES
    title: str
    icon: str


# the everyday pages first; the rest in a few menus, so the bar stays short
MENU: dict[str, tuple[MenuPage, ...]] = {
    "": (MenuPage("dashboard", "Dashboard", ":material/dashboard:"),
         MenuPage("ask", "Ask", ":material/chat:"),
         MenuPage("charts", "Charts", ":material/insights:")),
    "Stats": (MenuPage("players", "Players", ":material/person:"),
              MenuPage("coach", "Coach", ":material/sports:"),
              MenuPage("history", "Match History", ":material/history:"),
              MenuPage("teams", "Team Analytics", ":material/groups:"),
              MenuPage("operators", "Operator Analytics", ":material/target:"),
              MenuPage("export", "Export & share", ":material/ios_share:")),
    "Replays": (MenuPage("replay", "Round replay", ":material/play_circle:"),
                MenuPage("heatmaps", "Heat maps", ":material/blur_on:")),
    "Team": (MenuPage("board", "Team board", ":material/dashboard_customize:"),
             MenuPage("matchday", "Match day", ":material/event:"),
             MenuPage("team", "Team hub", ":material/badge:"),
             MenuPage("league", "League & Team", ":material/emoji_events:"),
             MenuPage("theme", "Team Theme", ":material/palette:")),
    "App": (MenuPage("display", "Display & accessibility", ":material/accessibility_new:"),
            MenuPage("devices", "Sync & devices", ":material/sync:"),
            MenuPage("privacy", "Privacy & offline", ":material/shield_lock:"),
            MenuPage("download", "Get the Windows app", ":material/download:")),
}
TITLES = {p.name: p.title for pages in MENU.values() for p in pages}
START = "dashboard"
KEPT = frozenset({START, "display"})  # always in the menu: the Dashboard, and where a page is put back
POSITIONS = ("top", "sidebar")


def navigation(start: str = START, hidden: Collection[str] = (), position: str = "top") -> st.navigation:
    """The menu: opening on `start`, without the pages `hidden` (unless they're KEPT or the start page)."""
    start = start if start in TITLES else START
    return st.navigation(
        {group: [st.Page(PAGES[p.name], title=p.title, icon=p.icon, default=p.name == start,
                         visibility="hidden" if p.name in hidden and p.name not in KEPT and p.name != start
                         else "visible")
                 for p in pages]
         for group, pages in MENU.items()},
        position=position if position in POSITIONS else "top")
