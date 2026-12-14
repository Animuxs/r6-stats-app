"""
player_profile.py
=================
What the Players tab shows, worked out from the stats database: one player's profile (their
numbers over every match, recent form, best maps, operators, attack and defense), and two players
side by side (who's ahead on each stat, and their record playing together and against each other).
Each of them can be over only some matches (match_ids: the game days, the playoffs...); None is every one.

Every number comes from the same SQL as Ask (ask_engine.METRICS), so a stat here always matches
the answer to the same question on Ask.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from collections.abc import Callable

from ask_engine import DIMS, METRICS, fmt, named_team, rate, table_value
from confidence import MIN_MATCHES, compare
from stats_db import StatsDB, nice_day

# the profile's headline numbers, in the order they're shown
HEADLINE = ["eps", "kd", "kpr", "hs", "kost", "survival", "entry", "win_rate"]
# compared side by side: the headline, then the counts that tell how a player plays
COMPARE = HEADLINE + ["dpr", "clutches", "multikills", "trade_kills", "objectives", "matches", "rounds"]
FORM_MATCHES = 10   # recent form: this many of the newest matches
MIN_MAP_MATCHES = 2  # a map counts as a "best map" with at least this many matches on it
MIN_OP_ROUNDS = 5    # an operator counts in "best operators" with at least this many rounds on it
TREND = {"up": "📈 Trending up: a better K/D in the last few matches than the ones before, by more than chance.",
         "down": "📉 Trending down: a lower K/D in the last few matches than the ones before, by more than chance.",
         "steady": "➡️ Steady: K/D in the last few matches is within chance of the ones before."}  # form_trend's


@dataclass
class Profile:
    """One player's numbers over every match they're in."""

    key: str
    name: str
    stats: dict[str, Any]                       # metric key -> value (None when there's nothing to go on)
    form: list[dict[str, Any]] = field(default_factory=list)       # newest first
    maps: list[dict[str, Any]] = field(default_factory=list)       # best first
    operators: list[dict[str, Any]] = field(default_factory=list)  # most played first
    sides: dict[str, dict[str, Any]] = field(default_factory=dict)  # "attack"/"defense" -> numbers
    bests: list[dict[str, Any]] = field(default_factory=list)      # personal bests, see bests()
    opponents: list[dict[str, Any]] = field(default_factory=list)  # their record against each team, most played first
    streak: Streaks | None = None
    match_ids: list[str] | None = None  # the matches it's over: None for every one they're in
    other_names: list[str] = field(default_factory=list)  # the other names they played under, the last played first

    @property
    def matches(self) -> int:
        return self.stats.get("matches") or 0

    def show(self, key: str) -> str:
        """A stat as the app shows it ("1.24", "61%", "+3", "—")."""
        return fmt(self.stats.get(key), METRICS[key].kind)


def only_matches(alias: str, match_ids: list[str] | None) -> tuple[str, list[str]]:
    """What keeps a query to match_ids: the " AND ... IN (...)" for its WHERE, on the table called `alias`, and its
    parameters. Nothing for None (every match), and no match at all for none."""
    if match_ids is None:
        return "", []
    return f" AND {alias}.match_id IN ({', '.join('?' * len(match_ids)) or 'NULL'})", list(match_ids)


def _match_stats(db: StatsDB, where: str, params: list[Any], keys: list[str]) -> dict[str, Any]:
    select = ", ".join(f"{METRICS[k].match_sql} AS {k}" for k in keys)
    rows = db.query(f"SELECT {select} FROM match_players t JOIN matches m ON m.match_id = t.match_id WHERE {where}",
                    params)
    return dict(rows[0]) if rows else {k: None for k in keys}


def stats_for(db: StatsDB, key: str, match_ids: list[str] | None = None) -> dict[str, Any]:
    """A player's numbers over every match they're in (or only `match_ids`)."""
    only, ids = only_matches("t", match_ids)
    return _match_stats(db, "t.player_key = ?" + only, [key, *ids], COMPARE)


def form(db: StatsDB, key: str, count: int = FORM_MATCHES, match_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """The player's newest matches, newest first: when, the map, the result and their numbers."""
    only, ids = only_matches("t", match_ids)
    rows = db.query(
        f"""SELECT m.match_id, m.played_at, m.map, m.score0, m.score1, t.team, t.won, t.kills, t.deaths,
                   t.assists, t.rounds, t.rating
            FROM match_players t JOIN matches m ON m.match_id = t.match_id
            WHERE t.player_key = ?{only} ORDER BY m.played_at DESC, m.match_id DESC LIMIT ?""", [key, *ids, count])
    out = []
    for r in rows:
        mine, theirs = (r["score0"], r["score1"]) if r["team"] == 0 else (r["score1"], r["score0"])
        result = {1: "Won", 0: "Lost"}.get(r["won"], "Draw")
        out.append({"Played": nice_day(r["played_at"]), "Map": r["map"] or "—",
                    "Result": f"{result} {mine}-{theirs}" if mine is not None and theirs is not None else result,
                    "K-D-A": f"{r['kills']}-{r['deaths']}-{r['assists']}",
                    "K/D": round(r["kills"] / r["deaths"], 2) if r["deaths"] else float(r["kills"]),
                    "EPS": round(100 * r["rating"]), "match_id": r["match_id"]})
    return out


