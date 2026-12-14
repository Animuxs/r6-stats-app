"""
coaching.py
===========
What the Coach page tells a player, worked out from their rounds: what's getting better and worse
lately, what they do better and worse than their teammates in the same rounds, and where (attack or
defense, a map, an operator) they do best and worst. A finding is only made when the difference is
unlikely to be chance (confidence.compare: "clear" or "likely"), says how many rounds, duels or
clutches each side is over, and carries its evidence: the matches, and the rounds in them, that show
it, to open on the Dashboard. A weakness comes with something to practice.

Each rate counts the rounds the way Ask does (ask_engine.METRICS' round_sql), so a number here matches
the answer to the same question on Ask.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from ask_engine import OPPONENT_SQL, fmt
from confidence import Difference, compare
from player_profile import only_matches
from stats_db import StatsDB, nice_day

RECENT_MATCHES = 10     # "lately": at most this many of the newest matches...
MIN_TREND_MATCHES = 6   # ...and no more than half of them, so there's as much to compare against
EVIDENCE_MATCHES = 3    # a finding shows this many matches...
EVIDENCE_ROUNDS = 8     # ...and up to this many rounds of each
WHERE_FINDINGS = 3      # the most findings of one kind about maps (or operators) on the page
FOCUS = 3               # "what to work on": at most this many things


@dataclass(frozen=True, slots=True)
class Round:
    """One of a player's rounds (a row of round_players)."""

    match_id: str
    round: int
    side: str | None
    operator: str | None
    won: int | None
    kills: int
    died: int
    headshots: int
    entry_kill: int
    entry_death: int
    traded: int
    kost: int
    clutch: int | None
    clutch_attempt: int | None


ROUND_COLUMNS = ", ".join(f"t.{name}" for name in Round.__slots__)


@dataclass(frozen=True)
class Stat:
    """A rate the Coach looks at: the hits over the tries, counted round by round."""

    key: str                         # ask_engine.METRICS' key, where it has one
    label: str
    a_try: str                       # what one try is: "round", "opening duel"...
    hits: Callable[[Round], int]
    tries: Callable[[Round], int]
    practice: str                    # what to work on when it's a weakness
    share: bool = True               # a share of the tries (a %), else a count per try (kills per round)
    min_tries: int = 20              # each side of a comparison has at least this many tries
    vs_team: bool = True             # compared with teammates (not the team's round wins: they share those)

    def show(self, rate: float | None) -> str:
        return fmt(None if rate is None else rate * 100, "pct") if self.share else fmt(rate, "ratio")

    def count(self, hits: float, tries: float) -> str:
        """The numbers behind a rate: "5 of 12 opening duels", "9 kills in 12 rounds"."""
        if self.share:
            return f"{hits:.0f} of {_count(tries, self.a_try)}"
        return f"{_count(hits, 'kill')} in {_count(tries, self.a_try)}"


def _count(n: float, thing: str) -> str:
    """"1 round", "3 clutches"."""
    return f"{n:.0f} {thing}" if n == 1 else f"{n:.0f} {thing}{'es' if thing.endswith('ch') else 's'}"


