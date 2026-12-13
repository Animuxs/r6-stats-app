"""
season_export.py
================
The season as tables for a spreadsheet: the matches, every player's line in each, their totals, the maps, the
operators and every round, for the matches picked. The numbers are worked out by the same SQL as Ask and Charts
(ask_engine.METRICS), so a sheet always agrees with the app. A sheet is only worked out when it's asked for.

    SeasonExport(db, match_ids, me).sheets(["Matches", "Player totals"])  # {"Matches": rows, ...}
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ask_engine import METRICS, table_value
from metrics_engine import SIDE_NAMES
from stats_db import EVENT_SQL, STAGE_SQL, TYPE_SQL, StatsDB

Rows = list[dict[str, Any]]
# a player's numbers, the way the scoreboard and Ask show them: per match, over the season, on an operator
_LINE = ["rounds", "eps", "kills", "deaths", "assists", "kd", "kpr", "hs", "kost", "survival", "entry_kills",
         "entry_deaths", "clutches", "multikills", "trade_kills", "traded", "plants", "defuses"]
_TOTALS = ["matches", "wins", "losses", "win_rate", *_LINE]
_OPERATOR = ["rounds", "wins", "losses", "win_rate", "kills", "deaths", "kd", "kpr", "hs", "kost", "survival",
             "entry_kills", "entry_deaths", "clutches", "plants", "defuses"]
_ROUNDS = {"wins": "Rounds won", "losses": "Rounds lost", "win_rate": "Round win %"}  # on round rows, they're rounds
RESULTS = {1: "Win", 0: "Loss"}


def played(value: str | None) -> datetime | str | None:
    """When a match was played, as a date and time a spreadsheet can sort and filter by."""
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return value


@dataclass(frozen=True)
class Sheet:
    """One table of the export: what it holds, and whether it's in the workbook unless taken out."""

    name: str
    about: str
    make: Callable[[SeasonExport], Rows]
    usual: bool = True


