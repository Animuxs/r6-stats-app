"""
menu_pages.py
=============
The app's pages in its menu: their groups, names and icons. Without Streamlit, so what names the pages (the
assistant) runs in the browser edition too; menu.py lays the menu out.
"""

from __future__ import annotations

from dataclasses import dataclass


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
