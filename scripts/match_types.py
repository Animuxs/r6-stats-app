"""
match_types.py
==============
What kind of match each one is (game day, scrim, practice...), its stage of the season (Swiss stage, playoffs,
finals...) and the league or tournament it was for: the boxes to set them, the buttons to show only some (and on
some pages, one map's), and a team's season by day, stage, opponent or map, to look at any part of it without
changing what counts. Match History, Team Analytics, Players, Operator Analytics, the Replays pages and the
Dashboard use them.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from hashlib import md5
from typing import Any, Callable, Iterable

import streamlit as st

from ask_engine import named_team, rate
from session import Session
from stats_db import EVENT, MATCH_TYPES, STAGES, BadNote, StatsDB, nice_day, nice_time
from ui import md

NIGHT = timedelta(hours=5)  # a match that starts before 5 AM is part of the evening before
# pick()'s rows of buttons: (label, the rows' column, the order of its values, the button for a row without one)
_BUTTONS = (("Match types", "type", MATCH_TYPES, "No type"),
            ("Leagues and tournaments", "event", (), "No league or tournament"),
            ("Stages", "stage", STAGES, "No stage"))
_MAPS = ("Maps", "map", (), "Map not known")


def matches(n: int) -> str:
    return f"{n} match{'es' if n != 1 else ''}"


# ------------------------------------------------------------------ setting --

def boxes(key: str, unset: str = "Leave as is") -> None:
    """The boxes for a match's type, stage and event: one on the list, or a name typed in."""
    league = Session().competition["name"]  # yours, saved on League & Team
    with Session().stats() as db:
        lists = (("Match type", "type", MATCH_TYPES, db.types(), "What the replay says"),
                 ("Stage", "stage", STAGES, db.stages(), "No stage"),
                 (EVENT, "event", (league,) if league else (), db.events(), "None"))
    for column, (label, name, known, used, none) in zip(st.columns(3), lists):
        column.selectbox(label, ["", *known, *(v for v in used if v not in known)], index=None, key=f"{key}_{name}",
                         format_func=lambda v, none=none: v or none, placeholder=unset, accept_new_options=True,
                         help="Pick one, or type a name of your own")


def chosen(key: str) -> list[str | None]:
    """The type, stage and event in those boxes, None for one left as it is."""
    return [Session().get(f"{key}_{name}") for name in ("type", "stage", "event")]


def _set(key: str, match_ids: list[str]) -> None:
    session = Session()
    try:
        with session.stats() as db:
            db.set_type(match_ids, *chosen(key))
    except BadNote as error:
        st.toast(str(error), icon=":material/error:")
        return
    st.toast(f"Set {matches(len(match_ids))}.", icon=":material/check:")
    for name in ("type", "stage", "event"):
        session.set(f"{key}_{name}", None)


def menu(key: str, match_ids: list[str]) -> None:
    """Set the type, stage and event of these matches, all at once."""
    with st.popover(f"Set match type · {matches(len(match_ids))}", icon=":material/label:", disabled=not match_ids):
        st.caption("What kind of match this was, its stage of the season, and the league or tournament it was for. Ask "
                   "and Charts understand them too: \"our record in playoffs\".")
        boxes(key)
        st.button(f"Set {matches(len(match_ids))}", key=f"{key}_set", type="primary", on_click=_set,
                  args=(key, match_ids), disabled=not any(v is not None for v in chosen(key)))


# ------------------------------------------------------------------ showing --

def _in_order(values: Iterable[str], order: tuple[str, ...]) -> list[str]:
    return sorted(set(values), key=lambda v: (order.index(v) if v in order else len(order), v.casefold()))


def pick(rows: list[dict[str, Any]], key: str, maps: bool = False) -> tuple[list[dict[str, Any]], str]:
    """filtered's rows, and what was picked to get them, in words ("Scrim · Playoffs", or "" for every match)."""
    session, picks = Session(), []
    for label, name, order, none in _BUTTONS + ((_MAPS,) if maps else ()):
        values = {r[name] for r in rows if r[name]}
        if name == "stage":  # "Playoffs" is all of them: "Playoffs: Semifinals", "Playoffs: Finals"...
            values |= {v.split(": ")[0] for v in values}
        options = _in_order(values, order)
        options += [none] if any(not r[name] for r in rows) else []
        if len(options) < 2:
            continue
        box = f"{key}_{name}s"
        if session.get(box) not in options:  # its last match changed since
            session.set(box, None)
        if picked := st.pills(label, options, format_func=md, key=box):
            picks.append(picked)
            rows = [r for r in rows if (r[name] or none) == picked or
                    (name == "stage" and (r[name] or "").startswith(picked + ": "))]
    return rows, " · ".join(picks)


def filtered(rows: list[dict[str, Any]], key: str, maps: bool = False) -> list[dict[str, Any]]:
    """The rows (StatsDB.match_list's or team_matches') of the type, event and stage picked, and with maps, the map.
    A click switches from one to another, and another click shows every match again."""
    return pick(rows, key, maps)[0]


def scope(rows: list[dict[str, Any]], key: str, maps: bool = False) -> tuple[list[str] | None, str]:
    """filtered's buttons, for a page that works its numbers out in SQL: the ids of the matches picked (None when
    that's every one, so a query needs no list of them), and what was picked, in words ("Scrim · Playoffs", or "")."""
    shown, picked = pick(rows, key, maps)
    return ([r["match_id"] for r in shown] if len(shown) < len(rows) else None), picked


def rows_key(key: str, rows: list[Any]) -> str:
    """The key of a table you can tick rows in. It changes with the rows: a tick is never left on another one."""
    return f"{key}_rows_{md5(repr(rows).encode()).hexdigest()[:12]}"