def form_trend(rows: list[dict[str, Any]]) -> str | None:
    """Whether recent form (rows newest first) is up or down: the newer half's K/D against the older half's, each
    match counting once, and only when the gap is unlikely to be chance (confidence.compare, as on Coach), else
    "steady". None with too few matches to say."""
    if len(rows) < 2 * MIN_MATCHES:
        return None
    half = len(rows) // 2
    diff = compare([(r["K/D"], 1, 0, 0) for r in rows[:half]] + [(0, 0, r["K/D"], 1) for r in rows[-half:]],
                   share=False)
    if not diff.confidence:
        return "steady"
    return "up" if diff.gap > 0 else "down"


def maps(db: StatsDB, key: str, min_matches: int = MIN_MAP_MATCHES,
         match_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Each map the player has played at least min_matches times, best win rate first (then K/D)."""
    only, ids = only_matches("t", match_ids)
    rows = db.query(
        f"""SELECT m.map AS map, {METRICS['matches'].match_sql} AS matches, {METRICS['win_rate'].match_sql} AS win_rate,
                   {METRICS['kd'].match_sql} AS kd, {METRICS['eps'].match_sql} AS eps
            FROM match_players t JOIN matches m ON m.match_id = t.match_id
            WHERE t.player_key = ?{only} AND m.map IS NOT NULL GROUP BY m.map HAVING COUNT(*) >= ?""",
        [key, *ids, min_matches])
    rows.sort(key=lambda r: (-(r["win_rate"] or 0), -(r["kd"] or 0), r["map"]))
    return [{"Map": r["map"], "Matches": r["matches"], "Win %": _round(r["win_rate"], 0), "K/D": _round(r["kd"], 2),
             "EPS": _round(r["eps"], 0)} for r in rows]


def operators(db: StatsDB, key: str, limit: int = 5, match_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """The operators the player picks most, with how they do on each."""
    only, ids = only_matches("t", match_ids)
    rows = db.query(
        f"""SELECT t.operator AS operator, t.side AS side, COUNT(*) AS rounds,
                   {METRICS['win_rate'].round_sql} AS win_rate, {METRICS['kd'].round_sql} AS kd
            FROM round_players t WHERE t.player_key = ?{only} AND t.operator IS NOT NULL
            GROUP BY t.operator ORDER BY rounds DESC, t.operator LIMIT ?""", [key, *ids, limit])
    return [{"Operator": r["operator"], "Side": {"attack": "⚔ Attack", "defense": "♜ Defense"}.get(r["side"], ""),
             "Rounds": r["rounds"], "Round win %": _round(r["win_rate"], 0), "K/D": _round(r["kd"], 2)} for r in rows]


def sides(db: StatsDB, key: str, match_ids: list[str] | None = None) -> dict[str, dict[str, Any]]:
    """The player's attack and defense: rounds, round win %, K/D and KOST on each."""
    only, ids = only_matches("t", match_ids)
    rows = db.query(
        f"""SELECT t.side AS side, COUNT(*) AS rounds, {METRICS['win_rate'].round_sql} AS win_rate,
                   {METRICS['kd'].round_sql} AS kd, {METRICS['kost'].round_sql} AS kost
            FROM round_players t WHERE t.player_key = ?{only} AND t.side IN ('attack', 'defense') GROUP BY t.side""",
        [key, *ids])
    return {r["side"]: {"rounds": r["rounds"], "win_rate": r["win_rate"], "kd": r["kd"], "kost": r["kost"]}
            for r in rows}


@dataclass
class Streaks:
    """Win and loss streaks over a run of results, newest first (1 won, 0 lost, None a draw)."""

    current: int        # the newest result's run: matches in a row with the same result
    current_won: int | None  # what that run is: 1 wins, 0 losses, None a draw
    best_win: int
    best_loss: int
    matches: int


def streaks(results: list[int | None]) -> Streaks:
    """The streaks in `results`, newest first. A draw ends any streak."""
    current = 0
    for r in results:
        if r != results[0] or r is None:
            break
        current += 1
    best_w = best_l = run = 0
    last = None
    for r in reversed(results):
        run = run + 1 if r == last and r is not None else (1 if r is not None else 0)
        last = r
        if r == 1:
            best_w = max(best_w, run)
        elif r == 0:
            best_l = max(best_l, run)
    return Streaks(current, results[0] if results else None, best_w, best_l, len(results))


# each personal best: its label, the SQL that ranks matches (best first), and how it's shown
_BESTS = [
    ("Most kills", "t.kills", lambda r: _count(r["kills"], "kill")),
    ("Best EPS", "t.rating", lambda r: f"{round(100 * r['rating'])} EPS"),
    ("Best K/D", "CASE WHEN t.deaths = 0 THEN t.kills ELSE t.kills * 1.0 / t.deaths END",
     lambda r: f"{r['best']:.2f} ({r['kills']}–{r['deaths']})"),  # "2.67 (16–6)"
    ("Most entry kills", "t.entry_kills", lambda r: _count(r["entry_kills"], "entry kill")),
    ("Most multikill rounds", "t.multikills", lambda r: _count(r["multikills"], "multikill round")),
]
MIN_BEST_ROUNDS = 5  # a match counts for a best with at least this many rounds played (not one quit early)


def _count(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def bests(db: StatsDB, key: str, match_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """The player's best single matches (most kills, best EPS, ...), and their career totals of
    the rare things (aces, clutches): [{"label", "value", "match_id", "when", "map"}]. A best of
    nothing (no entry kills in any match) isn't one, so it's left out."""
    only, ids = only_matches("t", match_ids)
    out = []
    for label, order, shown in _BESTS:
        rows = db.query(
            f"""SELECT t.match_id, t.kills, t.deaths, t.entry_kills, t.multikills, t.rating, m.played_at, m.map,
                       {order} AS best
                FROM match_players t JOIN matches m ON m.match_id = t.match_id
                WHERE t.player_key = ?{only} AND t.rounds >= ? ORDER BY best DESC, m.played_at DESC LIMIT 1""",
            [key, *ids, MIN_BEST_ROUNDS])
        if rows and rows[0]["best"]:
            r = rows[0]
            out.append({"label": label, "value": shown(r), "match_id": r["match_id"], "when": nice_day(r["played_at"]),
                        "map": r["map"] or ""})
    # the best single round: most kills, the newest if it's happened more than once
    rounds = db.query("SELECT t.round, t.kills, t.operator, m.played_at, m.map FROM round_players t "
                      f"JOIN matches m ON m.match_id = t.match_id WHERE t.player_key = ?{only} AND t.kills >= 2 "
                      "ORDER BY t.kills DESC, m.played_at DESC LIMIT 1", [key, *ids])
    if rounds:
        r = rounds[0]
        as_op = f" as {r['operator']}" if r["operator"] else ""
        out.append({"label": "Most kills in a round", "value": f"{_count(r['kills'], 'kill')}{as_op}",
                    "match_id": None, "when": f"{nice_day(r['played_at'])}, round {r['round']}", "map": r["map"] or ""})
    # the clutches played, won or lost, are known for the matches added since they were counted (data version 6)
    totals = db.query("SELECT SUM(kills >= 5) AS aces, SUM(clutch IS NOT NULL) AS clutches, MAX(clutch) AS biggest, "
                      "SUM(clutch_attempt > 0) AS played, COUNT(*) - COUNT(clutch_attempt) AS uncounted "
                      f"FROM round_players t WHERE t.player_key = ?{only}", [key, *ids])[0]
    if totals["aces"]:
        out.append({"label": "Aces", "value": _count(totals["aces"], "ace"),
                    "match_id": None, "when": "", "map": ""})
    if totals["clutches"]:
        played = "" if totals["uncounted"] else f" of {totals['played']}"  # "3 of 7": out of every one played
        out.append({"label": "Clutches won", "value": f"{totals['clutches']}{played} (biggest 1v{totals['biggest']})",
                    "match_id": None, "when": "", "map": ""})
    return out


def against(db: StatsDB, key: str, match_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """The player's record and K/D against each team they've played, by name (not "Team A" or "Blue"),
    most played first."""
    only, ids = only_matches("t", match_ids)
    rows = db.query(
        f"""SELECT {DIMS['opponent'].sql} AS opponent, {METRICS['matches'].match_sql} AS matches,
                   {METRICS['wins'].match_sql} AS wins, {METRICS['losses'].match_sql} AS losses,
                   {METRICS['kd'].match_sql} AS kd, {METRICS['eps'].match_sql} AS eps
            FROM match_players t JOIN matches m ON m.match_id = t.match_id
            WHERE t.player_key = ?{only} GROUP BY 1 ORDER BY matches DESC, opponent""", [key, *ids])
    return [{"Opponent": r["opponent"], "Matches": r["matches"], "Record": f"{r['wins']}–{r['losses']}",
             "Win %": _round(rate(r["wins"], r["wins"] + r["losses"]), 0), "K/D": _round(r["kd"], 2),
             "EPS": _round(r["eps"], 0)}
            for r in rows if named_team(r["opponent"])]


# the stats a goal can be set on: the headline ones and the counts that tell how a player plays
# career totals worth counting toward, and the steps to the next one
MILESTONES = {"matches": "matches played", "wins": "matches won", "rounds": "rounds played", "kills": "kills",
              "headshots": "headshot kills", "entry_kills": "opening kills", "clutches": "clutches won",
              "multikills": "multi-kill rounds", "plants": "plants"}
STEPS = (10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 25000, 50000, 100000)
SHOWN_MILESTONES = 4


@dataclass(frozen=True)
class Milestone:
    """A career total's next round number, and how far off it is at the player's pace."""

    key: str
    label: str     # "kills"
    total: int
    target: int
    per_match: float  # their pace: the total over their matches

    @property
    def to_go(self) -> int:
        return self.target - self.total

    @property
    def matches_away(self) -> int | None:
        """About how many matches it takes at their pace (None if they've never added to it)."""
        return math.ceil(self.to_go / self.per_match) if self.per_match > 0 else None

    @property
    def progress(self) -> float:
        """How far from the step before to this one (0 to 1)."""
        before = max((s for s in STEPS if s < self.target), default=0)
        return (self.total - before) / (self.target - before)

    @property
    def text(self) -> str:
        """"1,000 kills: 913, 87 to go (about 9 matches at this pace)"."""
        away = self.matches_away
        pace = f" (about {away} match{'es' if away != 1 else ''} at this pace)" if away else ""
        return f"{self.target:,} {self.label}: {self.total:,}, {self.to_go:,} to go{pace}"


def milestones(db: StatsDB, key: str, count: int = SHOWN_MILESTONES) -> list[Milestone]:
    """A player's next career milestones, over every match they're in: the `count` fewest matches away first."""
    sums = ", ".join(f"COALESCE(SUM({k}), 0) AS {k}" for k in MILESTONES if k not in ("matches", "wins"))
    row = db.query(f"""SELECT COUNT(*) AS matches, COALESCE(SUM(won = 1), 0) AS wins, {sums}
                       FROM match_players WHERE player_key = ?""", [db.key_of(key)])[0]
    if not row["matches"]:
        return []
    found = [Milestone(k, label, row[k], next(s for s in STEPS if s > row[k]), row[k] / row["matches"])
             for k, label in MILESTONES.items() if row[k] < STEPS[-1]]
    found.sort(key=lambda m: (m.matches_away is None, m.matches_away or 0, -m.progress))
    return found[:count]


GOAL_STATS = ["kd", "eps", "kpr", "hs", "kost", "survival", "entry", "win_rate", "dpr", "clutches", "trade_kills"]
GOAL_MATCHES = 10  # a goal is measured over the newest this many matches


def goal_progress(db: StatsDB, key: str, match_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """A player's goals, each with their number over the newest GOAL_MATCHES matches (of match_ids, if given) and
    whether it's met: [{"key", "label", "target", "value", "shown", "target_shown", "met", "progress" (0-1)}]."""
    key = db.key_of(key)
    goals = db.goals(key)
    if not goals:
        return []
    recent = [r["match_id"] for r in form(db, key, GOAL_MATCHES, match_ids)]
    numbers = stats_for(db, key, recent) if recent else {}
    out = []
    for stat, target in goals.items():
        if stat not in METRICS:
            continue
        metric, value = METRICS[stat], numbers.get(stat)
        if value is None:
            met, progress = False, 0.0
        elif metric.higher_is_better:
            met, progress = value >= target, (min(1.0, value / target) if target > 0 else float(value >= target))
        else:
            met, progress = value <= target, (min(1.0, target / value) if value > 0 else 1.0)
        out.append({"key": stat, "label": metric.label, "target": target, "value": value,
                    "shown": fmt(value, metric.kind), "target_shown": fmt(target, metric.kind), "met": met,
                    "progress": progress})
    return out


def results(db: StatsDB, key: str, match_ids: list[str] | None = None) -> list[int | None]:
    """The player's results, newest first: 1 won, 0 lost, None a draw (what streaks() reads)."""
    only, ids = only_matches("t", match_ids)
    return [r["won"] for r in db.query(f"SELECT t.won FROM match_players t JOIN matches m ON m.match_id = t.match_id "
                                       f"WHERE t.player_key = ?{only} ORDER BY m.played_at DESC, m.match_id",
                                       [key, *ids])]


def profile(db: StatsDB, key: str, match_ids: list[str] | None = None) -> Profile:
    """Everything the Players tab shows about one player, over every match they're in (or only `match_ids`)."""
    key = db.key_of(key)
    name = db.players().get(key, key)
    won = results(db, key, match_ids)
    return Profile(key, name, stats_for(db, key, match_ids), form=form(db, key, match_ids=match_ids),
                   maps=maps(db, key, match_ids=match_ids), operators=operators(db, key, match_ids=match_ids),
                   sides=sides(db, key, match_ids), bests=bests(db, key, match_ids),
                   streak=streaks(won) if won else None, opponents=against(db, key, match_ids), match_ids=match_ids,
                   other_names=db.names_of(key)[1:])


def player_choices(db: StatsDB) -> list[tuple[str, str]]:
    """The Players picker: (key, label) for you, then the teammates you've played with most, then everyone else (the
    teams you've played), labelled "Ana (you)" and "Bo (opponent)"."""
    names = db.players()
    me = db.me()
    mine = db.key_of(me) if me else None
    mates = {db.key_of(name): i for i, (name, _) in enumerate(db.teammates(me, limit=len(names)))} if me else {}
    keys = sorted(names, key=lambda k: (k != mine, k not in mates, mates.get(k, 0), names[k].casefold()))
    opponent = set(names) - set(mates) - {mine} if me else set()
    return [(k, names[k] + (" (you)" if names[k] == me else " (opponent)" if k in opponent else "")) for k in keys]


def side_line(numbers: dict[str, Any]) -> str:
    """One side of a profile (sides()) in a line: "48 rounds · round win 54% · K/D 1.12 · KOST 71%"."""
    return (f"{numbers['rounds']} rounds · round win {fmt(numbers['win_rate'], 'pct')} · "
            f"K/D {fmt(numbers['kd'], 'ratio')} · KOST {fmt(numbers['kost'], 'pct')}")


def in_words(names: list[str]) -> str:
    """Names in a sentence: "Ana", "Ana and Bo", "Ana, Bo and Cy"."""
    return ", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else "".join(names)


def also_played(p: Profile, bold: Callable[[str], str] = str) -> str:
    """The other names a player played under, in words ("Also played as Ana.Old and Ana2."); "" for none."""
    return f"Also played as {in_words([bold(n) for n in p.other_names])}." if p.other_names else ""


def streak_line(name: str, run: Streaks, bold: Callable[[str], str] = str) -> str:
    """Where a player's streaks stand, in a sentence; `bold` marks the current streak (as markdown, say)."""
    now = {1: f"on a {bold(f'{run.current}-match win streak')}",
           0: f"on a {bold(f'{run.current}-match losing streak')}"}.get(run.current_won, "coming off a draw")
    return f"{name} is {now}. Longest win streak: {run.best_win} · longest losing streak: {run.best_loss}."


def profile_sheets(p: Profile) -> dict[str, list[dict[str, Any]]]:
    """The profile as tables, to keep or send: its numbers ("Profile"), then form, maps, operators and opponents,
    each only when it has rows."""
    numbers = [{"Stat": METRICS[k].label, "Value": table_value(p.stats.get(k), METRICS[k].kind)} for k in HEADLINE]
    more = {"Recent form": [{k: v for k, v in r.items() if k != "match_id"} for r in p.form],
            "Maps": p.maps, "Operators": p.operators, "Opponents": p.opponents}
    return {"Profile": numbers, **{name: rows for name, rows in more.items() if rows}}


def _round(value: float | None, digits: int) -> float | int | None:
    if value is None:
        return None
    return round(value) if digits == 0 else round(value, digits)


# ------------------------------------------------------------- two players --
def leader(key: str, a: Any, b: Any) -> int | None:
    """Which of two values is better for this stat: 0, 1, or None for a tie (or nothing to compare). Values that
    look the same ("61%" and "61%", like Ask's "level") are a tie."""
    if a is None or b is None or fmt(a, METRICS[key].kind) == fmt(b, METRICS[key].kind):
        return None
    better_a = a > b if METRICS[key].higher_is_better else a < b
    return 0 if better_a else 1


def comparison(a: Profile, b: Profile, keys: list[str] = COMPARE) -> list[dict[str, Any]]:
    """A row per stat: the label, each player's value as shown, and who's ahead (0, 1 or None)."""
    return [{"key": k, "label": METRICS[k].label, "a": a.show(k), "b": b.show(k),
             "leader": None if k in ("matches", "rounds") else leader(k, a.stats.get(k), b.stats.get(k))}
            for k in keys]


def comparison_table(a: Profile, b: Profile, rows: list[dict[str, Any]]) -> list[dict[str, str]]:
    """comparison()'s rows as a table: the stat, then a column named after each player, ✅ on whoever's ahead. A
    player named "Stat" doesn't take the first column's place."""
    first, second = (a.name, b.name) if "Stat" not in (a.name, b.name) else (f"{a.name} (1)", f"{b.name} (2)")
    mark = lambda r, i: "✅ " if r["leader"] == i else ""  # noqa: E731
    return [{"Stat": r["label"], first: mark(r, 0) + r["a"], second: mark(r, 1) + r["b"]} for r in rows]


def score(rows: list[dict[str, Any]]) -> tuple[int, int]:
    """How many of the compared stats each player leads."""
    return sum(r["leader"] == 0 for r in rows), sum(r["leader"] == 1 for r in rows)


@dataclass
class Shared:
    """Two players' matches together (same team) and against each other (opposite teams)."""

    together: list[str]            # match ids, newest first
    against: list[str]
    together_record: tuple[int, int]  # wins, losses
    against_record: tuple[int, int]   # a's wins, b's wins

    @property
    def together_win_rate(self) -> float | None:
        return rate(self.together_record[0], sum(self.together_record))


def shared(db: StatsDB, a: str, b: str, match_ids: list[str] | None = None) -> Shared:
    """The matches two players were both in (of match_ids, if given), split into teammates and opponents."""
    only, ids = only_matches("x", match_ids)
    rows = db.query(
        f"""SELECT x.match_id, x.team = y.team AS same, x.won AS won
            FROM match_players x JOIN match_players y ON y.match_id = x.match_id AND y.player_key = ?
            JOIN matches m ON m.match_id = x.match_id
            WHERE x.player_key = ?{only} ORDER BY m.played_at DESC, m.match_id DESC""",
        [db.key_of(b), db.key_of(a), *ids])
    together = [r["match_id"] for r in rows if r["same"]]
    against = [r["match_id"] for r in rows if not r["same"]]
    t_won = sum(1 for r in rows if r["same"] and r["won"] == 1)
    t_lost = sum(1 for r in rows if r["same"] and r["won"] == 0)
    a_won = sum(1 for r in rows if not r["same"] and r["won"] == 1)
    b_won = sum(1 for r in rows if not r["same"] and r["won"] == 0)
    return Shared(together, against, (t_won, t_lost), (a_won, b_won))


def verdict(a: Profile, b: Profile, rows: list[dict[str, Any]]) -> str:
    """One line on who comes out ahead, in plain words."""
    lead_a, lead_b = score(rows)
    if not a.matches or not b.matches:
        return "One of them has no matches among these, so there's nothing to compare."
    if lead_a == lead_b:
        return f"Dead even: {a.name} and {b.name} each lead {lead_a} of the stats."
    first, second, lead, trail = (a, b, lead_a, lead_b) if lead_a > lead_b else (b, a, lead_b, lead_a)
    small = min(a.matches, b.matches) < 3
    note = " (few matches so far, so this can change quickly)" if small else ""
    return f"{first.name} leads {lead} of the stats to {second.name}'s {trail}{note}."