STATS = (
    Stat("win_rate", "Round win %", "round", lambda r: r.won == 1, lambda r: r.won is not None,
         "With your team, go over the rounds you lost: what the plan was and where it broke.", vs_team=False),
    Stat("kost", "KOST", "round", lambda r: r.kost, lambda r: 1,
         "Make every round count for something: a kill, an assist, the plant or disable, staying alive or being "
         "traded. In the rounds that didn't count, look for the moment you could have done one of those."),
    Stat("survival", "Survival %", "round", lambda r: 1 - r.died, lambda r: 1,
         "Stay alive longer: take the first fight from a spot you can fall back from, and don't re-peek an angle "
         "you've just lost."),
    Stat("entry_rate", "Opening duel %", "opening duel", lambda r: r.entry_kill, lambda r: r.entry_kill + r.entry_death,
         "Take fewer dry opening duels: peek with utility or with a teammate ready to trade, and play off the "
         "first contact instead of forcing it.", min_tries=8),
    Stat("kpr", "Kills per round", "round", lambda r: r.kills, lambda r: 1,
         "Look for more fights you can win: pre-aim the common angles and swing together with a teammate.",
         share=False),
    Stat("hs", "Headshot %", "kill", lambda r: r.headshots, lambda r: r.kills,
         "Warm up crosshair placement at head height before you play: five to ten minutes in the shooting range.",
         min_tries=15),
    Stat("traded_rate", "Deaths traded %", "death", lambda r: r.traded, lambda r: r.died,
         "Play close enough to a teammate for your death to be traded, and call where you are before you take "
         "a fight.", min_tries=12),
    Stat("clutch_rate", "Clutch win %", "clutch", lambda r: r.clutch is not None and (r.clutch_attempt or 0) > 0,
         lambda r: (r.clutch_attempt or 0) > 0,
         "Practice being the last one alive: play for time and the objective, and take one fight at a time.",
         min_tries=5),
)
STAT = {s.key: s for s in STATS}
WHERE_STATS = ("kost", "win_rate", "entry_rate")  # by side, map and operator
# a place's weakness: what to work on
WHERE_PRACTICE = {"side": "Watch your {value} rounds for where they went wrong, and go over your {value} "
                          "setups with the team.",
                  "map": "Go over {value} with your team: your spots and setups there, and the rounds it went wrong.",
                  "operator": "Practice {value} in a custom game, or pick someone else until it comes together."}


@dataclass(frozen=True)
class Match:
    """A match of the player's, as a finding's evidence names it."""

    match_id: str
    source: str | None
    played_at: str | None
    map: str | None
    opponent: str | None
    result: str
    eps: float      # 100 x their rating, the scoreboard's EPS
    rounds: int

    @classmethod
    def of(cls, row: dict) -> Match:
        mine, theirs = (row["score0"], row["score1"]) if row["team"] == 0 else (row["score1"], row["score0"])
        result = "Draw" if mine == theirs else "Won" if (mine or 0) > (theirs or 0) else "Lost"
        if mine is not None and theirs is not None:
            result += f" {mine}-{theirs}"
        return cls(row["match_id"], row["source"], row["played_at"], row["map"], row["opponent"], result,
                   100 * (row["rating"] or 0), row["rounds"] or 0)

    @property
    def title(self) -> str:
        """"Sep 25 · Oregon · vs Ridgeview · Won 7-5"."""
        return " · ".join(p for p in (nice_day(self.played_at), self.map,
                                      f"vs {self.opponent}" if self.opponent else None, self.result) if p)


@dataclass(frozen=True)
class Evidence:
    """A match that shows a finding: its numbers, and the rounds in it that show it."""

    match: Match
    numbers: str              # "1 of 4 opening duels"
    rounds: tuple[int, ...]   # the rounds that show it, in play order


@dataclass(frozen=True)
class Finding:
    """Something the Coach noticed: "improving", "declining", "strength" or "weakness"."""

    kind: str
    stat: Stat
    title: str
    detail: str
    difference: Difference
    evidence: tuple[Evidence, ...]
    practice: str = ""

    @property
    def confidence(self) -> str:
        return self.difference.confidence or ""

    @property
    def weight(self) -> float:
        return abs(self.difference.z or 0.0)


@dataclass(frozen=True)
class Report:
    """Everything the Coach says about one player."""

    key: str
    name: str
    matches: int
    rounds: int
    recent: int                  # the matches "lately" is over (0: too few matches to tell a trend)
    form: Difference | None      # their EPS lately against before
    findings: tuple[Finding, ...]

    def of(self, kind: str) -> list[Finding]:
        return [f for f in self.findings if f.kind == kind]

    @property
    def focus(self) -> list[Finding]:
        """What to work on first: the surest weaknesses and slips, one per stat."""
        picked: dict[str, Finding] = {}
        for f in sorted((f for f in self.findings if f.kind in ("weakness", "declining")),
                        key=lambda f: (f.confidence != "clear", -f.weight)):
            picked.setdefault(f.stat.key, f)
        return list(picked.values())[:FOCUS]


def _per_match(stat: Stat, a: Iterable[Round], b: Iterable[Round]) -> list[tuple[int, int, int, int]]:
    """Each match's (a's hits, a's tries, b's hits, b's tries) for confidence.compare."""
    per: dict[str, list[int]] = {}
    for side, rounds in ((0, a), (2, b)):
        for r in rounds:
            row = per.setdefault(r.match_id, [0, 0, 0, 0])
            row[side] += stat.hits(r)
            row[side + 1] += stat.tries(r)
    return [(h1, t1, h2, t2) for h1, t1, h2, t2 in per.values()]