def ticked(table: list[dict[str, Any]], key: str, **options: Any) -> list[int]:
    """A table to tick rows in, and the ones ticked."""
    picked = st.dataframe(table, hide_index=True, on_select="rerun", selection_mode="multi-row", key=key, **options)
    return [i for i in picked.selection.rows if i < len(table)]


# --------------------------------------------------------------- the season --

def _day(r: dict[str, Any]) -> str:
    try:
        evening = datetime.strptime(r["played_at"] or "", "%Y-%m-%d %H:%M:%S") - NIGHT
    except ValueError:
        return "No date"
    return f"{evening:%a}, {nice_day(f'{evening:%Y-%m-%d}')}"


def opponent(r: dict[str, Any]) -> str:
    """The team this one played, when it has a name of its own."""
    other = r["team1"] if r["team"] == 0 else r["team0"]
    return other.strip() if named_team(other) else ""


# the ways to look at a season: what a match's row is called in each
VIEWS: dict[str, Callable[[dict[str, Any]], str]] = {
    "Day": _day,
    "Match type": lambda r: r["type"] or "No type",
    "Stage": lambda r: r["stage"] or "No stage",
    EVENT: lambda r: r["event"] or "No league or tournament",
    "Opponent": lambda r: opponent(r) or "No team name",
    "Map": lambda r: r["map"] or "Unknown map",
    "Month": lambda r: nice_day((r["played_at"] or "")[:7]) or "No date",
    "Match": lambda r: f"{nice_time(r['played_at']) or 'No date'} · {r['map'] or 'Unknown map'}",
}


def season_table(db: StatsDB, rows: list[dict[str, Any]], view: str) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """A team's matches (StatsDB.team_matches) a day, stage, opponent... at a time: how the team did, and its matches."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault(VIEWS[view](r) if view != "Match" else r["match_id"], []).append(r)
    order = {"Match type": MATCH_TYPES, "Stage": STAGES}.get(view)
    names = _in_order(groups, order) if order else list(groups)
    if view not in ("Day", "Match"):  # matches without one come after the rest, not between them
        names.sort(key=lambda n: n.startswith(("No ", "Unknown ")))
    rounds: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for r in db.query(f"SELECT match_id, team, side, SUM(won = 1) AS won, SUM(won = 0) AS lost FROM team_rounds WHERE "
                      f"match_id IN ({', '.join('?' * len(rows))}) GROUP BY match_id, team, side", [r["match_id"] for r in rows]):
        rounds.setdefault((r["match_id"], r["team"]), []).append(r)
    table = []
    for name in names:
        group = groups[name]
        sides = [s for r in group for s in rounds.get((r["match_id"], r["team"]), [])]

        def won(*which: str) -> tuple[int, int]:
            return tuple(sum(s[k] or 0 for s in sides if not which or s["side"] in which) for k in ("won", "lost"))

        together = lambda values: ", ".join(dict.fromkeys(v for v in values if v))
        row = {view: VIEWS[view](group[0])}
        if view in ("Day", "Match"):
            row |= {"Against": together(opponent(r) for r in group), "Type": together(r["type"] for r in group),
                    "Stage": together(r["stage"] for r in group), EVENT: together(r["event"] for r in group)}
        all_rounds, attack, defense = won(), won("attack"), won("defense")
        row |= {"Maps": len(group), "Map W–L": f"{sum(r['won'] == 1 for r in group)}–{sum(r['won'] == 0 for r in group)}",
                "Round W–L": f"{all_rounds[0]}–{all_rounds[1]}", "Round win %": rate(all_rounds[0], sum(all_rounds)),
                "Attack win %": rate(attack[0], sum(attack)), "Defense win %": rate(defense[0], sum(defense))}
        table.append((row, group))
    return table


def score(r: dict[str, Any]) -> str:
    """A team's score in a match, its own first."""
    return f"{r['score0']}–{r['score1']}" if r["team"] == 0 else f"{r['score1']}–{r['score0']}"


def matches_table(rows: list[dict[str, Any]]) -> None:
    """Each of a team's matches (StatsDB.team_matches), newest first."""
    st.dataframe([{"When": nice_time(r["played_at"]), "Map": r["map"], "Against": opponent(r), "Type": r["type"],
                   "Stage": r["stage"], EVENT: r["event"], "Score": score(r), "Result": {1: "Win", 0: "Loss"}.get(r["won"], "Draw"),
                   "Players": r["players"]} for r in rows], hide_index=True)


def season(key: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The whole season at once, any way you like; the matches of the rows ticked in it (none ticked: every match
    shown). Looking at a day or a stage takes nothing out of the season."""
    shown = filtered(rows, key)
    view = st.segmented_control("Show the season by", list(VIEWS), default="Day", key=f"{key}_view") or "Day"
    with Session().stats() as db:
        table = season_table(db, shown, view)
    percent = {c: st.column_config.ProgressColumn(c, format="%.0f%%", min_value=0, max_value=100)
               for c in ("Round win %", "Attack win %", "Defense win %")}
    ids = [[r["match_id"] for r in group] for _, group in table]
    # every row in sight up to ten, with room left under them for the scrollbar a narrow screen adds
    height = 35 * (min(len(table), 10) + 1) + 18
    picked = ticked([row for row, _ in table], rows_key(key, ids), column_config=percent, height=height)
    if picked:
        shown = [r for i in sorted(picked) for r in table[i][1]]
    say, setting = st.columns([3, 2], vertical_alignment="center")
    say.caption(f"**Showing {matches(len(shown))} of {len(rows)}.** " + (
        "Untick them to see every match again." if picked else "Tick a row to see only that: one day, one stage, one "
        "opponent... Nothing is taken out of the season."))
    with setting:
        menu(key, [r["match_id"] for r in shown])
    return shown
