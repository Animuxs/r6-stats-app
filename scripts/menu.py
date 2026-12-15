"""
menu.py
=======
The app's menu (its pages, groups, names and icons are in menu_pages.py), laid out the way the person using
the app likes it (display_settings.py): along the top or in the sidebar, opening on the page they pick, and
without the pages they've taken out of it (each still a link or a question to the assistant away).
"""

from __future__ import annotations

from collections.abc import Collection

import streamlit as st

from menu_pages import MENU, TITLES
from tab import PAGES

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
