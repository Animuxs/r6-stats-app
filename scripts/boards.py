"""
boards.py
=========
Team boards: pages a team puts together itself, out of panels (any question or chart, a player, the map
pool, a scouting report, the next matches, notes...). A panel keeps what it's about, never its numbers, so
it's always worked out from the newest matches, and a board shared with a teammate shows their own stats.

A signed-in team shares its boards. Otherwise they're saved on this PC, or kept for the browser session on
the public website; the demo season has its own.
"""

from __future__ import annotations

import copy
import json
from dataclasses import asdict, dataclass
from typing import Any, Callable
from uuid import uuid4

import streamlit as st

from branding import local_preferences, preference_path, write_json
from chart_engine import AXES, CHART_METRICS, KINDS as CHARTS, SPLITS, WHO, ChartSpec
from session import Session
from team_accounts import AccountError
from team_runtime import shared_active, store

MAX_BOARDS, MAX_PANELS, MAX_NAME, MAX_TEXT = 20, 30, 60, 2000
_DOCUMENT = "boards"  # a signed-in team's, among its shared documents
_DEMO, _SESSION = "boards_demo", "boards_session"


@dataclass(frozen=True)
class Kind:
    """A kind of panel: its name on the menu, what's typed or picked for it, and whether it starts full width."""

    label: str
    icon: str
    about: str = ""  # the box for what it's about; none for a panel that needs nothing
    wide: bool = False


KINDS = {
    "ask": Kind("Answer to a question", ":material/chat:", "Question"),
    "chart": Kind("Chart", ":material/insights:", "What to draw"),
    "player": Kind("Player", ":material/person:", "Player"),
    "maps": Kind("Map pool", ":material/map:", "Team"),
    "opponent": Kind("Scouting report", ":material/search:", "Opponent"),
    "fixtures": Kind("Upcoming matches", ":material/event:"),
    "roster": Kind("Who's available", ":material/groups:", "Team"),
    "recap": Kind("Last session", ":material/history:"),
    "note": Kind("Note", ":material/sticky_note_2:", "Note"),
}


def panel(kind: str, about: str = "", spec: dict | None = None, wide: bool | None = None) -> dict[str, Any]:
    """A new panel. `about` is its question, chart request, player, team, opponent or text ("" for the usual one);
    `spec` a chart's exact settings, when it was made from the menus on Charts."""
    return {"id": uuid4().hex, "kind": kind, "about": about.strip()[:MAX_TEXT],
            "wide": KINDS[kind].wide if wide is None else wide, "spec": spec}


# boards to start from, each made of panels that need nothing filled in
TEMPLATES: dict[str, tuple[str, list[tuple]]] = {
    "Match prep": ("Your next opponent, your maps and who's playing",
                   [("opponent", "", None, True), ("maps", "", None, True), ("fixtures",), ("roster",)]),
    "Team review": ("How the last session went, and where the team stands",
                    [("recap", "", None, True), ("ask", "Analyze my team"), ("ask", "Who do I win most with?"),
                     ("chart", "Win rate by map"), ("chart", "Heatmap of win rate by map and side")]),
    "My progress": ("Your own numbers, form and what to work on",
                    [("player", "", None, True), ("chart", "My K/D over time"), ("ask", "What should I work on?")]),
    "Empty board": ("Pick every panel yourself", []),
}


def from_template(name: str) -> dict[str, Any]:
    return {"id": uuid4().hex, "name": name if TEMPLATES[name][1] else "New board",
            "panels": [panel(*p) for p in TEMPLATES[name][1]]}


# ------------------------------------------------------------- reading them --

def clean_spec(value: Any) -> dict[str, Any] | None:
    """A chart's saved settings, or None when they aren't ones this version can draw."""
    try:
        spec = ChartSpec(**value)
    except TypeError:
        return None
    text = lambda v: v is None or (isinstance(v, str) and len(v) <= MAX_TEXT)
    whole = lambda v: type(v) is int and 0 <= v <= 100_000
    ok = (spec.kind in list(CHARTS) and spec.metric in CHART_METRICS and spec.metric2 in (None, *CHART_METRICS)
          and spec.x in list(AXES) and spec.split in list(SPLITS) and spec.who in list(WHO)
          and spec.side in (None, "attack", "defense")
          and all(isinstance(v, list) and len(v) <= 200 and all(isinstance(i, str) and text(i) for i in v)
                  for v in (spec.players, spec.teams, spec.maps, spec.operators, spec.opponents, spec.events, spec.notes))
          and all(map(text, (spec.match_type, spec.stage, spec.since, spec.until)))
          and whole(spec.rolling) and whole(spec.limit) and (spec.last_matches is None or whole(spec.last_matches))
          and isinstance(spec.cumulative, bool))
    return asdict(spec) if ok else None


