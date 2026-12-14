"""
replay_view.py
==============
The replay viewer (viewer/replay-viewer.js: each round played back on the map, full-round trails,
heat maps and time per callout) on the Replays pages (replay.py, heatmaps.py): one self-contained
HTML page in an iframe, holding the viewer, the floor images of the maps it shows and the matches'
positions (parser.parse_positions, read through the session's replay source).

Player names come from replays, so they're untrusted: the JSON is escaped so that nothing in it can
end the <script> it's in, and the viewer escapes every name it puts on the page.
"""

from __future__ import annotations

import base64
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

from parser import _display_map_name
from presentation import FONT_CSS, TOKENS_CSS
from sources import ReplaySource, match_label, match_time
from ui import md

VIEWER_DIR = Path(__file__).resolve().parent.parent / "viewer"
MAPS_DIR = VIEWER_DIR / "maps"
VIEWS = ("replay", "trails", "heat")
HEAT_HZ = 2             # samples a second kept per player when many matches go on the heat maps
MAX_HEAT_MATCHES = 10   # matches on the heat maps at once (each is a few hundred KB to a few MB)
STAGE_HEIGHT = "680px"  # the map's most height: a fixed size, as the page sizes itself to its content
FALLBACK_HEIGHT = 1100  # the page's height where Streamlit can't size it to its content
EMPTY = "No player positions in these replays. Positions are read from Year 11 replays and newer."
_SCRIPT_SAFE = {ord("<"): "\\u003c", ord(">"): "\\u003e", ord("&"): "\\u0026",
                0x2028: "\\u2028", 0x2029: "\\u2029"}


def script_json(value: Any) -> str:
    """JSON to put inside a <script>: nothing in it can close the tag or break the line."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).translate(_SCRIPT_SAFE)


def map_key(name: Any) -> str:
    """A map's name as the viewer compares them: "BankY10" and "bank" are the same map."""
    plain = re.sub(r"Y\d+(S\d+)?$", "", str(name or ""), flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9]", "", plain.lower())


def available() -> bool:
    """Whether the viewer's files are here (they're part of the app, next to the scripts folder)."""
    return (VIEWER_DIR / "replay-viewer.js").is_file() and (MAPS_DIR / "maps.json").is_file()


