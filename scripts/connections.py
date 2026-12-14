"""
connections.py
==============
Everything the app reaches on the internet, when, and what goes with it; and offline mode, which turns all of it
off. The Privacy & offline page (privacy.py) shows both.

Your replays, matches, stats, notes, goals, team boards and settings are never sent anywhere: the app has no
account, no server of its own and no analytics. What it fetches is public (a newer version, team rosters, events
and logos), and offline mode stops even that, for someone using the app on this computer (saved in
desktop-settings.json next to the stats) or for the visit for anyone else.

    offline(), set_offline(on), remote(url), https_link(value), CONNECTIONS, OFFLINE_NOTE
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

_SETTING = "offline"         # desktop-settings.json
_STATE = "offline_mode"      # this visit's, kept by the Session


@dataclass(frozen=True)
class Connection:
    """One thing the app fetches from the internet."""

    what: str
    where: str
    when: str
    sends: str
    automatic: bool  # without a click (else only when you click for it)


CONNECTIONS = (
    Connection("Update check", "api.github.com", "When the Windows app opens, at most once an hour",
               "That a copy of the app is asking for its newest version", True),
    Connection("Team rosters", "raw.githubusercontent.com", "When the Windows app opens, at most once a day",
               "That a copy of the app is downloading the published NECC rosters", True),
    Connection("Team logos", "The logo's own address (NECC's are on images.leagueos.gg)",
               "When a page shows a logo saved as a web address, by your browser",
               "What any website visit sends: your IP address and browser", True),
    Connection("Liquipedia events", "liquipedia.net", "Only when you click Check Liquipedia on League & Team",
               "Which event pages to read, with the app's name", False),
    Connection("NECC school feed", "The feed's own address (NECC_R6_DATA_URL)",
               "Only when you click Sync NECC feed on League & Team", "That a copy of the app is reading the feed",
               False),
    Connection("Reporting a question", "github.com, in your browser",
               "Only when you click Send on a report", "The question and the app's answer, which you see, can "
                                                      "change and choose to send first", False),
)

# what's said where offline mode stops something: OFFLINE_NOTE.format("Liquipedia can be checked")
OFFLINE_NOTE = "Offline mode is on, so nothing goes online. {} when it's off, on **Privacy & offline**."

# never sent anywhere, online or off
NEVER_SENT = ("Your replays, and anything read from them", "Your matches, stats, notes, goals and team boards",
              "Your players' names and gamertags", "Your settings, theme and display settings",
              "Usage statistics: the app keeps none, and Streamlit's are turned off")


# -------------------------------------------------------------- this visit --

def _folder() -> Path:
    from stats_db import default_path  # read when it's needed, so tests can move it

    return default_path().parent


def _saved_here() -> bool:
    """Whether offline mode is kept on this computer: for someone using the app on it, never on the website."""
    import sources

    return sources.can_read_local_files()


def _visit():
    from session import Session

    return Session()


def offline() -> bool:
    """Whether offline mode is on: read once a visit, from this computer when the person is using it."""
    visit = _visit()
    if not visit.has(_STATE):
        from desktop_settings import setting

        visit.set(_STATE, _saved_here() and setting(_folder(), _SETTING, False))
    return visit.get(_STATE)


def set_offline(on: bool) -> bool:
    """Turn offline mode on or off from now on; True when it was saved on this computer (else, for this visit)."""
    _visit().set(_STATE, bool(on))
    if not _saved_here():
        return False
    from desktop_settings import save_setting

    save_setting(_folder(), _SETTING, bool(on))
    return True


def https_link(value, most=2048):
    """`value` if it's an https:// link with a host and no name or password in it (cut to `most` characters), else
    "": a logo or league link from a theme or a school catalog is anyone's, and one that can't be read at all, like
    "https://[", is no link."""
    value = str(value or "")
    try:
        parts = urlparse(value)
    except ValueError:  # "Invalid IPv6 URL"
        return ""
    return value[:most] if parts.scheme == "https" and parts.hostname and "@" not in parts.netloc else ""


def remote(url: str) -> str:
    """A picture's address to show: "" in offline mode when it's on the internet (a picture saved in the app,
    like an uploaded logo, always shows)."""
    return "" if url.startswith(("https://", "http://")) and offline() else url