class SeasonExport:
    """The season's tables for the matches picked (None: every one), from `me`'s side where it's about a side."""

    def __init__(self, db: StatsDB, match_ids: Iterable[str] | None = None, me: str | None = None):
        self.db = db
        self.ids = None if match_ids is None else list(match_ids)
        self.me = (me or "").casefold() or None

    def sheets(self, names: Iterable[str]) -> dict[str, Rows]:
        """The sheets with these names (of SHEETS), in SHEETS' order."""
        names = set(names)
        return {s.name: s.make(self) for s in SHEETS if s.name in names}

    # ------------------------------------------------------------------ helpers --

    def _only(self, alias: str) -> tuple[str, list[str]]:
        """The SQL that keeps the matches picked, and its parameters."""
        if self.ids is None:
            return "1", []
        return (f"{alias}.match_id IN ({', '.join('?' * len(self.ids))})" if self.ids else "0"), self.ids

    @staticmethod
    def _numbers(keys: list[str], rounds: bool = False) -> str:
        return ", ".join(f"{METRICS[k].round_sql if rounds else METRICS[k].match_sql} AS {k}" for k in keys)

    @staticmethod
    def _shown(row: dict[str, Any], keys: list[str], labels: dict[str, str] | None = None) -> dict[str, Any]:
        return {(labels or {}).get(k, METRICS[k].label): table_value(row[k], METRICS[k].kind) for k in keys}

    # ------------------------------------------------------------------- sheets --

    def matches(self) -> Rows:
        only, params = self._only("m")
        rows = self.db.query(
            f"""SELECT m.match_id, m.played_at, m.map, {TYPE_SQL} AS type, {STAGE_SQL} AS stage,
                       {EVENT_SQL} AS event, m.team0, m.team1, m.score0, m.score1, m.rounds, mp.team, mp.won
                FROM matches m LEFT JOIN match_players mp ON mp.match_id = m.match_id AND mp.player_key = ?
                WHERE {only} ORDER BY m.played_at DESC, m.match_id""", [self.me or "", *params])
        out = []
        for r in rows:
            row = {"Date": played(r["played_at"]), "Map": r["map"], "Match type": r["type"], "Stage": r["stage"],
                   "League or tournament": r["event"], "Team A": r["team0"], "Team B": r["team1"],
                   "Score A": r["score0"], "Score B": r["score1"], "Rounds": r["rounds"]}
            if self.me:
                mine = r["team"] in (0, 1)
                row |= {"Your team": (r["team0"], r["team1"])[r["team"]] if mine else None,
                        "Result": RESULTS.get(r["won"], "Draw") if mine else None}
            out.append(row | {"Match id": r["match_id"]})
        return out

    def player_lines(self) -> Rows:
        only, params = self._only("t")
        rows = self.db.query(
            f"""SELECT t.match_id, MIN(m.played_at) AS played_at, MIN(m.map) AS map, MIN(m.team0) AS team0,
                       MIN(m.team1) AS team1, MIN(t.player) AS player, MIN(t.team) AS team, MIN(t.won) AS won,
                       {self._numbers(_LINE)}
                FROM match_players t JOIN matches m ON m.match_id = t.match_id
                WHERE {only} GROUP BY t.match_id, t.player_key
                ORDER BY played_at DESC, t.match_id, team, eps DESC""", params)
        return [{"Date": played(r["played_at"]), "Map": r["map"], "Player": r["player"],
                 "Team": (r["team0"], r["team1"])[r["team"]] if r["team"] in (0, 1) else None,
                 "Opponent": (r["team1"], r["team0"])[r["team"]] if r["team"] in (0, 1) else None,
                 "Result": RESULTS.get(r["won"], "Draw"), **self._shown(r, _LINE), "Match id": r["match_id"]}
                for r in rows]

    def player_totals(self) -> Rows:
        (only, params), (theirs, _) = self._only("t"), self._only("x")
        names = self.db.players()
        rows = self.db.query(
            f"""SELECT t.player_key, MIN(t.player) AS player, {self._numbers(_TOTALS)},
                       (SELECT CASE x.team WHEN 0 THEN y.team0 ELSE y.team1 END FROM match_players x
                        JOIN matches y ON y.match_id = x.match_id WHERE x.player_key = t.player_key AND {theirs}
                        ORDER BY y.played_at DESC LIMIT 1) AS last_team
                FROM match_players t WHERE {only} GROUP BY t.player_key ORDER BY matches DESC, eps DESC""",
            params + params)
        return [{"Player": names.get(r["player_key"], r["player"]), "Latest team": r["last_team"],
                 **self._shown(r, _TOTALS)} for r in rows]

    def maps(self) -> Rows:
        """Each map: how many matches, and with `me`, their record, numbers and rounds won on each side."""
        only, params = self._only("m")
        counts = {r["map"]: r for r in self.db.query(
            f"SELECT m.map, COUNT(*) AS matches, SUM(m.rounds) AS rounds FROM matches m WHERE {only} "
            "GROUP BY m.map ORDER BY matches DESC, m.map", params)}
        if not self.me:
            return [{"Map": name, "Matches": r["matches"], "Rounds": r["rounds"]} for name, r in counts.items()]
        keys = ["matches", "wins", "losses", "win_rate", "eps", "kd", "kost"]
        mine = {r["map"]: r for r in self.db.query(
            f"SELECT m.map, {self._numbers(keys)} FROM match_players t JOIN matches m ON m.match_id = t.match_id "
            f"WHERE t.player_key = ? AND {only} GROUP BY m.map", [self.me, *params])}
        sides = {(r["map"], r["side"]): r["win_rate"] for r in self.db.query(
            f"SELECT m.map, t.side, {self._numbers(['win_rate'], rounds=True)} FROM round_players t "
            f"JOIN matches m ON m.match_id = t.match_id WHERE t.player_key = ? AND {only} GROUP BY m.map, t.side",
            [self.me, *params])}
        out = []
        for name, r in counts.items():
            row = {"Map": name, "Matches": r["matches"]}
            if name in mine:
                row |= {"Your matches": mine[name]["matches"],
                        **self._shown(mine[name], keys[1:], {"eps": "Your EPS", "kd": "Your K/D", "kost": "Your KOST %"}),
                        **{f"{SIDE_NAMES[s]} round win %": table_value(sides.get((name, s)), "pct")
                           for s in ("attack", "defense")}}
            out.append(row)
        return out

    def operators(self) -> Rows:
        only, params = self._only("t")
        names = self.db.players()
        rows = self.db.query(
            f"""SELECT t.player_key, MIN(t.player) AS player, t.operator, t.side, {self._numbers(_OPERATOR, rounds=True)}
                FROM round_players t WHERE t.operator IS NOT NULL AND t.operator != '' AND {only}
                GROUP BY t.player_key, t.operator, t.side ORDER BY t.player_key, rounds DESC, t.operator""", params)
        return [{"Player": names.get(r["player_key"], r["player"]), "Operator": r["operator"],
                 "Side": SIDE_NAMES.get(r["side"], r["side"]), **self._shown(r, _OPERATOR, _ROUNDS)} for r in rows]

    def rounds(self) -> Rows:
        only, params = self._only("t")
        rows = self.db.query(
            f"""SELECT t.*, m.played_at, m.map, m.team0, m.team1 FROM round_players t
                JOIN matches m ON m.match_id = t.match_id WHERE {only}
                ORDER BY m.played_at DESC, t.match_id, t.round, t.team, t.player_key""", params)
        yes = lambda v: "Yes" if v else ""  # noqa: E731
        return [{"Date": played(r["played_at"]), "Map": r["map"], "Round": r["round"], "Player": r["player"],
                 "Team": (r["team0"], r["team1"])[r["team"]] if r["team"] in (0, 1) else None,
                 "Side": SIDE_NAMES.get(r["side"], r["side"]), "Operator": r["operator"], "Site": r["site"],
                 "Result": {1: "Won", 0: "Lost"}.get(r["won"]), "Kills": r["kills"], "Died": yes(r["died"]),
                 "Assists": r["assists"], "Headshots": r["headshots"], "Entry kill": yes(r["entry_kill"]),
                 "Entry death": yes(r["entry_death"]), "Trade kills": r["trade_kills"], "Death traded": yes(r["traded"]),
                 "Planted": yes(r["planted"]), "Disabled the defuser": yes(r["defused"]), "KOST": yes(r["kost"]),
                 "Clutch won": f"1v{r['clutch']}" if r["clutch"] else "", "Match id": r["match_id"]} for r in rows]


SHEETS = (
    Sheet("Matches", "Each match: when, the map, its type, stage and league, the teams, the score and your result",
          SeasonExport.matches),
    Sheet("Player totals", "Every player over the matches picked: record, EPS, K/D, KOST and the rest",
          SeasonExport.player_totals),
    Sheet("Player lines", "Every player's scoreboard line in every match", SeasonExport.player_lines),
    Sheet("Maps", "Each map: how often it was played, and your record and side win rates on it", SeasonExport.maps),
    Sheet("Operators", "Every player's rounds on each operator and side, and how they went", SeasonExport.operators),
    Sheet("Round by round", "One row per player per round: side, operator, site, result and what they did "
          "(the biggest sheet)", SeasonExport.rounds, usual=False),
)