@lru_cache(maxsize=1)
def viewer_js() -> str:
    return (VIEWER_DIR / "replay-viewer.js").read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def maps() -> dict:
    return json.loads((MAPS_DIR / "maps.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=32)
def image_url(file: str) -> str | None:
    """A floor image as a data: URL, or None if it isn't in the maps folder."""
    path = MAPS_DIR / Path(file).name
    try:
        data = path.read_bytes()
    except OSError:
        return None
    types = {".webp": "image/webp", ".png": "image/png", ".jpg": "image/jpeg"}
    kind = types.get(path.suffix.lower(), "application/octet-stream")
    return f"data:{kind};base64," + base64.b64encode(data).decode("ascii")


def round_map(r: dict) -> str:
    m = r.get("map")
    return str(m.get("name") or "") if isinstance(m, dict) else str(m or "")


def images_for(matches: Iterable[dict], catalog: dict) -> dict[str, str]:
    """The floor images of the maps these matches were played on (only those: each is ~100 KB)."""
    played = {map_key(round_map(r)) for m in matches for r in m["data"].get("rounds", [])}
    found = {}
    for entry in catalog.get("maps", []):
        names = {map_key(n) for n in [entry.get("id"), entry.get("name"), *(entry.get("aliases") or [])]}
        if names & played:
            for floor in entry.get("floors") or []:
                if url := image_url(floor["image"]):
                    found[floor["image"]] = url
    return found


def thin(data: dict, hz: int = HEAT_HZ) -> dict:
    """A copy of a match's viewer data with at most `hz` samples a second per player (each track's
    last sample kept, so it still ends where the player died), for heat maps of many matches. The
    rounds say so (positions.hz), and the viewer still glides from one sample to the next."""
    gap = 1 / hz - 1e-6
    rounds = []
    for r in data.get("rounds", []):
        pos = r.get("positions")
        if not pos:  # a round with nothing to thin stays without positions, so the viewer can say so
            rounds.append(r)
            continue
        players = []
        for p in pos.get("players") or []:
            samples, kept, last = p.get("samples") or [], [], None
            for i, s in enumerate(samples):
                if last is None or s[0] - last >= gap or i == len(samples) - 1:
                    kept.append([s[0], s[1], s[2], s[3], round(s[4]) if len(s) > 4 else 0])
                    last = s[0]
            players.append({**p, "samples": kept})
        rounds.append({**r, "positions": {**pos, "hz": hz, "players": players}})
    return {**data, "rounds": rounds}


def viewer_match(name: str, data: dict, row: dict | None = None, label: str = "") -> dict:
    """One match for the viewer, from parse_positions' data: your team is the one the stats database
    says (the match's row in StatsDB.match_list), else the team of whoever recorded the replay."""
    ours = row.get("team") if row and row.get("team") in (0, 1) else data.get("ours")
    return {"id": name, "label": label or match_label(name, row), "data": {"rounds": data.get("rounds", [])}, "ours": ours}


def page(matches: list[dict], view: str = "replay", accent: str | None = None, empty: str = EMPTY,
         round_number: int | None = None) -> str:
    """The viewer as a page of its own: `matches` are viewer_match()es, `view` the one it opens on, `round_number`
    the first match's round it opens on: its place in the match, from 1, as the stats count them, which the game
    numbers more in a replay begun partway through a match (None or one it hasn't, the first)."""
    catalog = maps()
    options = {"maps": catalog, "images": images_for(matches, catalog), "matches": matches,
               "view": view if view in VIEWS else "replay", "stageHeight": STAGE_HEIGHT, "emptyMessage": empty,
               "round": round_number}
    theme = f":root{{--accent:{accent};}}" if accent and re.fullmatch(r"#[0-9a-fA-F]{6}", accent) else ""
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"><style>"
            + FONT_CSS + TOKENS_CSS + theme
            + "html,body{margin:0;background:var(--bg);color:var(--text);font-family:var(--sans);}"
            + "</style></head><body><div id=\"replay-viewer\"></div><script>" + viewer_js().replace("</", "<\\/")
            + "</script><script>R6Replay.mount(document.getElementById(\"replay-viewer\"), "
            + script_json(options) + ");</script></body></html>")


def show(html: str) -> None:
    """Put the viewer's page on the app's page, as tall as it is."""
    import streamlit as st

    if hasattr(st, "iframe"):
        st.iframe(html, height="content")
    else:  # Streamlit before 1.50
        import streamlit.components.v1 as components

        components.html(html, height=FALLBACK_HEIGHT, scrolling=True)


def accent() -> str | None:
    """The school theme's accent colour, for the viewer's buttons."""
    try:
        from branding import current_theme, readable_accent

        return readable_accent(current_theme()["primary"])
    except Exception:  # the viewer's own colours will do
        return None


# -------------------------------------------------------- the pages' shared parts --
def can_show(source: ReplaySource | None) -> bool:
    """Whether the session's replays have positions to show; says why not when they don't."""
    import streamlit as st

    if not available():
        st.warning("The replay viewer's files are missing from this copy of the app. Reinstall it to get them back.")
        return False
    if source is None or source.error:
        st.info("Open your replays on the **Dashboard** (a replay folder, or upload a match there) first. "
                "Rounds are played back from Year 11 replays and newer.")
        if source is not None and source.error:
            st.caption(md(source.error))
        st.page_link("report.py", label="Go to the Dashboard", icon=":material/dashboard:")
        return False
    if not source.matches():
        st.info("No matches in your replays yet. Play one, or upload a match on the **Dashboard**.")
        return False
    if not source.has_positions:
        st.info("The demo season's matches are made up, so there are no rounds to play back. "
                "Leave the demo season in the sidebar, then open your own replays on the **Dashboard**.")
        return False
    return True


def match_rows(db) -> dict[str, dict]:
    """The matches already in your stats, by replay folder name: for their map, result and team."""
    return {r["source"]: r for r in db.match_list(db.me())}


def picker_rows(source: ReplaySource, names: list[str], rows: dict[str, dict]) -> list[dict]:
    """A row for each of the replays `names`, for match_types' buttons: its type, league or tournament, stage and map
    from your stats (rows: match_rows'), or for a match not added yet, the kind of match and the map its replay says."""
    return [rows.get(n) or {"source": n, "type": source.match_type(n), "stage": None, "event": None,
                            "map": source.map_name(n)} for n in names]


def open_match_name(names: list[str], last_match: dict | None) -> str | None:
    """Which of the replays is the match open on the Dashboard, if any."""
    played = (last_match or {}).get("played_at")
    return next((n for n in names if played and match_time(n) == played), None)


def map_note(matches: list[dict]) -> str | None:
    """A line about maps that aren't lined up with their floor images yet (drawn on a grid)."""
    catalog = maps()
    lined_up = {map_key(n) for e in catalog.get("maps", []) if e.get("floors")
                for n in [e.get("id"), e.get("name"), *(e.get("aliases") or [])]}
    grid = sorted({_display_map_name(round_map(r)) for m in matches for r in m["data"].get("rounds", [])
                   if round_map(r) and map_key(round_map(r)) not in lined_up})
    if not grid:
        return None
    one = len(grid) == 1
    return (f"{' and '.join(filter(None, [', '.join(grid[:-1]), grid[-1]]))} {'has' if one else 'have'} no floor plans here yet, "
            f"so {'it is' if one else 'they are'} drawn on a 5 m grid.")


def warnings_note(warnings: list[str]) -> str | None:
    if not warnings:
        return None
    shown = "; ".join(dict.fromkeys(warnings))
    return "Some of the replay couldn't be read: " + (shown[:300] + "…" if len(shown) > 300 else shown)