class Coach:
    """A player's rounds (and their teammates' in the same rounds), and the findings they make."""

    def __init__(self, key: str, name: str, matches: dict[str, Match], rounds: list[Round], teammates: list[Round]):
        self.key, self.name = key, name
        self.matches = matches        # match_id -> Match, oldest first
        self.rounds = rounds
        self.teammates = teammates    # the same rounds, on the same team

    @classmethod
    def load(cls, db: StatsDB, key: str, match_ids: list[str] | None = None) -> Coach:
        """A player's (any name they've had) rounds from the stats database: every match they're in, or `match_ids`."""
        key = db.key_of(key)
        only, ids = only_matches("t", match_ids)
        rows = db.query(f"""SELECT t.match_id, t.team, t.rating, t.rounds, m.source, m.played_at, m.map, m.score0,
                                   m.score1, {OPPONENT_SQL} AS opponent
                            FROM match_players t JOIN matches m ON m.match_id = t.match_id
                            WHERE t.player_key = ?{only} ORDER BY m.played_at, m.match_id""", [key, *ids])
        rounds = [Round(**r) for r in db.query(
            f"SELECT {ROUND_COLUMNS} FROM round_players t WHERE t.player_key = ?{only} ORDER BY t.match_id, t.round",
            [key, *ids])]
        mine, ids = only_matches("me", match_ids)
        teammates = [Round(**r) for r in db.query(
            f"""SELECT {ROUND_COLUMNS} FROM round_players t JOIN round_players me
                  ON me.match_id = t.match_id AND me.round = t.round AND me.team = t.team
                WHERE me.player_key = ? AND t.player_key != me.player_key{mine}""", [key, *ids])]
        return cls(key, db.players().get(key, key), {r["match_id"]: Match.of(r) for r in rows}, rounds, teammates)

    # --------------------------------------------------------------- report --
    def report(self) -> Report:
        recent, form, trend = self.trend()
        return Report(self.key, self.name, len(self.matches), len(self.rounds), recent, form,
                      tuple(trend + self.versus_teammates() + self.where()))

    def trend(self) -> tuple[int, Difference | None, list[Finding]]:
        """The newest matches (up to RECENT_MATCHES, at most half of them) against the ones before: how many, their
        EPS lately against before, and each stat that went up or down."""
        order = list(self.matches)
        count = min(RECENT_MATCHES, len(order) // 2) if len(order) >= MIN_TREND_MATCHES else 0
        if not count:
            return 0, None, []
        lately = set(order[-count:])
        form = compare(((m.eps * m.rounds, m.rounds, 0, 0) if m.match_id in lately else (0, 0, m.eps * m.rounds,
                                                                                          m.rounds)
                        for m in self.matches.values()), share=False)
        new = [r for r in self.rounds if r.match_id in lately]
        old = [r for r in self.rounds if r.match_id not in lately]
        found = []
        for stat in STATS:
            diff = compare(_per_match(stat, new, old), stat.share)
            if not self._shows(stat, diff):
                continue
            up = diff.gap > 0
            found.append(Finding(
                "improving" if up else "declining", stat, f"{stat.label} is {'up' if up else 'down'}",
                f"{stat.show(diff.a.value)} over the last {count} matches ({stat.count(diff.a.hits, diff.a.tries)}), "
                f"against {stat.show(diff.b.value)} in the {len(order) - count} before "
                f"({stat.count(diff.b.hits, diff.b.tries)}).", diff, self._evidence(stat, new, good=up),
                "" if up else stat.practice))
        return count, form, found

    def versus_teammates(self) -> list[Finding]:
        """Each stat they're clearly better or worse at than their teammates, in the same rounds."""
        found = []
        for stat in STATS:
            if not stat.vs_team:
                continue
            diff = compare(_per_match(stat, self.rounds, self.teammates), stat.share)
            if not self._shows(stat, diff):
                continue
            ahead = diff.gap > 0
            found.append(Finding(
                "strength" if ahead else "weakness", stat,
                f"{stat.label}: {'ahead of' if ahead else 'behind'} teammates",
                f"{stat.show(diff.a.value)} ({stat.count(diff.a.hits, diff.a.tries)}), against "
                f"{stat.show(diff.b.value)} for teammates in the same rounds "
                f"({stat.count(diff.b.hits, diff.b.tries)}).",
                diff, self._evidence(stat, self.rounds, good=ahead), "" if ahead else stat.practice))
        return found

    def where(self) -> list[Finding]:
        """The sides, maps and operators they do clearly better or worse on than the rest: the strongest few of each.
        With two to choose from (attack and defense), only the weaker one is said: the other is its mirror."""
        places: tuple[tuple[str, Callable[[Round], str | None], str], ...] = (
            ("side", lambda r: r.side, "on {value}"),
            ("map", lambda r: self.matches[r.match_id].map, "on {value}"),
            ("operator", lambda r: r.operator, "as {value}"))
        found = []
        for dim, value_of, phrase in places:
            groups: dict[str, list[Round]] = {}
            for r in self.rounds:
                if value := value_of(r):
                    groups.setdefault(value, []).append(r)
            if len(groups) < 2:
                continue
            mirror = len(groups) == 2
            of_dim = []
            for value, rounds in groups.items():
                rest = [r for r in self.rounds if value_of(r) != value]
                others = ("on " + next(v for v in groups if v != value)) if mirror else f"on other {dim}s"
                where = phrase.format(value=value)
                for key in WHERE_STATS:
                    stat = STAT[key]
                    diff = compare(_per_match(stat, rounds, rest), stat.share)
                    # many maps or operators each against the rest: only a clear difference isn't chance
                    if not self._shows(stat, diff, clear_only=not mirror) or (mirror and diff.gap > 0):
                        continue
                    good = diff.gap > 0
                    of_dim.append(Finding(
                        "strength" if good else "weakness", stat, f"{stat.label} {where}",
                        f"{stat.show(diff.a.value)} {where} ({stat.count(diff.a.hits, diff.a.tries)}), against "
                        f"{stat.show(diff.b.value)} {others} ({stat.count(diff.b.hits, diff.b.tries)}).",
                        diff, self._evidence(stat, rounds, good),
                        "" if good else WHERE_PRACTICE[dim].format(value=value)))
            for kind in ("strength", "weakness"):
                found += sorted((f for f in of_dim if f.kind == kind), key=lambda f: -f.weight)[:WHERE_FINDINGS]
        return found

    # -------------------------------------------------------------- helpers --
    @staticmethod
    def _shows(stat: Stat, diff: Difference, clear_only: bool = False) -> bool:
        """Whether a difference is worth a finding: enough tries on each side, and unlikely to be chance (clear,
        with `clear_only`)."""
        return (diff.confidence == "clear" if clear_only else bool(diff.confidence)) and min(
            diff.a.tries, diff.b.tries) >= stat.min_tries

    def _evidence(self, stat: Stat, rounds: Iterable[Round], good: bool) -> tuple[Evidence, ...]:
        """The matches that show it most (their best for a good finding, their worst for a bad one; on a tie, the one
        with more tries, then the newest), with the rounds in each that show it: those with a hit, or a try missed."""
        per: dict[str, list[Round]] = {}
        for r in rounds:
            if stat.tries(r):
                per.setdefault(r.match_id, []).append(r)
        order = {m: i for i, m in enumerate(self.matches)}

        def rate(rs: list[Round]) -> float:
            return sum(map(stat.hits, rs)) / sum(map(stat.tries, rs))

        picked = sorted(per.items(), key=lambda kv: ((-1 if good else 1) * rate(kv[1]),
                                                      -sum(map(stat.tries, kv[1])), -order.get(kv[0], -1)))
        out = []
        for match_id, rs in picked[:EVIDENCE_MATCHES]:
            shows = [r.round for r in rs if (stat.hits(r) if good else stat.tries(r) > stat.hits(r))]
            out.append(Evidence(self.matches[match_id], stat.count(sum(map(stat.hits, rs)), sum(map(stat.tries, rs))),
                                tuple(sorted(shows))[:EVIDENCE_ROUNDS]))
        return tuple(out)


def report(db: StatsDB, key: str, match_ids: list[str] | None = None) -> Report:
    """What the Coach says about a player (any name they've had), over every match they're in or only `match_ids`."""
    return Coach.load(db, key, match_ids).report()
