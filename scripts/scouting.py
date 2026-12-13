"""
scouting.py
===========
A scouting report on a team you've played, for Match day: every meeting, the maps you played them on, who on
your side does best against them and the players of theirs your stats have. Opponents are found by the name
the replays give them (ask_engine.OPPONENT_SQL: trimmed, never Ranked's "ENEMY TEAM"), from your side.

Given your team, it plans the map veto too: every map of your pool (map_pool.py), best first, with your record
against them on it, and the map to pick and the one to ban (map_pool.veto_hint). That needs no meeting, so a team
you've never played gets one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ask_engine import METRICS, OPPONENT_SQL, opponent_names, rate
from map_pool import UNKNOWN_MAP, map_pool, veto_hint
from stats_db import StatsDB, nice_day


@dataclass
class Scout:
    opponent: str
    meetings: list[dict[str, Any]] = field(default_factory=list)  # newest first
    record: tuple[int, int, int] = (0, 0, 0)                    # wins, losses, draws
    maps: list[dict[str, Any]] = field(default_factory=list)      # most played first
    ours: list[dict[str, Any]] = field(default_factory=list)      # your side's players against them, best EPS first
    theirs: list[dict[str, Any]] = field(default_factory=list)    # their players your stats have, best EPS first
    veto: list[dict[str, Any]] = field(default_factory=list)      # your map pool, best share of rounds won first
    pick_ban: tuple[dict[str, Any], dict[str, Any]] | None = None  # map_pool.veto_hint: (your best, your worst)

    @property
    def headline(self) -> str:
        wins, losses, draws = self.record
        played = wins + losses + draws
        if not played:
            return f"You haven't played {self.opponent} in the matches in your stats."
        result = f"{wins}–{losses}" + (f"–{draws}" if draws else "")
        last = self.meetings[0]
        when = f" on {last['When']}" if last["When"] else ""
        return (f"{played} meeting{'s' if played != 1 else ''} with {self.opponent}: {result}. "
                f"Last{when}: {last['Result'].lower()} {last['Score']} on {last['Map']}.")

    @property
    def veto_advice(self) -> str:
        """The map to pick and the one to ban, from your share of rounds won on each ("" with too little to go on)."""
        if not self.pick_ban:
            return ""
        best, worst = self.pick_ban
        return (f"Pick {best['map']}: {best['round_win']:.0f}% of rounds won over {best['maps']} maps. "
                f"Ban {worst['map']}: {worst['round_win']:.0f}% over {worst['maps']} maps.")

    def sheets(self) -> dict[str, list[dict[str, Any]]]:
        """The report's tables, by name, to send to the team: the maps first (the veto plan, then the meetings'
        maps), then the players, then every meeting; a table with nothing in it is left out."""
        tables = {"Map veto": self.veto, "Maps": self.maps, "Their players": self.theirs, "Your players": self.ours,
                  "Meetings": self.meetings}
        return {name: rows for name, rows in tables.items() if rows}


def _players(db: StatsDB, ids: list[str], me: str, same_side: bool) -> list[dict[str, Any]]:
    """Each player on your side (or theirs) over the matches `ids`, best EPS first."""
    if not ids:
        return []
    keys = ["matches", "kd", "eps", "kost", "entry"]
    select = ", ".join(f"{METRICS[k].match_sql} AS {k}" for k in keys)
    rows = db.query(
        f"""SELECT MAX(t.player) AS player, {select} FROM match_players t JOIN matches m ON m.match_id = t.match_id
            WHERE t.match_id IN ({', '.join('?' * len(ids))})
              AND {'' if same_side else 'NOT '}EXISTS (SELECT 1 FROM match_players s WHERE s.match_id = t.match_id
                                                        AND s.player_key = ? AND s.team = t.team)
            GROUP BY t.player_key""", [*ids, me])
    rows.sort(key=lambda r: (-(r["eps"] or 0), r["player"].casefold()))
    return [{"Player": r["player"], "Matches": r["matches"],
             "K/D": round(r["kd"], 2) if r["kd"] is not None else None,
             "EPS": round(r["eps"]) if r["eps"] is not None else None,
             "KOST %": round(r["kost"]) if r["kost"] is not None else None, "Entry +/-": r["entry"]} for r in rows]


def same_team(a: str | None, b: str | None) -> bool:
    """Whether two team names are the same team: any case (accents too: SQLite's LOWER only knows ASCII), any spacing."""
    return bool(a and b) and " ".join(a.casefold().split()) == " ".join(b.casefold().split())


def meetings(db: StatsDB, opponent: str, before: str | None = None, leave_out: str | None = None) -> list[dict]:
    """Your matches against `opponent`, newest first: only those before `before` (a played_at), and never the match
    `leave_out` (the one on screen). Every view of a head-to-head (Match day, the rail, the Dashboard, the dock)
    reads them from here, so they always agree."""
    me = db.me()
    if not me or not opponent.strip():
        return []
    rows = db.query(
        f"""SELECT m.match_id, m.played_at, m.map, m.score0, m.score1, t.team, t.won, {OPPONENT_SQL} AS name
            FROM match_players t JOIN matches m ON m.match_id = t.match_id
            WHERE t.player_key = ? AND {OPPONENT_SQL} IS NOT NULL AND m.match_id IS NOT ?
              AND (? IS NULL OR m.played_at < ?)
            ORDER BY m.played_at DESC, m.match_id DESC""", [me.casefold(), leave_out, before, before])
    return [r for r in rows if same_team(r["name"], opponent)]


def _veto(pool: list[dict[str, Any]], maps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each map of your pool, the best share of rounds won first: your record and rounds won on it, on each side,
    and your record against this opponent there."""
    against = {m["Map"]: m for m in maps}
    whole = lambda value: None if value is None else round(value)  # noqa: E731
    return [{"Map": p["map"], "Maps": p["maps"], "W–L": f"{p['maps_won']}–{p['maps_lost']}",
             "Rounds won %": whole(p["round_win"]), "Attack %": whole(p["attack_win"]),
             "Defense %": whole(p["defense_win"]),
             "Vs them": f"{m['Won']}–{m['Lost']}" if (m := against.get(p["map"])) else "—"}
            for p in sorted(pool, key=lambda p: (p["round_win"] is None, -(p["round_win"] or 0), -p["maps"], p["map"]))
            if p["map"] != UNKNOWN_MAP]


def opponent_choices(db: StatsDB, upcoming: list[dict[str, Any]]) -> list[str]:
    """The teams to scout: the upcoming fixtures' opponents first (spelled as the replays spell them, so a fixture's
    "metro tech" is Metro Tech), then every other team you've played."""
    met = opponent_names(db, db.me())
    spelled = {" ".join(n.casefold().split()): n for n in met}
    ahead = [spelled.get(" ".join(f["opponent"].casefold().split()), f["opponent"].strip()) for f in upcoming]
    return list(dict.fromkeys(name for name in ahead + met if name))


def scout(db: StatsDB, opponent: str, before: str | None = None, leave_out: str | None = None,
          team: list[str] | None = None) -> Scout:
    """The scouting report on `opponent` (any spelling), from the matches you played against them (see meetings);
    with `team` (its players, or just you), the map veto plan from its map pool as well."""
    report = Scout(opponent.strip())
    games = meetings(db, opponent, before, leave_out)
    me = (db.me() or "").casefold()
    if games:
        report.opponent = games[0]["name"]  # as the replays spell it
    for g in games:
        own, other = (g["score1"], g["score0"]) if g["team"] == 1 else (g["score0"], g["score1"])
        report.meetings.append({"When": nice_day(g["played_at"]), "Map": g["map"] or "—",
                                "Result": {1: "Won", 0: "Lost"}.get(g["won"], "Drew"), "Score": f"{own}–{other}"})
    report.record = (sum(g["won"] == 1 for g in games), sum(g["won"] == 0 for g in games),
                     sum(g["won"] is None for g in games))
    by_map: dict[str, list[int | None]] = {}
    for g in games:
        by_map.setdefault(g["map"] or "—", []).append(g["won"])
    report.maps = [{"Map": m, "Matches": len(r), "Won": sum(x == 1 for x in r), "Lost": sum(x == 0 for x in r),
                    "Win %": round(rate(sum(x == 1 for x in r), sum(x in (0, 1) for x in r)) or 0)}
                   for m, r in sorted(by_map.items(), key=lambda kv: (-len(kv[1]), kv[0]))]
    ids = [g["match_id"] for g in games]
    report.ours = _players(db, ids, me, same_side=True)
    report.theirs = _players(db, ids, me, same_side=False)
    if team:
        pool = map_pool(db, team, min(3, len(team)))  # 3 of a roster on one side make it the team's match (as Team board)
        report.veto, report.pick_ban = _veto(pool, report.maps), veto_hint(pool)
    return report
