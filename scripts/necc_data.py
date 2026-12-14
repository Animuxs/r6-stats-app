"""Normalize a public or exported NECC Rainbow Six school catalog."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.request import Request, urlopen

MAX_CATALOG_BYTES = 2 * 1024 * 1024


def _list(value: Any) -> list:
    """`value` if it's a list, else none: a catalog is anyone's file, so a number where a list goes is no list."""
    return value if isinstance(value, list) else []


def _text(value: Any, default: str = "") -> str:
    """`value` if it's text with something in it, else `default`."""
    return value if isinstance(value, str) and value.strip() else default


def _logo(value: Any) -> str | None:
    """`value` if it's an https:// address of a picture, else None: a catalog is anyone's file, and an address from
    it is fetched by whatever shows the logo, so nothing but a plain HTTPS link is kept."""
    if not isinstance(value, str) or len(value) > 2048:
        return None
    url = urlparse(value.strip())
    return value.strip() if url.scheme == "https" and url.hostname and not url.username and not url.password else None


def _color(value: Any) -> str | None:
    """`value` if it's a #rrggbb color, else None (it goes into a page's styles)."""
    return value if isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value) else None


def _roster(team: dict[str, Any]) -> list[str]:
    raw = _list(team.get("roster") or team.get("players") or team.get("members"))
    names = []
    for player in raw:
        name = player if isinstance(player, str) else (
            player.get("name") or player.get("username") if isinstance(player, dict) else None)
        if isinstance(name, str) and name.strip():
            names.append(name.strip())
    return list(dict.fromkeys(names))


def normalize_school_catalog(payload: Any) -> list[dict[str, Any]]:
    """Convert a simple schools/teams JSON response to the UI's stable shape.

    Expected top-level shape: {"schools": [{"name": ..., "teams": [...]}]}.
    Team entries may provide game, roster/players, standings, and matches.
    """
    if isinstance(payload, dict):
        payload = payload.get("schools", payload.get("data"))
    if not isinstance(payload, list):
        raise ValueError("Catalog must be a JSON array or an object containing a schools array.")

    schools = []
    for source in payload:
        if not isinstance(source, dict):
            continue
        name = source.get("name") or source.get("school") or source.get("institution")
        if not isinstance(name, str) or not name.strip():
            continue
        raw_teams = _list(source.get("teams") or source.get("rosters"))
        teams = []
        for raw_team in raw_teams:
            if not isinstance(raw_team, dict):
                continue
            game = str(raw_team.get("game") or raw_team.get("title") or "").strip()
            if game and not re.search(r"rainbow\s*six|\br6\b|siege", game, re.I):
                continue
            teams.append({
                "name": _text(raw_team.get("name")) or _text(raw_team.get("team"), "Rainbow Six"),
                "id": raw_team.get("id"),
                "division": _text(raw_team.get("division")),
                "primary_color": _color(raw_team.get("primary_color")),
                "logo_url": _logo(raw_team.get("logo_url")),
                "game": game or "Rainbow Six Siege",
                "roster": _roster(raw_team),
                "standings": raw_team.get("standings") or source.get("standings"),
                "matches": _list(raw_team.get("matches") or source.get("matches")),
            })
        if not teams and source.get("roster"):
            teams.append({
                "name": _text(source.get("team_name"), "Rainbow Six"),
                "game": "Rainbow Six Siege",
                "roster": _roster(source),
                "standings": source.get("standings"),
                "matches": _list(source.get("matches")),
            })
        schools.append({
            "name": name.strip(),
            "logo_url": _logo(source.get("logo_url") or source.get("logo")),
            "primary_color": _color(source.get("primary_color") or source.get("color")),
            "teams": teams,
        })
    if not schools:
        raise ValueError("No schools with names were found in this catalog.")
    return sorted(schools, key=lambda school: school["name"].casefold())


def fetch_school_catalog(url: str | None = None) -> list[dict[str, Any]]:
    """Fetch the configured NECC feed; the deployment owner supplies its URL."""
    feed_url = (url or os.environ.get("NECC_R6_DATA_URL", "")).strip()
    if not feed_url or urlparse(feed_url).scheme != "https":
        raise ValueError("Set NECC_R6_DATA_URL to an HTTPS JSON feed.")
    request = Request(feed_url, headers={"Accept": "application/json", "User-Agent": "R6MatchStats/1"})
    with urlopen(request, timeout=10) as response:
        body = response.read(MAX_CATALOG_BYTES + 1)
    if len(body) > MAX_CATALOG_BYTES:
        raise ValueError("The school catalog exceeds the 2 MB limit.")
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("The configured NECC feed did not return valid JSON.") from error
    return normalize_school_catalog(payload)


def bundled_school_catalog() -> list[dict[str, Any]]:
    """Verified LeagueOS season snapshot shipped with every desktop build."""
    return normalize_school_catalog(json.loads(Path(__file__).with_name("necc_season.json").read_text(encoding="utf-8")))