def clean(value: Any) -> list[dict[str, Any]]:
    """Saved boards (or a shared file's), without anything this version can't show. ValueError when they aren't
    boards at all."""
    if not isinstance(value, dict) or not isinstance(value.get("boards", []), list):
        raise ValueError("That isn't a team board: choose a file saved with Download this board.")
    boards, seen = [], set()

    def new(thing: Any) -> bool:
        """Whether it's something with an id of its own (its buttons go by it)."""
        key = thing.get("id") if isinstance(thing, dict) else None
        if not isinstance(key, str) or not key.isalnum() or len(key) > 32 or key in seen:
            return False
        seen.add(key)
        return True

    for board in value.get("boards", [])[:MAX_BOARDS]:
        if not new(board) or not isinstance(board.get("panels"), list):
            continue
        panels = []
        for p in board["panels"][:MAX_PANELS]:
            if not new(p) or p.get("kind") not in list(KINDS) or not isinstance(p.get("about", ""), str):
                continue
            spec = clean_spec(p["spec"]) if p.get("spec") else None
            if p.get("spec") and not spec:
                continue
            panels.append({"id": p["id"], "kind": p["kind"], "about": p.get("about", "")[:MAX_TEXT],
                           "wide": bool(p.get("wide")), "spec": spec})
        boards.append({"id": board["id"], "name": str(board.get("name") or "").strip()[:MAX_NAME] or "Board",
                       "panels": panels})
    return boards


def shared_file(board: dict[str, Any]) -> bytes:
    """One board as a file, to send to a teammate."""
    return json.dumps({"version": 1, "boards": [board]}, ensure_ascii=False, indent=1).encode("utf-8")


def from_file(data: bytes) -> list[dict[str, Any]]:
    """The boards in a teammate's file, as new ones of your own. ValueError when there are none."""
    if len(data) > 1_000_000:
        raise ValueError("That file is too large to be a team board.")
    try:
        boards = clean(json.loads(data))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        boards = []
    if not boards:
        raise ValueError("That isn't a team board: choose a file saved with Download this board.")
    for thing in boards + [p for b in boards for p in b["panels"]]:
        thing["id"] = uuid4().hex
    return boards


# ------------------------------------------------------ where they're saved --

def _path():
    return preference_path().with_name("boards.json")


def load(session: Session) -> list[dict[str, Any]]:
    if session.demo:
        if not session.has(_DEMO):
            session.set(_DEMO, [from_template("Match prep"), from_template("Team review")])
        return copy.deepcopy(session.get(_DEMO))
    if shared_active():
        return clean(store().document(session.team_token, _DOCUMENT)[0])
    if not local_preferences():
        return copy.deepcopy(session.get(_SESSION, []))
    try:
        return clean(json.loads(_path().read_text(encoding="utf-8")))
    except FileNotFoundError:
        return []
    except ValueError:  # not ours to lose: the next save starts a new file
        _path().replace(_path().with_name("boards-unreadable.json"))
        return []


def change(session: Session, edit: Callable[[list[dict[str, Any]]], None]) -> None:
    """Change the boards and save them. `edit` is given the newest ones, so when two people in a team change
    theirs at the same time, both changes are kept."""
    if not session.demo and shared_active():
        for attempt in range(5):
            value, revision = store().document(session.team_token, _DOCUMENT)
            boards = clean(value)
            edit(boards)
            try:
                store().save_document(session.team_token, _DOCUMENT, {"version": 1, "boards": boards}, revision)
                return
            except AccountError:  # someone saved in between: make the change to theirs
                if attempt == 4:
                    raise
    boards = load(session)
    edit(boards)
    if session.demo:
        session.set(_DEMO, boards)
    elif local_preferences():
        write_json({"version": 1, "boards": boards}, _path())
    else:
        session.set(_SESSION, boards)


def find(things: list[dict[str, Any]], key: str) -> dict[str, Any] | None:
    """The board or panel with this id, if it's still there (a teammate may have removed it)."""
    return next((t for t in things if t["id"] == key), None)


# ------------------------------------------------------------ the Pin button --

def _pin(board_id: str | None, new: dict[str, Any]) -> None:
    names = []

    def add(boards: list[dict[str, Any]]) -> None:
        board = find(boards, board_id) if board_id else None
        if board is None:
            board = from_template("Empty board")
            boards.append(board)
        board["panels"].append({**new, "id": uuid4().hex})
        names.append(board["name"])

    try:
        change(Session(), add)
        st.toast(f"Pinned to {names[-1]}. It's on Team board, in the Team menu.", icon=":material/push_pin:")
    except (AccountError, OSError) as error:
        st.toast(f"Couldn't pin it: {error}", icon=":material/error:")


def pin_button(session: Session, key: str, new: dict[str, Any]) -> None:
    """Pin what's on screen (an answer, a chart) to one of the team's boards."""
    with st.popover("Pin to a board", icon=":material/push_pin:",
                    help="Keep it on a Team board, always up to date with your newest matches"):
        boards = load(session)
        for board in boards:
            full = len(board["panels"]) >= MAX_PANELS
            st.button(board["name"], key=f"{key}_{board['id']}", on_click=_pin, args=(board["id"], new),
                      disabled=full, width="stretch")
        if len(boards) < MAX_BOARDS:
            st.button("A new board", key=f"{key}_new", icon=":material/add:", on_click=_pin, args=(None, new),
                      width="stretch")
