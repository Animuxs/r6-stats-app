"""
ask_engine.py
=============
Answers plain-English questions about the stats database (stats_db.py). Nobody
writes a query: the question is read into a Query -- what to measure, for whom,
grouped how, filtered how -- which becomes SQL, and the answer comes back as a
sentence, a table and, for trends, a chart. It all runs on this PC: no AI service,
nothing sent anywhere.

    answer = ask("How has my K/D changed over my last 10 matches?", db)
    answer.headline  # "Your K/D went from 0.71 to 0.92: improving."

What it understands:
    whose stats   you ("my", "I"), a player by name (or the part before the clan tag:
                  "Paltry"), a team built on the Team page, "we"/"our" (your side in
                  your matches), "teammates", "opponents", "everyone"
    what          K/D, kills, deaths, assists, KPR, headshot %, KOST, survival, entry,
                  clutches (all, or 1v1 to 1v5: won, lost, played, win rate), multikills,
                  trades, plants, defuses, EPS, win rate, wins, losses, matches, rounds --
                  and everyday words for them
    grouped by    player ("who", "which teammate"), map, operator, side, site, match
                  type, match ("over time", "trend", "improving"), day, week, month
    filtered by   a map, an operator, attack/defense, ranked/unranked, wins/losses,
                  "last 10 matches", "last week", "since Sep 20", "in September",
                  "more than 10 kills" (matches where that happened), "at least 5 matches"
    and gives     a value, a ranking, a trend, a comparison ("X vs Y"), a count
                  ("how many"), a record, a summary ("how is X doing") or a match list
    situations    a team's rounds: post-plant, retakes, man down, the opening duel,
                  the round after a won or lost one, the first round ("our retake %",
                  "do we bounce back after losing a round?", "after losing the first round")

Only words the engine knows become SQL (metrics, groupings, orderings); every name,
number and date from a question is passed as a parameter.
"""

from __future__ import annotations

import difflib
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from metrics_engine import round_eps, side_label
from season_stats import GENERIC_TEAM_NAMES
from stats_db import EVENT, EVENT_SQL, MATCH_TYPES, STAGE_SQL, STAGES, TYPE_SQL, StatsDB, nice_day, nice_time

# ------------------------------------------------------------------ metrics --


@dataclass(frozen=True)
class Metric:
    key: str
    label: str              # column header and chart axis
    phrase: str             # in a sentence: "K/D", "win rate"
    match_sql: str | None   # aggregate over match_players rows, alias t
    round_sql: str | None   # aggregate over round_players rows, alias t
    kind: str = "ratio"     # ratio, pct, count, eps, signed: how it's rounded and shown
    higher_is_better: bool = True


_KD = "CASE WHEN SUM(t.{d}) = 0 THEN SUM(t.kills) * 1.0 ELSE SUM(t.kills) * 1.0 / SUM(t.{d}) END"
_WON = "COUNT(DISTINCT CASE WHEN t.won = {v} THEN {unit} END)"
_M_UNIT, _R_UNIT = "t.match_id", "t.match_id || ':' || t.round"
_WINS_M, _LOSS_M = _WON.format(v=1, unit=_M_UNIT), _WON.format(v=0, unit=_M_UNIT)
_WINS_R, _LOSS_R = _WON.format(v=1, unit=_R_UNIT), _WON.format(v=0, unit=_R_UNIT)
_HS = "100.0 * SUM(t.headshots) / NULLIF(SUM(t.kills), 0)"
CLUTCH_SIZES = range(1, 6)  # 1v1 to 1v5
LONGEST_QUESTION = 500  # characters: Ask's box and the assistant's take no more
# the clutches won (a metric each) and the clutches played that go with them: which ones (any size, or one), the
# ending of their keys, and what one and more of them are called
_CLUTCH_WON = {"clutches": ("> 0", "", "clutch", "clutches"),
               **{f"clutch_1v{n}": (f"= {n}", f"_1v{n}", f"1v{n}", f"1v{n}s") for n in CLUTCH_SIZES}}


def _clutches_played(size: str, end: str, one: str, many: str) -> list[Metric]:
    """The clutches played as the team's last one alive, won or lost (`size`: "> 0" for any, "= 2" for the 1v2s):
    their win rate, how many and how many were lost. Only the rounds know, and only those of the matches added since
    clutch attempts were counted (data version 6): the rest have none (NULL), so all three leave them out."""
    played = f"t.clutch_attempt {size}"
    return [Metric(f"clutch_rate{end}", f"{one.capitalize()} win %", f"{one} win rate", None,
                   f"100.0 * SUM({played} AND t.clutch IS NOT NULL) / NULLIF(SUM({played}), 0)", "pct"),
            Metric(f"clutch_attempts{end}", f"{one.capitalize()} attempts", f"{one} attempts", None,
                   f"SUM({played})", "count"),
            Metric(f"clutches_lost{end}", f"{many.capitalize()} lost", f"{many} lost", None,
                   f"SUM({played} AND t.clutch IS NULL)", "count", False)]


# a player's row (match_players or round_players, alias t): their match's result, their team's lead in rounds won
# before this round, their team's row of this round in team_rounds (one column of it) and of the round before
_MATCH_WON = "(SELECT w.won FROM match_players w WHERE w.match_id = t.match_id AND w.player_key = t.player_key)"
_LEAD = ("(SELECT SUM(p.won = 1) - SUM(p.won = 0) FROM round_players p WHERE p.match_id = t.match_id"
         " AND p.player_key = t.player_key AND p.round < t.round)")
_TEAM_ROUND = ("(SELECT r.{col} FROM team_rounds r WHERE r.match_id = t.match_id AND r.round = t.round"
               " AND r.team = t.team)")
_ROUND_BEFORE = ("(SELECT p.won FROM team_rounds p WHERE p.match_id = t.match_id AND p.round = t.round - 1"
                 " AND p.team = t.team)")
_TEAM_UNIT = "t.match_id || ':' || t.round || ':' || t.team"  # a team's round, once however many of it are counted


def _situations() -> list[Metric]:
    """A team's rounds by situation, as Team Analytics counts them (ask_engine.team_summary): of the rounds where
    one thing happened, the share where the next did. Each team's round counts once, however many of its players
    the chart takes in, so "your team" and "you" give the same rates. Only the rounds know (per round only)."""
    team = lambda col: _TEAM_ROUND.format(col=col)  # noqa: E731
    won, decided = f"{team('won')} = 1", f"{team('won')} IS NOT NULL"
    first = "t.round = 1 AND m.rounds = m.score0 + m.score1"  # the map's first round (the replay has every round)
    map_won = "(CASE WHEN t.team = 0 THEN m.score0 > m.score1 ELSE m.score1 > m.score0 END)"
    # (a round the replay has no team row for is in none of them)
    attack = f"t.side = 'attack' AND {team('planted')} IS NOT NULL"
    defense = f"t.side = 'defense' AND {team('planted')} IS NOT NULL"
    planted = f"{team('planted')} = 1"
    man_down = f"{team('man_down')} = 1"

    def share(of: str, part: str) -> str:
        return (f"100.0 * COUNT(DISTINCT CASE WHEN ({of}) AND ({part}) THEN {_TEAM_UNIT} END)"
                f" / NULLIF(COUNT(DISTINCT CASE WHEN ({of}) THEN {_TEAM_UNIT} END), 0)")

    return [Metric(key, label, phrase, None, share(of, part), "pct", better) for key, label, phrase, of, part, better in (
        ("openings_won", "Openings won %", "share of opening duels won", f"{team('opening')} IS NOT NULL",
         f"{team('opening')} = 1", True),
        ("after_opening_won", "Win % after winning the opening", "round win rate after winning the opening duel",
         f"{team('opening')} = 1 AND {decided}", won, True),
        ("after_opening_lost", "Win % after losing the opening", "round win rate after losing the opening duel",
         f"{team('opening')} = 0 AND {decided}", won, True),
        ("plant_rate", "Plant %", "plant rate", attack, planted, True),
        ("post_plant", "Post-plant win %", "post-plant win rate", f"{attack} AND {planted} AND {decided}", won, True),
        ("plants_stopped", "Plants stopped %", "share of plants stopped", defense, f"NOT {planted}", True),
        ("retakes", "Retake win %", "retake win rate", f"{defense} AND {planted} AND {decided}", won, True),
        ("man_down_rate", "Went 2+ down %", "share of rounds two or more players down", decided, man_down, False),
        ("back_to_even", "Back to even %", "share of man-down rounds brought back to even", man_down,
         f"{team('back_to_even')} = 1", True),
        ("man_down_wins", "Man-down win %", "man-down win rate", f"{man_down} AND {decided}", won, True),
        ("after_win", "Win % after a won round", "round win rate after a won round",
         f"{_ROUND_BEFORE} = 1 AND {decided}", won, True),
        ("after_loss", "Win % after a lost round", "bounce-back rate (round win rate after a lost round)",
         f"{_ROUND_BEFORE} = 0 AND {decided}", won, True),
        ("first_round", "First round win %", "first round win rate", f"{first} AND {decided}", won, True),
        ("first_won_map", "Map win % after winning round 1", "map win rate after winning the first round",
         f"{first} AND {won}", map_won, True),
        ("first_lost_map", "Map win % after losing round 1", "map win rate after losing the first round",
         f"{first} AND {team('won')} = 0", map_won, True))]


METRICS: dict[str, Metric] = {m.key: m for m in [
    # not rounded here: SQLite rounds halves up, and the scoreboard's round() would show 112.5 as 112
    Metric("eps", "EPS", "EPS", "100.0 * SUM(t.rating * t.rounds) / NULLIF(SUM(t.rounds), 0)", None, "eps"),
    Metric("kd", "K/D", "K/D", _KD.format(d="deaths"), _KD.format(d="died")),
    Metric("kills", "Kills", "kills", "SUM(t.kills)", "SUM(t.kills)", "count"),
    Metric("deaths", "Deaths", "deaths", "SUM(t.deaths)", "SUM(t.died)", "count", False),
    Metric("assists", "Assists", "assists", "SUM(t.assists)", "SUM(t.assists)", "count"),
    Metric("kpr", "Kills per round", "kills per round", "SUM(t.kills) * 1.0 / NULLIF(SUM(t.rounds), 0)",
           "SUM(t.kills) * 1.0 / COUNT(*)"),
    Metric("dpr", "Deaths per round", "deaths per round", "SUM(t.deaths) * 1.0 / NULLIF(SUM(t.rounds), 0)",
           "SUM(t.died) * 1.0 / COUNT(*)", "ratio", False),
    Metric("hs", "Headshot %", "headshot rate", _HS, _HS, "pct"),
    Metric("headshots", "Headshots", "headshot kills", "SUM(t.headshots)", "SUM(t.headshots)", "count"),
    Metric("kost", "KOST %", "KOST", "100.0 * SUM(t.kost_rounds) / NULLIF(SUM(t.rounds), 0)",
           "100.0 * SUM(t.kost) / COUNT(*)", "pct"),
    Metric("survival", "Survival %", "survival rate", "100.0 * SUM(t.rounds_survived) / NULLIF(SUM(t.rounds), 0)",
           "100.0 * (COUNT(*) - SUM(t.died)) / COUNT(*)", "pct"),
    Metric("entry", "Entry +/-", "entry differential", "SUM(t.entry_kills) - SUM(t.entry_deaths)",
           "SUM(t.entry_kill) - SUM(t.entry_death)", "signed"),
    # of the rounds' first fights you were in, the share you won
    Metric("entry_rate", "Opening duel %", "opening duel win rate",
           "100.0 * SUM(t.entry_kills) / NULLIF(SUM(t.entry_kills) + SUM(t.entry_deaths), 0)",
           "100.0 * SUM(t.entry_kill) / NULLIF(SUM(t.entry_kill) + SUM(t.entry_death), 0)", "pct"),
    Metric("entry_kills", "Entry kills", "entry kills", "SUM(t.entry_kills)", "SUM(t.entry_kill)", "count"),
    Metric("entry_deaths", "Entry deaths", "entry deaths", "SUM(t.entry_deaths)", "SUM(t.entry_death)", "count", False),
    Metric("clutches", "Clutches", "clutches", "SUM(t.clutches)", "SUM(t.clutch IS NOT NULL)", "count"),
    Metric("multikills", "Multikill rounds", "multikill rounds", "SUM(t.multikills)", "SUM(t.kills >= 2)", "count"),
    # rounds of three and four kills (exactly), and aces: only the rounds know
    Metric("triples", "3K rounds", "3K rounds", None, "SUM(t.kills = 3)", "count"),
    Metric("quads", "4K rounds", "4K rounds", None, "SUM(t.kills = 4)", "count"),
    Metric("aces", "Aces", "aces", None, "SUM(t.kills >= 5)", "count"),
    # the clutches won of one size, 1v1 to 1v5: only the rounds know
    *(Metric(f"clutch_1v{n}", f"1v{n} clutches", f"1v{n} clutches", None, f"SUM(t.clutch IS {n})", "count")
      for n in CLUTCH_SIZES),
    # the clutches played, won or lost: their win rate, how many and how many were lost (all, and of each size)
    *(m for played in _CLUTCH_WON.values() for m in _clutches_played(*played)),
    Metric("trade_kills", "Trade kills", "trade kills", "SUM(t.trade_kills)", "SUM(t.trade_kills)", "count"),
    Metric("traded", "Deaths traded", "deaths traded", "SUM(t.traded)", "SUM(t.traded)", "count"),
    Metric("plants", "Plants", "plants", "SUM(t.plants)", "SUM(t.planted)", "count"),
    Metric("defuses", "Defuses", "defuser disables", "SUM(t.defuses)", "SUM(t.defused)", "count"),
    Metric("objectives", "Objectives", "objectives", "SUM(t.plants) + SUM(t.defuses)",
           "SUM(t.planted) + SUM(t.defused)", "count"),
    Metric("win_rate", "Win %", "win rate", f"100.0 * {_WINS_M} / NULLIF({_WINS_M} + {_LOSS_M}, 0)",
           f"100.0 * {_WINS_R} / NULLIF({_WINS_R} + {_LOSS_R}, 0)", "pct"),
    Metric("wins", "Wins", "wins", _WINS_M, _WINS_R, "count"),
    Metric("losses", "Losses", "losses", _LOSS_M, _LOSS_R, "count", False),
    Metric("matches", "Matches", "matches", "COUNT(DISTINCT t.match_id)", "COUNT(DISTINCT t.match_id)", "count"),
    Metric("rounds", "Rounds", "rounds", "SUM(t.rounds)", f"COUNT(DISTINCT {_R_UNIT})", "count"),
    # a team's rounds by situation (Charts; Ask answers these with team_summary)
    *_situations(),
]}
SITUATION_METRICS = [m.key for m in _situations()]
CLUTCH_METRICS = set(_CLUTCH_WON)  # the clutches won
# the clutch win rates (with what the clutches they're out of are called), and every number of the clutches played,
# which the matches added before those were counted don't have
_CLUTCH_RATES = {f"clutch_rate{end}": (end, one, many) for _, end, one, many in _CLUTCH_WON.values()}
# the clutches played and lost, said as done: "You have lost 14 clutches", "You have played 1 1v2"
_CLUTCH_COUNTS = {f"{kind}{end}": (done, one, many) for _, end, one, many in _CLUTCH_WON.values()
                  for kind, done in (("clutch_attempts", "played"), ("clutches_lost", "lost"))}
CLUTCH_PLAYED = {f"{kind}{end}" for _, end, _, _ in _CLUTCH_WON.values()
                 for kind in ("clutch_rate", "clutch_attempts", "clutches_lost")}
_ROUND_WORDS = {"win_rate": ("Round win %", "round win rate"), "wins": ("Rounds won", "rounds won"),
                "losses": ("Rounds lost", "rounds lost")}
RESULT_METRICS = {"win_rate", "wins", "losses"}
SAMPLE_METRICS = {"matches", "rounds"}
RECORD = ["wins", "losses", "win_rate"]
SUMMARY_MATCH = ["matches", "wins", "losses", "win_rate", "kd", "kpr", "hs", "kost", "survival", "entry", "clutches",
                 "eps"]
SUMMARY_ROUND = ["rounds", "win_rate", "kd", "kpr", "hs", "kost", "survival", "entry", "clutches"]

# the opening duel, said as winning or losing it: "who wins the first fight", "who lost opening duels"
_DUELS = ("the opening duel", "opening duels", "the first duel", "first duels", "the first fight", "first fights")

# everyday words for each metric; the longest wording in a question wins
METRIC_WORDS: dict[str, list[str]] = {
    "eps": ["eps", "rating", "performance score", "performance", "impact", "overall rating"],
    "kd": ["kd ratio", "kdr", "kd", "kill death ratio", "kill death", "kill to death", "kills to deaths",
           "kills per death"],
    "kpr": ["kpr", "kills per round", "kills a round", "kills each round"],
    "dpr": ["dpr", "deaths per round", "deaths a round"],
    "hs": ["headshot percentage", "headshot percent", "headshot rate", "headshots", "headshot", "head shots",
           "head shot", "hs percent", "hs", "aim", "aiming", "accuracy"],
    "headshots": ["headshot kills", "headshot kill", "kills by headshot", "kills with a headshot"],
    "kost": ["kost"],
    "survival": ["survival rate", "survival", "survive", "surviving", "srv", "stay alive"],
    "entry_kills": ["entry kills", "entry kill", "opening kills", "opening kill", "first kills", "first kill",
                    "first bloods", "first blood", "wins the most opening duels", "won the most opening duels",
                    "win the most opening duels", "most opening duels"],
    "entry_deaths": ["entry deaths", "entry death", "opening deaths", "opening death", "first deaths", "die first",
                     "died first", "dies first", "dying first", "first to die", "first one to die"]
                    + [f"{lose} {duel}" for lose in ("lose", "loses", "lost", "losing") for duel in _DUELS],
    "entry_rate": ["opening duel win rate", "opening duel win percentage", "opening duel percentage",
                   "opening duel percent", "opening duels won", "opening duel win",
                   "entry win rate", "entry success", "entry rate", "first kill rate", "first duel",
                   "first duels", "first fight", "first fights"]
                  + [f"{win} {duel}" for win in ("win", "wins", "won", "winning")
                     for duel in _DUELS + ("the first kill",)],
    "entry": ["entry differential", "entry diff", "entries", "entry", "entrying", "opening duels", "opening duel"],
    "clutches": ["clutches", "clutch", "clutched", "1vx"],
    # "1v1s", "1v4 situations" (a clutch, not a team's situations); "1 vs 2" and "one v three" are read as these
    **{f"clutch_1v{n}": [f"1v{n}{end}" for end in ("", "s", " clutches", " clutch", " situations", " situation")]
       for n in CLUTCH_SIZES},
    "multikills": ["multikill rounds", "multikills", "multikill", "multi kills", "multi kill"],
    "triples": ["3k rounds", "3k round", "3ks", "3k", "three kill rounds", "3 kill rounds", "triple kills",
                "triple kill", "triple kill rounds", "triples"],
    "quads": ["4k rounds", "4k round", "4ks", "4k", "four kill rounds", "4 kill rounds", "quad kills", "quad kill",
              "quad kill rounds", "quads"],
    "aces": ["aces", "ace", "aced", "5ks", "5k", "five kill rounds", "5 kill rounds"],
    "traded": ["dead for trade kill", "dead for trade", "deaths traded", "traded deaths", "got traded", "was traded"],
    "trade_kills": ["trade kills", "trade kill", "trades", "trading"],
    "plants": ["plants", "plant", "planted", "planting"],
    "defuses": ["defuses", "defuse", "defused", "defusing", "disables", "disable", "disabled"],
    "objectives": ["objectives", "objective"],
    "win_rate": ["win rate", "winrate", "win percentage", "win percent", "win ratio", "winning percentage", "win",
                 "winning"],
    "wins": ["wins", "won", "victories"],
    "losses": ["losses", "loss", "lost", "lose", "losing", "defeats"],
    "kills": ["kills", "kill", "killed", "frags", "fragged", "fraggers", "fragger", "fragging"],
    "deaths": ["deaths", "death", "died", "dies", "die", "dying", "got killed", "get killed", "gets killed",
               "getting killed", "been killed", "was killed", "were killed", "was i killed", "were we killed"],
    "assists": ["assists", "assist"],
    "rounds": ["rounds played", "rounds"],
    "matches": ["matches played", "games played", "matches", "games"],
}
_PHRASES = sorted(((p, k) for k, ps in METRIC_WORDS.items() for p in ps), key=lambda x: -len(x[0]))
_KEY_OF = {p: k for k, ps in METRIC_WORDS.items() for p in ps}

# ------------------------------------------------------------- dimensions --


# team names a replay gives when it has none of its own: not an opponent anyone means
# (Ranked replays say "YOUR TEAM" and "ENEMY TEAM": season_stats.GENERIC_TEAM_NAMES, which the season tracker uses)
_NAMELESS_TEAMS = {n.casefold() for n in GENERIC_TEAM_NAMES} | {
    "team 1", "team 2", "opponents", "opponent", "enemy", "enemies", "allies", "attackers", "defenders", "yellow",
    "alpha", "bravo"}


def named_team(name: str | None) -> bool:
    """Whether a team name is a real one, not a replay's stand-in ("Team A", "Blue") or nothing."""
    return bool(name and name.strip()) and " ".join(name.casefold().split()) not in _NAMELESS_TEAMS


# the team each row's player faced, trimmed, or NULL for a stand-in name: every use of opponents (Ask's
# filter and ranking, Charts, Players, Match day) reads it from here, so they all agree
_OPPONENT_NAME = "TRIM(CASE t.team WHEN 0 THEN m.team1 ELSE m.team0 END)"
OPPONENT_SQL = (f"CASE WHEN LOWER({_OPPONENT_NAME}) IN ({', '.join(repr(n) for n in sorted(_NAMELESS_TEAMS))}) "
                f"OR {_OPPONENT_NAME} = '' THEN NULL ELSE {_OPPONENT_NAME} END")


@dataclass(frozen=True)
class Dim:
    key: str
    label: str
    sql: str

    @property
    def noun(self) -> str:
        """One of them in a sentence: "map", "week" (its column says "Week of")."""
        return self.label.lower().removesuffix(" of")

    @property
    def nouns(self) -> str:
        """More than one: "maps", "matches", "leagues or tournaments"."""
        return " or ".join(map(_plural_word, self.noun.split(" or ")))


DIMS: dict[str, Dim] = {d.key: d for d in [
    Dim("player", "Player", "t.player_key"),
    Dim("map", "Map", "m.map"),
    Dim("operator", "Operator", "t.operator"),
    Dim("side", "Side", "t.side"),
    Dim("site", "Site", "t.site"),
    Dim("match_type", "Match type", TYPE_SQL),
    Dim("playlist", "Match type", "m.match_type"),  # what its replay says, whatever you've set it to
    Dim("stage", "Stage", STAGE_SQL),
    Dim("event", EVENT, EVENT_SQL),
    Dim("opponent", "Opponent", OPPONENT_SQL),
    Dim("match", "Match", "t.match_id"),
    Dim("player_match", "Player · match", "t.player_key || ' ' || t.match_id"),  # one player's one match
    Dim("day", "Day", "substr(m.played_at, 1, 10)"),
    Dim("week", "Week of", "date(m.played_at, '-6 days', 'weekday 1')"),
    Dim("month", "Month", "substr(m.played_at, 1, 7)"),
    # Charts' advanced slices (Ask's questions never group by these)
    Dim("hour", "Hour", "substr(m.played_at, 12, 2) || ':00'"),
    Dim("weekday", "Day of the week", "CASE strftime('%w', m.played_at) " + " ".join(
        f"WHEN '{n}' THEN '{day}'" for n, day in enumerate(
            ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"))) + " END"),
    Dim("result", "Match result", f"CASE {_MATCH_WON} WHEN 1 THEN 'Won' WHEN 0 THEN 'Lost' END"),
    # ...and the round's: what number it was, how it went, and the team's situation in it
    Dim("round", "Round", "t.round"),
    Dim("round_result", "Round result", "CASE t.won WHEN 1 THEN 'Won' WHEN 0 THEN 'Lost' END"),
    Dim("score", "Score before the round",
        f"CASE WHEN COALESCE({_LEAD}, 0) > 0 THEN 'Ahead' WHEN COALESCE({_LEAD}, 0) < 0 THEN 'Behind' ELSE 'Level' END"),
    Dim("opening", "Opening duel", f"CASE {_TEAM_ROUND.format(col='opening')} WHEN 1 THEN 'Won' WHEN 0 THEN 'Lost' END"),
    Dim("plant", "Defuser", f"CASE {_TEAM_ROUND.format(col='planted')} WHEN 1 THEN 'Planted' WHEN 0 THEN 'Not planted' END"),
    Dim("man_down", "Man down", f"CASE {_TEAM_ROUND.format(col='man_down')} WHEN 1 THEN 'Went 2+ down' "
                                "WHEN 0 THEN 'Never 2+ down' END"),
]}
# only the rounds know these (a match has many rounds, each on its own side, operator, ...)
ROUND_DIMS = {"operator", "side", "site", "round", "round_result", "score", "opening", "plant", "man_down"}
TIME_DIMS = {"match", "day", "week", "month"}

# ------------------------------------------------------------------- words --

_NUMBER_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen twenty".split())}
_NUM = r"(\d+|" + "|".join(_NUMBER_WORDS) + r")"
_MONTHS = {m: i for i, names in enumerate([
    (), ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"),
    ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
    ("dec", "december")]) for m in names}
_MONTH = "(?:" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + ")"
# a day is one or two digits on their own: "January 2030" is a month, not January 20
_DATE = (r"(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}(?:/\d{2,4})?|" + _MONTH + r" \d{1,2}(?!\d)(?:st|nd|rd|th)?(?: \d{4})?|"
         r"(?<!\d)\d{1,2}(?:st|nd|rd|th)? " + _MONTH + r"(?: \d{4})?)")
_UNIT_DAYS = {"day": 1, "days": 1, "week": 7, "weeks": 7, "month": 30, "months": 30}

# words that are never a player's name (in a question, or as the part of a name before a clan tag)
_COMMON = set("""
a about above after against all am an and any anyone are as at average avg be been best better between biggest
both bottom by can compare compared count data day days did do does doing done each every ever everyone everybody
fewest first for from game games get give good great had has have highest how i if im in is it its last least
list lobby lowest many match matches max me mine min month months more most much my myself number of on one only
or our ours over overall past per played player players playing plays recent recently rank ranking record round
rounds show since so stats statistics than that the their them then there these they this those time times to
today top total trend trending up us versus vs was we week weeks were what when where which who whos why will with
worst year yesterday you your team teams teammate teammates opponent opponents enemy enemies side sides map maps
operator operators op ops attack attacking defense defending defence defend ranked unranked mode summary overview
profile improving improve improved changed change progress history lately chart graph most played favorite
favourite main play better worse doing official officials scrim scrims scrimmage scrimmages practice practices
practicing casual casuals tag tagged stage stages swiss robin playoff playoffs playins preseason regular season
final finals semifinal semifinals semis quarterfinal quarterfinals gameday gamedays
league leagues tournament tournaments competition competitions event events
""".split())

_WORDS = {  # each idea's wordings, matched as whole words in the cleaned question
    "me": r"\b(i|me|my|mine|myself|im|ive|id)\b",
    "we": r"\b(we|us|our|ours|ourselves|my team|our team|my squad|the team|the teams|the squad)\b|"
          r"^team\b|\bteam (stats|summary|overview|record|numbers|report)\b",
    "teammates": r"\b(teammates?|team mates?|who i play with|played with|play with)\b",
    "opponents": r"\b(opponents?|enem(y|ies)|against me|against us|the other team)\b",
    "everyone": r"\b(everyone|everyones|everybody|everybodys|all players|anyone|any player|the lobby|in the lobby)\b",
    "trend": r"\b(over time|trend|trends|trending|progress|progression|improv(e|ed|es|ing|ement)|getting (better|worse)"
             r"|(going|gone|went|go|gotten|got) (up|down|better|worse)|dropp(ed|ing)|falling|fell off|rising|risen"
             r"|climbing|slipp(ed|ing)"
             r"|declin(e|ed|ing)|change[ds]?|changing|timeline|graph|chart|plot|per match|each match|every match|"
             r"match by match|per game|each game|by match|by game|over my|over our|over the)\b(?! types?\b)",
    "day": r"\b(per day|by day|each day|daily|day by day)\b",
    "week": r"\b(per week|by week|each week|weekly|week by week)\b",
    "month": r"\b(per month|by month|each month|monthly|month by month)\b",
    "compare": r"\b(compare|compared|comparison|versus|vs|or|between|side by side)\b",
    "count": r"\b(how many|number of|how often|count of|total number)\b",
    "record": r"\b(record|win loss|wl|wins and losses|win and loss)\b",
    "summary": r"\b(how (am i|are we|is|was|were|are|did|do|does|has|have)\b.*\b(doing|done|playing|performing|going)"
               r"|stats|statistics|summary|overview|profile|report card|tell me about|numbers|how good)\b",
    "list": r"\b(show|list|which matches|what matches|my matches|our matches|match history|games where|matches where|"
            r"recent matches|recent games|every match|all matches|all games|see matches|matches did|games did)\b",
    "most_played": r"\b(most played|played most|play most|plays most|play the most|plays the most|played the most|"
                   r"most often|favou?rite|main|"
                   r"mains|pick most|picked most|use most|used most|most used|most picked|play with most|"
                   r"played with most|play with the most|played with the most)\b",
}
_GROUP_WORDS = {  # the first that matches decides the grouping
    "opponent": r"\b(which opponents?|what opponents?|by opponent|per opponent|each opponent|every opponent|"
                r"(hardest|toughest|easiest|best|worst|strongest|weakest) "
                r"(opponents?(?! players?\b)|teams? (we|i)(ve| have)? (play|played|face|faced))|"
                r"opponents? (we|i) (beat|lose to|lost to|struggle against)|"
                r"who (do|did|have) (we|i) (play|played|do|done|perform|performed) (the )?(best|worst|better|worse) "
                r"against|which teams? (do|did|have) (we|i) "
                r"(beat|lose to|lost to|struggle against|play|played)|against which teams?|record against (each|every))\b",
    "side": r"\b(sides|by side|per side|each side|which side|what side)\b",
    "site": r"\b(sites|by site|per site|each site|which site|what site|bomb sites?|best site|worst site|"
            r"(best|worst|strongest|weakest) (attack|attacking|defen[cs]e|defending) sites?)\b",
    "match_type": r"\b(ranked (vs|or|and|versus) unranked|unranked (vs|or|and|versus) ranked|match types?|"
                  r"game types?|by playlist|by mode|playlists?|queues)\b",
    "stage": r"\b(by stage|per stage|each stage|every stage|which stages?|what stages?|stage by stage)\b",
    "event": r"\b(by|per|each|every|which|what) (leagues?|tournaments?|competitions?|events?)\b",
    "operator": r"\b(operators|ops|by operator|per operator|each operator|which operators?|what operators?|"
                r"which ops?|best operators?|worst operators?|operator|op)\b",
    "rank": r"\b(rank|ranking|rankings|leaderboard|standings?|what place|which place)\b",
    "map": r"\b(maps|by map|per map|each map|which map|what map|best map|worst map|on what map|maps? with|"
           r"(best|worst|strongest|weakest) (attack|attacking|defen[cs]e|defending) maps?|"
           r"where (do|did) (i|we) (do|play|perform|win)|where (am|are) (i|we) (best|worst|strongest|weakest)|"
           r"where (do|did|have) (i|we) (\w+ ){1,3}(the )?(most|least|fewest|best|worst))\b",  # "where do I die the most"
    "player": r"\b(who|whos|whom|which players?|what players?|players|by player|per player|each player|"
              r"teammates?|best player|worst player|top players?|mvp|fraggers?)\b",
}
# wins beside losses: "in wins vs losses", "when we win compared to when we lose", "by result" ("wins and losses"
# alone is a record: the count of each)
_WINS, _LOSSES = r"(my |our |the )?(wins|victories|won matches|matches (i|we) won)", r"(my |our |the )?(losses|lost " \
    r"matches|matches (i|we) lost)"
_VERSUS = r"(vs|versus|v|or|compared (to|with)|against)"
_WHEN_WIN, _WHEN_LOSE = r"when (i|we) (win|won)", r"when (i|we) (lose|lost)"
_BY_RESULT = (r"\b((in|from|during) " + _WINS + r" (" + _VERSUS + r"|and) (in )?" + _LOSSES
              + r"|(in|from|during) " + _LOSSES + r" (" + _VERSUS + r"|and) (in )?" + _WINS
              + r"|wins " + _VERSUS + r" losses|losses " + _VERSUS + r" wins"
              + r"|" + _WHEN_WIN + " " + _VERSUS + " " + _WHEN_LOSE
              + r"|" + _WHEN_LOSE + " " + _VERSUS + " " + _WHEN_WIN
              + r"|by (match )?result|won (vs|versus) lost|lost (vs|versus) won)\b")
# the match types a question can name (parser.py's names), to say when there are none of one
_MATCH_TYPE_WORDS = {"ranked": ("Ranked", "Ranked matches"), "unranked": ("Unranked", "Unranked matches"),
                     "quick": ("Quick Match", "Quick Matches"), "custom": ("Custom game", "custom games")}
# the types and stages a match can be given (stats_db.MATCH_TYPES and STAGES), as a question names them: "in scrims"
_TAG_WORDS = {"Game day": r"\b(officials?|game ?days?)\b", "Scrim": r"\bscrim(s|mage|mages)?\b",
              "Practice": r"\bpractic(e|es|ing)\b", "Casual": r"\bcasuals?\b"}
_STAGE_WORDS = {  # the first that matches: "playoff semis" are the semifinals
    "Preseason": r"\bpre ?season\b", "Regular season": r"\bregular season\b", "Group stage": r"\bgroup stages?\b",
    "Round robin": r"\bround robins?\b", "Swiss stage": r"\bswiss( stage| rounds?)?\b",
    # (named on its own or as a stage: "how do we play in wins" isn't about the play-ins)
    "Play-ins": r"\bplay ?ins\b|\bplayin\b|\bthe play ?in\b|\bplay ?in (stages?|games?|matches|series|bracket)\b",
    "Playoffs: Round of 16": r"\bround of (16|sixteen)\b",
    "Playoffs: Quarterfinals": r"\b(play ?offs? )?quarter ?finals?\b",
    "Playoffs: Semifinals": r"\b(play ?offs? )?(semi ?finals?|semis)\b",
    "Playoffs: Third place": r"\bthird place\b", "Playoffs: Finals": r"\b(play ?offs? |grand )?finals\b",
    "Playoffs": r"\bplay ?offs?\b",
}
# words before a name that make it an operator: "as Rook", "playing Rook"
_AS_OPERATOR = {"as", "play", "plays", "playing", "played", "pick", "picks", "picking", "picked", "main", "mains",
                "maining", "using"}
# "me and my teammates", "where do I rank among my teammates": a comparison that includes me
_WITH_ME = (r"\b(compare|compared|comparison|vs|versus|against|rank|ranking|place|stack up|stacks up|measure up|"
            r"me and|and me|i and|and i)\b")
_TEAMMATES_PHRASE = (r"\b(my|our) team ?mates?\b|\b(who|which players?)? ?(do|did|have)? ?i (usually |most |often )?"
                     r"(play|played|queue|queued) with\b")
_BEST = r"\b(best|top|strongest|greatest|better|good|great|leading|mvp)\b"
_WORST = r"\b(worst|bottom|weakest|worse|bad|poor|poorest|struggl\w*)\b"
_HIGH = r"\b(most|highest|max|maximum|more|largest|biggest|higher)\b"
_LOW = r"\b(least|lowest|min|minimum|fewest|fewer|less|smallest|lower)\b"
# dying first said as something done: "who dies first" is who does it most, not who has the fewest entry deaths
_DIES_FIRST = (r"\b(die|dies|died|dying) first\b|\bfirst (one )?to die\b|"
               r"\b(lose|loses|lost|losing) (the )?(opening|first) (duels?|fights?)\b")

# ------------------------------------------------------------------ helpers --


def fold(text: str) -> str:
    """Lowercase, accents off: "Jäger" -> "jager", "Nøkk" -> "nokk"."""
    text = text.replace("ø", "o").replace("Ø", "O").replace("æ", "ae").replace("ß", "ss")
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().casefold()


def loose(text: str) -> str:
    """Only letters and digits: "Paltry.FBRD" -> "paltryfbrd"."""
    return re.sub(r"[^0-9a-z]", "", fold(text))


MAX_NUMBER = 10_000  # "last 999999999999 matches" is every match, not a number too big for SQLite or a date


def _number(word: str) -> int:
    return min(int(word), MAX_NUMBER) if word.isdigit() else _NUMBER_WORDS[word]


def _has(pattern: str, text: str) -> bool:
    return re.search(pattern, text) is not None


# a clutch's size however it's written: "1 v 2", "1vs2", "1 versus 2", "one v two" (each read as "1v2")
_ONE_VS = re.compile(r"\b(?:1|one) ?(?:v|vs|versus) ?([1-5]|one|two|three|four|five)(?=s?\b)")


def _one_vs(text: str) -> str:
    return _ONE_VS.sub(lambda m: f"1v{_number(m[1])}", text)


_KNOWN_WORDS = set(_COMMON) | {loose(p) for p, _ in _PHRASES}
# words many team names have, so never one team's short name on their own
_TEAM_WORDS = {"esports", "gaming", "team", "club", "academy", "university", "college", "school", "high", "varsity",
               "black", "gold", "white", "blue", "green", "purple", "orange", "silver", "state", "united", "squad",
               "clan", "crew", "official"}
# what comes before a team that's named: "vs night", "against northgate", "when we played storm", "lost to them"
_BEFORE_OPPONENT = re.compile(r"\b(vs|v|versus|against|beat|beats|beating|beaten|play|plays|playing|played|face|faces|"
                              r"facing|faced|scout|scouting|(lost|lose|loses|losing) to)\W*$")


def _as_name(question: str, start: int, typed: str) -> bool:
    """Whether the word at `start` of the question, as typed, is written as a name: capitalised ("Night"), possessive
    ("night's"), or after "vs", "against", "played"... ("vs night"). Otherwise a word of a team's name can just be a
    word: "my K/D at night" isn't about Night Owls."""
    return typed[:1].isupper() or typed.endswith(("'s", "’s")) or \
        _BEFORE_OPPONENT.search(fold(question[:start])) is not None


@dataclass
class Entity:
    kind: str       # player, team, opponent, map, operator
    value: str      # player key, team name, map, operator
    display: str
    start: int      # character span in the question
    end: int


def opponent_names(db: StatsDB, me: str | None) -> list[str]:
    """The teams `me` has played against, by the names the replays give them (not "Team A" or "Blue")."""
    if not me:
        return []
    rows = db.query(f"SELECT DISTINCT {OPPONENT_SQL} AS name FROM match_players t "
                    "JOIN matches m ON m.match_id = t.match_id WHERE t.player_key = ?", [db.key_of(me)])
    return sorted({r["name"] for r in rows if named_team(r["name"])}, key=str.casefold)


@dataclass
class Vocab:
    """What the database knows: the names a question can mention."""
    players: dict[str, str]              # player key -> name as last seen
    me: str | None                       # the user's player key
    rosters: dict[str, list[str]]        # team -> player keys
    maps: list[str]
    operators: list[str]
    match_types: list[str]
    aliases: dict[str, list[tuple[str, str]]] = field(default_factory=dict)  # loose text -> [(kind, value)]
    types: list[str] = field(default_factory=list)  # what your matches are: "Game day", "Scrim", "Ranked"...
    stages: list[str] = field(default_factory=list)  # and their stages of a season
    events: list[str] = field(default_factory=list)  # the leagues and tournaments they were for
    opponents: list[str] = field(default_factory=list)  # the teams you've played against, by name
    other_names: dict[str, str] = field(default_factory=dict)  # a name a player had before (or one linked) -> key
    partial: set[str] = field(default_factory=set)  # aliases that are a word of an opponent's name: see _as_name

    @classmethod
    def from_db(cls, db: StatsDB) -> "Vocab":
        me = db.me()
        types, said = db.types(), db.distinct("match_type")
        vocab = cls(players=db.players(), me=db.key_of(me) if me else None,
                    rosters={t: db.keys_of(ps) for t, ps in db.rosters().items()},
                    maps=db.distinct("map"), operators=db.distinct("operator"),
                    match_types=said + [t for t in types if t == "Ranked" and t not in said], types=types,
                    stages=db.stages(), events=db.events(),
                    opponents=opponent_names(db, me), other_names=db.other_names())
        vocab.build_aliases()
        return vocab

    def build_aliases(self) -> None:
        aliases: dict[str, list[tuple[str, str]]] = {}

        def add(alias: str, kind: str, value: str) -> None:
            if alias and (kind, value) not in aliases.setdefault(alias, []):
                aliases[alias].append((kind, value))

        for team in self.rosters:
            add(loose(team), "team", team)
        for team in self.opponents:
            if loose(team) not in aliases:  # a saved team of yours with the same name is yours
                add(loose(team), "opponent", team)
        firsts = [loose(m.split()[0]) for m in self.maps]
        for m, first in zip(self.maps, firsts):
            add(loose(m), "map", m)
            if " " in m and len(first) >= 4 and first not in _KNOWN_WORDS and firsts.count(first) == 1:
                add(first, "map", m)  # "kafe" for Kafe Dostoyevsky
        for op in self.operators:
            add(loose(op), "operator", op)
        taken = set(aliases) | _KNOWN_WORDS
        for key, name in self.players.items():
            add(loose(name), "player", key)
        for name, key in self.other_names.items():  # a name they changed: theirs, unless someone has it now
            if not any(kind == "player" for kind, _ in aliases.get(loose(name), [])):
                add(loose(name), "player", key)
        # the part of a name either side of its clan tag ("Paltry" for Paltry.FBRD) when only one player has it
        parts: dict[str, set[str]] = {}
        for key, name in self.players.items():
            for part in re.split(r"[^0-9a-z]+", fold(name)):
                # and the name before its trailing digits: "GoDz" for GoDz5042, "Zapper" for Zapper1205
                for piece in {part, re.sub(r"\d+$", "", part)}:
                    if len(piece) >= 3 and piece not in taken:
                        parts.setdefault(piece, set()).add(key)
        for part, keys in parts.items():
            if len(keys) == 1 and part not in aliases:
                add(part, "player", next(iter(keys)))
        for event in self.events:  # a league or tournament, or a word of its name: "NECC" for NECC Division II
            for name in (event, *event.split()):
                if len(loose(name)) >= 3 and loose(name) not in _KNOWN_WORDS and \
                        not any(kind != "event" for kind, _ in aliases.get(loose(name), [])):
                    aliases[loose(name)] = [("event", name)]
        # a word of an opponent's name only it has ("Northgate" for Northgate Esports), unless it's anything else's,
        # when it's written as a name (_as_name)
        words: dict[str, set[str]] = {}
        for team in self.opponents:
            for word in team.split():
                if len(loose(word)) >= 4 and loose(word) not in _KNOWN_WORDS | _TEAM_WORDS:
                    words.setdefault(loose(word), set()).add(team)
        partial = [word for word, teams in words.items() if len(teams) == 1 and word not in aliases]
        for word in partial:
            add(word, "opponent", next(iter(words[word])))
        self.aliases, self.partial = aliases, set(partial)

    def display(self, kind: str, value: str) -> str:
        return self.players.get(value, value) if kind == "player" else value

    def find(self, question: str) -> tuple[list[Entity], list[str]]:
        """The names in a question (longest match first), and notes about any guesses."""
        tokens = [(m.group(0), m.start(), m.end()) for m in re.finditer(r"[^\s,;:!?()\"]+", question)]
        used = [False] * len(tokens)
        found: list[Entity] = []
        notes: list[str] = []
        for size in (4, 3, 2, 1):
            for i in range(len(tokens) - size + 1):
                if any(used[i:i + size]):
                    continue
                start, end = tokens[i][1], tokens[i + size - 1][2]
                typed = question[start:end].rstrip(".?!")
                text = re.sub(r"(?:'s|’s|'|’)$", "", typed)
                candidates = self.aliases.get(loose(text), [])
                if candidates and loose(text) in self.partial and not _as_name(question, start, typed):
                    continue  # just a word here: "night" in "my K/D at night"
                if candidates:
                    before = re.findall(r"[a-z]+", fold(question[:start]))[-1:]
                    kind, value, note = self._pick(candidates, text, possessive=text != typed,
                                                   as_operator=bool(before) and before[0] in _AS_OPERATOR)
                    if kind == "player" and not note and any(
                            k == value and loose(n) == loose(text) for n, k in self.other_names.items()):
                        note = f"“{text}” is an earlier name of {self.display(kind, value)}: I counted their " \
                               f"matches under each name."
                    found.append(Entity(kind, value, self.display(kind, value), start, end))
                    used[i:i + size] = [True] * size
                    if note:
                        notes.append(note)
        # a name typed slightly wrong: "Paltri" -> Paltry.FBRD; one that looks like a gamertag but matches
        # nobody is pointed out rather than quietly ignored
        for i, (token, start, end) in enumerate(tokens):
            word = _one_vs(loose(re.sub(r"(?:'s|’s)$", "", token)))  # "1vs5" is a clutch's size, not a name
            if used[i] or len(word) < 4 or word in _KNOWN_WORDS or re.fullmatch(r"[\d/\-.:+%]+", token):
                continue
            close = []
            if len(word) >= 5:  # a word of an opponent's name only where it's written as a name ("traded": no team)
                named = _as_name(question, start, token)
                close = difflib.get_close_matches(word, [a for a in self.aliases if named or a not in self.partial],
                                                  n=1, cutoff=0.8)
            if close:
                kind, value, _ = self._pick(self.aliases[close[0]], token)
                found.append(Entity(kind, value, self.display(kind, value), start, end))
                used[i] = True
                notes.append(f"I took “{token}” to mean {self.display(kind, value)}.")
            elif re.search(r"\d|[._\-]|[a-z][A-Z]", token.strip(".?!,")):
                notes.append(f"I don't know anyone called “{token.strip('.?!,')}” in your matches.")
        found.sort(key=lambda e: e.start)
        return found, notes

    def _pick(self, candidates: list[tuple[str, str]], text: str, possessive: bool = False,
              as_operator: bool = False) -> tuple[str, str, str | None]:
        """Which of the things a name matches is meant, and a note when it could be a player too."""
        # a player typed exactly as their name ("Rook-_-") beats the operator Rook
        for kind, value in candidates:
            if kind == "player" and fold(self.players.get(value, "")) == fold(text):
                return kind, value, None
        order = {"team": 0, "opponent": 1, "map": 2, "operator": 3, "player": 4, "event": 5}
        first = min(candidates, key=lambda c: order[c[0]])
        player = next((c for c in candidates if c[0] == "player"), None)
        if player is None or player == first or (as_operator and first[0] == "operator"):  # "as Rook"
            return first[0], first[1], None
        # "Rook's K/D" is the player Rook-_-; "my K/D as Rook" is the operator
        chosen, other = (player, first) if possessive and first[0] == "operator" else (first, player)
        return chosen[0], chosen[1], (f"“{text}” could be {self._describe(*chosen)} or {self._describe(*other)}: "
                                       f"I went with {self._describe(*chosen)}.")

    def _describe(self, kind: str, value: str) -> str:
        return f"the {kind} {self.display(kind, value)}"


def _clean(question: str, entities: list[Entity]) -> str:
    """The question for keyword matching: names blanked out, lowercase, accents off, "K/D" -> "kd",
    and punctuation dropped apart from what numbers and dates need."""
    text = question
    for e in sorted(entities, key=lambda e: e.start, reverse=True):
        text = text[:e.start] + " @ " + text[e.end:]
    text = fold(text)
    text = re.sub(r"\bk\s*[/\-]\s*d\b", "kd", text)
    text = re.sub(r"\bw\s*/\s*l\b", "wl", text)
    text = re.sub(r"(\d)\s*%", r"\1 percent", text).replace("%", " percent ")
    text = re.sub(r"[’']", "", text)
    text = re.sub(r"[^0-9a-z+<>=./@ -]", " ", text)
    text = re.sub(r"(?<!\d)[/-]|[/-](?!\d)", " ", text)   # "/" and "-" only inside dates
    text = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", text)       # "." only inside numbers
    return _one_vs(re.sub(r"\s+", " ", text).strip())


def _find_metrics(text: str) -> list[str]:
    """Metric keys in the order they're mentioned; the longest wording wins ("kills per round", not "kills")."""
    spans: list[tuple[int, int, str]] = []
    for phrase, key in _PHRASES:
        if phrase not in text:
            continue
        for m in re.finditer(r"\b" + re.escape(phrase) + r"\b", text):
            if not any(s < m.end() and m.start() < e for s, e, _ in spans):
                spans.append((m.start(), m.end(), key))
    ordered: list[str] = []
    for _, _, key in sorted(spans):
        if key not in ordered:
            ordered.append(key)
    return ordered


def _date(text: str, now: datetime) -> datetime | None:
    """A date written in a question: 2026-09-20, 9/20, Sep 20, 20 September 2026."""
    try:
        if m := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text):
            return datetime(*map(int, m.groups()))
        explicit_year = re.search(r"\d{4}|\d/\d{1,2}/\d{2,4}", text) is not None
        if m := re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?", text):
            year = int(m.group(3)) if m.group(3) else now.year
            found = datetime(year + 2000 if year < 100 else year, int(m.group(1)), int(m.group(2)))
        elif m := re.fullmatch(r"(" + _MONTH + r") (\d{1,2})(?:st|nd|rd|th)?(?: (\d{4}))?", text):
            found = datetime(int(m.group(3) or now.year), _MONTHS[m.group(1)], int(m.group(2)))
        elif m := re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)? (" + _MONTH + r")(?: (\d{4}))?", text):
            found = datetime(int(m.group(3) or now.year), _MONTHS[m.group(2)], int(m.group(1)))
        else:
            return None
    except ValueError:  # "Feb 30"
        return None
    if found > now and not explicit_year:
        found = found.replace(year=found.year - 1)  # "Dec 30" asked in January means last year
    return found


def _stamp(d: datetime) -> str:
    return d.strftime("%Y-%m-%d %H:%M:%S")


# -------------------------------------------------------------------- query --


@dataclass
class Query:
    """A question, understood."""
    kind: str = "value"          # value, rank, trend, compare, count, summary, matches, unknown
    metrics: list[str] = field(default_factory=list)
    group: str | None = None     # a DIMS key
    who: str = "me"              # me, players, team, my_team, teammates, opponents, everyone
    players: list[str] = field(default_factory=list)   # player keys
    team: str | None = None
    team_min: int | None = None  # a team played a match when this many of it were on one side (default 3)
    teams: list[str] = field(default_factory=list)     # every team named (for a comparison)
    compare: str | None = None   # what a comparison is between: player, team, map, operator, side, match_type
    maps: list[str] = field(default_factory=list)
    operators: list[str] = field(default_factory=list)
    opponents: list[str] = field(default_factory=list)  # only matches against these teams ("vs Metro Tech")
    side: str | None = None
    match_type: str | None = None
    match_types: list[str] = field(default_factory=list)  # the two compared in "ranked vs custom"
    tag: str | None = None       # only matches of this type, the one you've given them ("in scrims")
    stage: str | None = None     # only this stage of a season; "Playoffs" is all of them...
    stage_only: bool = False     # ...unless it's just the matches set to that and nothing more
    events: list[str] = field(default_factory=list)  # only matches for these leagues and tournaments
    won: int | None = None       # only matches won (1) or lost (0)
    since: str | None = None     # "YYYY-MM-DD HH:MM:SS", inclusive
    until: str | None = None     # exclusive
    last_matches: int | None = None
    first_matches: int | None = None
    periods: list[tuple[str, str, str | None]] = field(default_factory=list)  # compared: (label, since, until)
    order: str | None = None     # best, worst, high, low
    limit: int | None = None
    conditions: list[tuple[str, str, float]] = field(default_factory=list)  # (metric, op, value)
    min_matches: int | None = None
    min_rounds: int | None = None
    by_rounds: bool = False      # wins and losses counted in rounds ("how many rounds did we win?"), not matches
    highlight_me: bool = False
    most_played: bool = False
    by_result: bool = False      # a ranking's first stat in wins and in losses too ("best K/D in wins vs losses")
    notes: list[str] = field(default_factory=list)
    # Charts' advanced filters, which no question sets: (a DIMS key, "in" / "not in" / "between", its values), or
    # ("teammate" / "against", player keys) for the matches those players were in with or against each player
    filters: list[tuple[str, str, list[Any]]] = field(default_factory=list)
    # only each player's matches where they did this ("10+ kills"): (metric, op, value), on their own match's numbers
    each_conditions: list[tuple[str, str, float]] = field(default_factory=list)

    @property
    def level(self) -> str:
        """Which table answers it: per round for operators/sides/sites and aces, else per match."""
        if self.group in ROUND_DIMS or self.operators or self.side or self.by_rounds or \
                any(METRICS[m].match_sql is None for m in self.metrics) or any(f[0] in ROUND_DIMS for f in self.filters):
            return "round"
        if self.metrics == ["rounds"] and self.who not in ("me", "players"):
            return "round"  # a team's rounds are distinct rounds, not player-rounds
        return "match"


def _read_time(text: str, q: Query, now: datetime) -> str:
    """Time filters -> q.since / until / last_matches / first_matches; returns the text without them."""
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)

    def take(pattern: str) -> re.Match | None:
        nonlocal text
        m = re.search(pattern, text)
        if m:
            text = text[:m.start()] + " " + text[m.end():]
        return m

    if m := take(r"\b(last|past|previous|recent|latest|most recent) " + _NUM + r" (matches|match|games|game)\b"):
        q.last_matches = _number(m.group(2))
    if m := take(r"\bfirst " + _NUM + r" (matches|match|games|game)\b"):
        q.first_matches = _number(m.group(1))
    if take(r"\b(my |our |the )?(last|latest|previous|most recent) (match|game)\b"):
        q.last_matches = 1
    if m := take(r"\b(last|past) " + _NUM + r" (days|day|weeks|week|months|month)\b"):
        q.since = _stamp(today - timedelta(days=_number(m.group(2)) * _UNIT_DAYS[m.group(3)] - 1))
    original = text
    periods: list[tuple[int, str, datetime, datetime | None]] = []  # (where in the question, label, start, end)
    # an evening's matches run past midnight: last night is yesterday noon to 6 am today, tonight from noon on
    evening = today + timedelta(hours=12) if now.hour >= 6 else today - timedelta(hours=12)
    ranges = [
        ("last night", today - timedelta(hours=12), today + timedelta(hours=6)),
        ("tonight", evening, None),
        ("yesterday", today - timedelta(days=1), today),
        ("today", today, None),
        ("last week", today - timedelta(days=today.weekday() + 7), today - timedelta(days=today.weekday())),
        ("this week", today - timedelta(days=today.weekday()), None),
        ("last month", (today.replace(day=1) - timedelta(days=1)).replace(day=1), today.replace(day=1)),
        ("this month", today.replace(day=1), None),
        ("this year", today.replace(month=1, day=1), None),
    ]
    for words, start, end in ranges:
        if take(r"\b" + words + r"\b"):
            periods.append((original.find(words), words, start, end))
    if m := take(r"\bbetween (" + _DATE + r") and (" + _DATE + r")"):
        a, b = _date(m.group(1), now), _date(m.group(2), now)
        if a and b:
            q.since, q.until = _stamp(min(a, b)), _stamp(max(a, b) + timedelta(days=1))
    for word, attr, shift in (("since", "since", 0), ("from", "since", 0), ("after", "since", 1),
                              ("before", "until", 0), ("until", "until", 1), ("on", "on", 0)):
        m = re.search(r"\b" + word + r" (" + _DATE + r")", text)
        if m and (d := _date(m.group(1), now)):
            text = text[:m.start()] + " " + text[m.end():]
            if attr == "on":
                q.since, q.until = _stamp(d), _stamp(d + timedelta(days=1))
            else:
                setattr(q, attr, _stamp(d + timedelta(days=shift)))
    # "since January", "before March 2026": a month without a day, from its first day (after and until: from its end)
    for word, attr, after in (("since", "since", False), ("from", "since", False), ("after", "since", True),
                              ("before", "until", False), ("until", "until", True)):
        if m := re.search(r"\b" + word + r" (" + _MONTH + r")(?: (\d{4}))?\b", text):
            month = _MONTHS[m.group(1)]
            year = int(m.group(2)) if m.group(2) else (now.year if month <= now.month else now.year - 1)
            text = text[:m.start()] + " " + text[m.end():]
            setattr(q, attr, _stamp(datetime(year + (month == 12), month % 12 + 1, 1) if after else datetime(year, month, 1)))
    # "in September"; and when comparing, bare month names too ("September vs August")
    months = r"\b(?:in |during )" if not _has(_WORDS["compare"], text) else r"\b(?:in |during )?"
    while m := take(months + r"(" + _MONTH + r")(?: (\d{4}))?\b"):
        month = _MONTHS[m.group(1)]
        year = int(m.group(2)) if m.group(2) else (now.year if month <= now.month else now.year - 1)
        start = datetime(year, month, 1)
        label = start.strftime("%B") + (f" {year}" if year != now.year else "")
        periods.append((original.find(m.group(1)), label, start,
                        datetime(year + (month == 12), month % 12 + 1, 1)))
    if len(periods) >= 2:  # "this week vs last week": a comparison of periods, in the order asked
        q.periods = [(label, _stamp(s), _stamp(e) if e else None) for _, label, s, e in sorted(periods)]
    elif periods:
        _, _, start, end = periods[0]
        q.since, q.until = _stamp(start), (_stamp(end) if end else None)
    if q.last_matches is None and q.since is None and take(r"\b(recently|lately|recent|these days|nowadays)\b"):
        q.last_matches = 10
        q.notes.append("“Recently” means the last 10 matches.")
    return re.sub(r"\s+", " ", text).strip()


_OPS = {"at least": ">=", "atleast": ">=", "minimum of": ">=", "more than": ">", "greater than": ">", "over": ">",
        "above": ">", "less than": "<", "fewer than": "<", "under": "<", "below": "<", "at most": "<=",
        "no more than": "<=", ">=": ">=", "<=": "<=", ">": ">", "<": "<"}
_OP_RE = "|".join(re.escape(w) for w in sorted(_OPS, key=len, reverse=True))
_METRIC_RE = "|".join(re.escape(p) for p, _ in _PHRASES)


def _read_conditions(text: str, q: Query) -> str:
    """"more than 10 kills", "10+ kills", "K/D above 1.5", "at least 5 matches" -> q.conditions / min sample."""

    def add(word: str, op: str, value: str) -> None:
        key = _KEY_OF[word]
        if key in SAMPLE_METRICS and op in (">=", ">"):  # "at least 5 matches": a minimum sample
            number = int(float(value)) + (op == ">")
            if key == "matches":
                q.min_matches = number
            else:
                q.min_rounds = number
        else:
            q.conditions.append((key, op, float(value)))

    patterns = [
        (r"\b(" + _OP_RE + r") ?(\d+(?:\.\d+)?) ?(" + _METRIC_RE + r")\b", lambda m: add(m[3], _OPS[m[1]], m[2])),
        (r"\b(\d+) ?\+ ?(" + _METRIC_RE + r")\b", lambda m: add(m[2], ">=", m[1])),
        (r"\b(" + _METRIC_RE + r") (?:of )?(" + _OP_RE + r") ?(\d+(?:\.\d+)?)\b",
         lambda m: add(m[1], _OPS[m[2]], m[3])),
    ]
    for pattern, handle in patterns:
        while m := re.search(pattern, text):
            handle(m)
            text = text[:m.start()] + " " + text[m.end():]
    return re.sub(r"\s+", " ", text).strip()


@dataclass
class _Reading:
    """What interpret has read of a question so far, shared by its steps: the text left to read (each
    step takes out the words it used) and what earlier steps found that later ones decide by."""

    question: str
    text: str = ""
    entities: list[Entity] = field(default_factory=list)
    players: list[str] = field(default_factory=list)
    their: bool = False           # "PSU's best player": one of theirs
    wants_me: bool = False
    wants_we: bool = False
    named_types: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    attack: bool = False
    defense: bool = False
    group: str | None = None
    single_match: bool = False
    best_time: bool = False  # "my best week": the days, weeks or months ranked, not a trend over them
    by_result: bool = False  # "my K/D in wins vs losses": the won matches beside the lost ones
    counting: bool = False


def interpret(question: str, vocab: Vocab, now: datetime | None = None) -> Query:
    """Read a plain-English question into a Query, one step at a time: who and what it names, which
    matches, how to group them, whose stats, which stats, in what order, and what kind of answer."""
    q, r = Query(), _Reading(question)
    _read_names(r, q, vocab, now or datetime.now())
    _read_match_filters(r, q, vocab)
    _read_grouping(r, q)
    _read_whose(r, q, vocab)
    _read_metrics(r, q)
    _read_order(r, q)
    _read_kind(r, q)
    _fill_defaults(q, vocab)
    return q


def _read_names(r: _Reading, q: Query, vocab: Vocab, now: datetime) -> None:
    """The players, teams, maps, operators and opponents it names, its time and conditions, and whether
    it asks about me or us."""
    question = r.question
    entities, q.notes = vocab.find(question)
    # "who got the ace?", "any aces?": the five-kill round, not the operator Ace (who you play "as")
    if re.search(r"\b(an|the|any|got|get|gets|getting|hit|hits|had|have|has) aces?\b|\baced\b", fold(question)) \
            and not re.search(r"\b(as|play|plays|played|playing|on) ace\b", fold(question)):
        entities = [e for e in entities if not (e.kind == "operator" and fold(e.value) == "ace")]
    r.entities = entities
    text = _clean(question, entities)
    text = _read_time(text, q, now)
    r.text = _read_conditions(text, q)

    r.players = list(dict.fromkeys(e.value for e in entities if e.kind == "player"))
    q.teams = list(dict.fromkeys(e.value for e in entities if e.kind == "team"))
    q.team = q.teams[0] if q.teams else None
    q.maps = list(dict.fromkeys(e.value for e in entities if e.kind == "map"))
    q.operators = list(dict.fromkeys(e.value for e in entities if e.kind == "operator"))
    q.opponents = list(dict.fromkeys(e.value for e in entities if e.kind == "opponent"))
    named = {loose(e.value) for e in entities if e.kind == "event"}
    q.events = [v for v in vocab.events if named & {loose(v), *map(loose, v.split())}]
    # "PSU's best player", "PSU's K/D": theirs (the name found takes its "'s" along)
    r.their = any(e.kind == "opponent" and (question[e.start:e.end].endswith(("'s", "’s"))
                                            or re.match(r"['’]s\b", question[e.end:])) for e in entities)
    r.wants_we = _has(_WORDS["we"], r.text)
    # "tell me about Sacri", "show me the top players": that "me" is who's asking, not whose stats
    asking = re.sub(r"\b(tell|show|give|get|let|help|remind|find|send) me\b", " ", r.text)
    r.wants_me = _has(_WORDS["me"], re.sub(_WORDS["we"], " ", asking))
    if r.wants_me and vocab.me and vocab.me not in r.players:
        r.players.insert(0, vocab.me)


def _read_match_filters(r: _Reading, q: Query, vocab: Vocab) -> None:
    """Which matches: a match type ("ranked", "scrims"), a stage ("playoffs"), only wins or only losses."""
    r.text = re.sub(r"\branked (by|on|in terms of)\b", "rank by", r.text)  # "ranked by K/D" orders; it isn't Ranked
    text = r.text
    types = text.replace("quick play", "quick").replace("quickplay", "quick")
    r.named_types = [mt for mt in vocab.match_types  # "ranked", "unranked", "quick match", "custom games", "customs"
                     if (word := re.sub(r" ?(match|game)$", "", loose(mt))) and _has(r"\b" + word + r"s?\b", types)]
    # one named that isn't in the stats ("my kd in unranked" with no Unranked matches) finds nothing, and says why
    missing = [(match_type, phrase) for word, (match_type, phrase) in _MATCH_TYPE_WORDS.items()
               if match_type not in vocab.match_types and _has(r"\b" + word + r"s?\b", types)]
    q.match_type = r.named_types[-1] if r.named_types else missing[-1][0] if missing else None
    q.notes += [f"There are no {phrase} in your stats." for _, phrase in missing]
    own = lambda names, known: {n: r"\b" + re.escape(_clean(n, [])) + r"(es|s)?\b" for n in names if n not in known}
    r.tags = [tag for tag, pattern in (_TAG_WORDS | own(vocab.types, {*MATCH_TYPES, *vocab.match_types})).items()
              if _has(pattern, text)]
    q.tag = r.tags[0] if len(r.tags) == 1 else None  # two are compared (_read_grouping)
    stages = own(vocab.stages, STAGES) | _STAGE_WORDS
    q.stage = next((s for s, pattern in stages.items() if _has(pattern, text)), None)
    # (one no match has finds nothing: the answer says why)
    # the words go once read: a "round robin" isn't about rounds, nor a "game day" about days
    for pattern in filter(None, (stages.get(q.stage or ""), _TAG_WORDS["Game day"])):
        text = r.text = " ".join(re.sub(pattern, " ", text).split())
    # wins beside losses ("my K/D in wins vs losses"): grouped by result once the words go, so no "wins" is counted
    if m := re.search(_BY_RESULT, text):
        r.by_result, text = True, " ".join((text[:m.start()] + " " + text[m.end():]).split())
        r.text = text
    # only wins / losses: the words go once read, so "wins" isn't also taken as the thing to count
    for won, pattern in ((1, r"\b(in|from|during|only) (my |our |the )?(wins|victories)\b|\bwhen (i|we) (won|win)\b|"
                             r"\bmatches (i|we) won\b"),
                         (0, r"\b(in|from|during|only) (my |our |the )?losses\b|\bwhen (i|we) (lost|lose)\b|"
                             r"\bmatches (i|we) lost\b")):
        if m := re.search(pattern, text):
            q.won = won
            r.text = text[:m.start()] + " " + text[m.end():]
            break


def _read_grouping(r: _Reading, q: Query) -> None:
    """How to group the matches: by map, operator, side, week, match..., or not at all; and a side."""
    text = r.text
    r.attack = attack = _has(r"\b(attack|attacking|attacker|attackers|atk|offense|offence)\b", text)
    r.defense = defense = _has(r"\b(defen[cs]e|defending|defender|defenders|def|defend)\b", text)
    q.most_played = _has(_WORDS["most_played"], text) or \
        _has(r"\b(what|which) (operators?|ops|characters?|maps?) (do|does|did) .{0,20}\b(play|use|pick|run)\b", text)
    # "who plays Twitch?": the players who've played that operator, most rounds first
    who_plays = bool(q.operators) and _has(r"\bwho (else )?(plays|played|mains|picks|picked|uses|used|runs|ran)\b", text)
    q.most_played = q.most_played or who_plays

    group = next((g for g, pattern in _GROUP_WORDS.items() if _has(pattern, text)), None)
    if who_plays:
        group = "player"
    if group == "rank":  # "where do I rank", "leaderboard": players, unless it says what else to rank
        group = next((g for g in ("map", "operator", "side", "site") if _has(_GROUP_WORDS[g], text)), "player")
    if q.most_played and group is None:
        group = "operator" if q.operators or (_has(r"\b(characters?|mains?)\b", text)
                                              and not _has(r"\bmaps?\b", text)) else "map"
    if attack and defense:
        group = "side"
    elif attack or defense:
        q.side = "attack" if attack else "defense"
    for g in ("day", "week", "month"):
        if _has(_WORDS[g], text):
            group = g
    if _has(_WORDS["trend"], text) and group not in ("day", "week", "month"):
        group = "match"
    # "most kills in a match", "my best games": single matches ranked, not totals or a trend
    r.single_match = _has(r"\bin (?:a|one|1|a single|one single|any) (?:match|game)\b|\bsingle (?:match|game)\b|"
                          r"\b(?:best|worst|top|highest|lowest) (?:match|game)(?:es|s)?\b(?! type)", text)
    if r.single_match and group in (None, "match", "player"):
        group = "player_match" if group == "player" else "match"
    # "my best week", "top 3 days by kills", "which day did I get the most kills": those periods ranked, not a
    # trend ("which day do I play best" is the day of the week, the assistant's; "what day was my best match" a match)
    elif best := re.search(r"\b(?:best|worst|top|bottom|strongest|weakest|greatest)(?: " + _NUM + r")? "
                           r"(?P<period>day|week|month)s?\b(?! of the week)|"
                           r"\b(?:which|what) (?P<asked>day|week|month) (?:did|was|were|had)\b", text):
        group, r.best_time = best["period"] or best["asked"], True
    if r.by_result and group is None:
        group = "result"  # "my K/D in wins vs losses"
    elif r.by_result:  # "who has the best K/D in wins vs losses": each one's, in wins beside losses
        q.by_result = True
    if group is None and len(r.named_types + r.tags) >= 2:
        group = "match_type"  # "ranked vs custom", "scrims vs game days"
    if group is None and len({e.value for e in r.entities if e.kind == "event"}) >= 2:
        group = "event"  # "our league vs the Fall Cup"
    if group == "match_type":
        q.match_type = None  # "ranked vs unranked" compares them rather than keeping one
    # "most defuses", "best K/D", "opponents with the best K/D": with nobody named, that's a ranking of players
    if group is None and _has("|".join((_BEST, _WORST, _HIGH, _LOW)), text) and not (
            r.wants_me or r.wants_we or r.players or q.team or q.maps or q.operators or q.side
            or _has(_WORDS["record"], text) or _has(_WORDS["count"], text)):
        group = "player"
    r.group = group


# "how many enemies did I kill?": the enemies killed are your kills, not the enemies' stats
_KILLED_THEM = (r"\b(enem(y|ies)|opponents?)( players)?( have| did| has)? (i|we) (kill|killed|frag|fragged)\b|"
                r"\b(kill|killed|kills|frag|fragged|frags) (the |an? )?(enem(y|ies)|opponents?)\b")


def _read_whose(r: _Reading, q: Query, vocab: Vocab) -> None:
    """Whose stats: mine, my team's, named players', a team's, the opponents', or everyone's."""
    text, group, players = r.text, r.group, r.players
    ranking_players = group in ("player", "player_match")
    if _has(_WORDS["teammates"], text) and ranking_players:
        if vocab.me and _has(_WITH_ME, text) and _has(_WORDS["me"], re.sub(_TEAMMATES_PHRASE, " ", text)):
            q.who, q.highlight_me = "my_team", True  # my whole side, me included
        else:
            q.who = "teammates"
    elif (_has(_WORDS["opponents"], re.sub(_KILLED_THEM, " ", text)) or r.their) and group != "opponent":
        q.who = "opponents"  # "PSU's best player": one of theirs, from the matches against them
    elif vocab.me and ranking_players and _has(r"\b(carr(y|ies|ied|ying)|mvp|most valuable)\b", text):
        q.who = "my_team"  # "who carries?": one of yours
    elif _has(_WORDS["everyone"], text):
        q.who = "everyone"
    elif q.team:
        q.who = "team"
    elif players and not (ranking_players and players == [vocab.me]):
        q.who, q.players = "players", players
    elif r.wants_we:
        q.who = "my_team"
    elif ranking_players:
        q.who = "everyone"
        q.highlight_me = r.wants_me and vocab.me is not None
    else:
        q.who = "me"


# a clutch and its result, said together: "how many 1v1s did I win", "clutch win rate", "how often do I win 1v2s",
# "clutches lost", "1v3s played" (not "my win rate and clutches": two stats)
_CLUTCH_RATE = r"rate|ratio|percent\w*|success\w*|how often|record"
_CLUTCH_LOST = r"lose|loses|losing|lost|loss|losses"
_CLUTCH_TRIED = r"attempt\w*|tried|played|faced|been in"
_CLUTCH_WORD = r"(clutch\w*|1v[1-5x]s?)"
_OUTCOME = rf"(win|wins|winning|won|{_CLUTCH_RATE}|{_CLUTCH_LOST}|{_CLUTCH_TRIED})"
_CLUTCH_RESULT = re.compile(rf"\b{_CLUTCH_WORD}( (?!and\b)\S+){{0,3}} {_OUTCOME}\b|"
                            rf"\b{_OUTCOME}( (?!and\b)\S+){{0,3}} {_CLUTCH_WORD}\b")


def _read_metrics(r: _Reading, q: Query) -> None:
    """What to measure: "matches"/"rounds" are only the thing asked about in counts and "most played"."""
    text = r.text
    found = _find_metrics(text)
    r.counting = counting = _has(_WORDS["count"], text)
    q.metrics = [m for m in found if m not in SAMPLE_METRICS or counting or q.most_played]
    if counting and any(m not in SAMPLE_METRICS for m in q.metrics):
        q.metrics = [m for m in q.metrics if m not in SAMPLE_METRICS]  # "how many matches have we won": wins
    if not q.metrics and counting:
        q.metrics = [m for m in found if m in SAMPLE_METRICS][:1]
    if "hs" in q.metrics and (counting and _has(r"\b(headshots|head shots)\b", text)
                              or _has(r"\b(most|fewest|least) (headshots|head shots)\b", text)):  # "how many headshots?"
        q.metrics = ["headshots" if m == "hs" else m for m in q.metrics]
    # "how often do I get the first kill?", "% of my rounds with the first blood": the opening duels won, not a count
    if "entry_kills" in q.metrics and _has(r"\bhow often\b|\bpercent\w*|%|\b(rate|share)\b", text) \
            and not _has(r"\b(how many|number of|total)\b", text):
        q.metrics = list(dict.fromkeys("entry_rate" if m == "entry_kills" else m for m in q.metrics))
    if counting and "win_rate" in q.metrics and not _has(r"\bhow often\b", text):  # "how many matches did we win?"
        q.metrics = list(dict.fromkeys("wins" if m == "win_rate" else m for m in q.metrics))
    # "how many rounds did we win on Border?", "rounds lost", "my round win rate" (not "kills per round")
    if set(q.metrics) & RESULT_METRICS and _has(r"\brounds? (won|lost|wins?|losses|win rate|win %)\b|"
                                                 r"\b(won|lost|win|lose|wins|losses) (\w+ ){0,3}rounds?\b|"
                                                 r"\brounds? (did|do|have|has) \w+ (win|won|lose|lost)\b", text):
        q.by_rounds = True
        q.metrics = [m for m in q.metrics if m != "rounds"] or q.metrics
    if _has(_WORDS["record"], text):
        q.metrics = RECORD + [m for m in q.metrics if m not in RESULT_METRICS]
    # "how many 1v1s did I win", "clutch win rate", "clutches lost": the clutch is what's won or lost, not the
    # match or the round
    if set(q.metrics) & CLUTCH_METRICS and (said := _CLUTCH_RESULT.search(text)):
        kinds: tuple[str, ...] = ()  # what's asked of the clutches: the ones won (as found) unless it's one of these
        if "win_rate" in q.metrics or _has(rf"\b({_CLUTCH_RATE})\b", said[0]):
            kinds = ("clutch_rate", "clutch_attempts", "clutches_lost")  # the rate, and what it's out of
        elif _has(rf"\b({_CLUTCH_LOST})\b", said[0]):
            kinds = ("clutches_lost",)
        elif _has(rf"\b({_CLUTCH_TRIED})\b", said[0]):
            kinds = ("clutch_attempts",)
        q.metrics = list(dict.fromkeys(
            k for m in q.metrics if m not in RESULT_METRICS
            for k in ([f"{kind}{_CLUTCH_WON[m][1]}" for kind in kinds] if kinds and m in CLUTCH_METRICS else [m])))


def _read_order(r: _Reading, q: Query) -> None:
    """Best or worst first, highest or lowest, and how many ("top 5")."""
    text = r.text
    if _has(_BEST, text):
        q.order = "best"
    elif _has(_WORST, text):
        q.order = "worst"
    elif _has(_HIGH, text):
        q.order = "high"
    elif _has(_LOW, text):
        q.order = "low"
    if q.most_played or (q.order is None and q.metrics[:1] == ["entry_deaths"] and _has(_DIES_FIRST, text)):
        q.order = "high"
    if r.group == "opponent":  # a hard opponent is one you win little against, an easy one much
        if _has(r"\b(hardest|toughest|strongest|struggle|lose to|lost to)\b", text):
            q.order = "worst"
        elif _has(r"\b(easiest|weakest)\b", text):
            q.order = "best"
    if m := re.search(r"\b(?:top|best|worst|bottom|highest|lowest) " + _NUM + r"\b", text) or \
            re.search(r"\b" + _NUM + r" (?:best|worst|top|highest|lowest|most|least)\b", text):
        q.limit = _number(m.group(1))


def _read_kind(r: _Reading, q: Query) -> None:
    """What kind of answer: a comparison, a ranking, a trend, a count, a list of matches, a summary or a value."""
    text, group, players, counting = r.text, r.group, r.players, r.counting
    compare = [k for k, n in (("player", len(players)), ("team", len(q.teams)), ("map", len(q.maps)),
                              ("operator", len(q.operators)), ("opponent", len(q.opponents))) if n >= 2]
    if len(q.periods) >= 2:
        q.kind, q.compare, q.group = "compare", "period", None
    elif compare and (_has(_WORDS["compare"], text) or group in (None, compare[0])):
        q.kind, q.compare = "compare", compare[0]
        q.group = {"player": "player", "map": "map", "operator": "operator", "opponent": "opponent"}.get(q.compare)
        if q.compare == "player":
            q.who, q.players = "players", players
        elif q.compare == "team":
            q.who = "team"
    elif group == "side" and r.attack and r.defense:
        q.kind, q.compare, q.group = "compare", "side", "side"
    elif r.single_match and group in ("match", "player_match"):
        q.kind, q.group = "rank", group
    elif group == "match_type" and len(r.named_types) == 2:
        q.kind, q.compare, q.group, q.match_types = "compare", "match_type", "playlist", r.named_types
    elif group in TIME_DIMS and not r.best_time:
        q.kind, q.group = "trend", group
    elif group:
        q.kind, q.group = "rank", group
    elif q.metrics in (["wins"], ["losses"]) and not counting and _has(r"\b(show|list|see|view)\b", text):
        # "show my losses": those matches, not how many
        q.kind, q.won, q.metrics = "matches", int(q.metrics == ["wins"]), []
    elif counting:
        # "how many teabags": something it can't count is said so, not answered with a count of matches
        noun = re.search(r"\b(?:how many|number of|count of) ([a-z]+)", text)
        if not q.metrics and noun and noun.group(1) not in _KNOWN_WORDS:
            q.kind = "unknown"
            q.notes.append(f"I don't know how to count “{noun.group(1)}” yet.")
        else:
            q.kind = "count"
    elif (_has(_WORDS["list"], text) or (q.conditions and not q.metrics)) and \
            (_has(r"\b(matches|match|games|game)\b", text) or q.last_matches or q.conditions
             or (q.won is not None and not q.metrics and not _has(_WORDS["summary"], text))):  # "show matches we lost"
        q.kind = "matches"
    elif not q.metrics and _has(_WORDS["summary"], text):
        q.kind = "summary"
    elif not q.metrics and q.last_matches:
        q.kind = "matches"
    elif not q.metrics and (r.entities or r.wants_me or r.wants_we or q.side or q.match_type or q.tag or q.stage
                            or q.events):
        q.kind = "summary"
    elif q.metrics:
        q.kind = "value"
    else:
        q.kind = "unknown"


def _fill_defaults(q: Query, vocab: Vocab) -> None:
    if q.by_result and (q.kind != "rank" or q.most_played or q.group in ("match", "player_match")):
        q.by_result = False  # a trend or comparison has its own grouping: one at a time
        q.notes.append("Wins beside losses is a question of its own (“my K/D in wins vs losses”): "
                       "this is all matches.")
    round_level = q.group in ROUND_DIMS or bool(q.operators) or bool(q.side) or \
        any(METRICS[m].match_sql is None for m in q.metrics)
    # a match win rate in wins is always 100% (a round win rate isn't), nor are there wins in losses
    by_result_only = q.by_result and not round_level
    if by_result_only and q.metrics and set(q.metrics) <= RESULT_METRICS:
        q.notes.append("A win rate in wins is always 100%, so this is by K/D.")
    if not q.metrics:
        if q.kind == "rank" and q.group == "player":
            q.metrics = [("rounds" if round_level else "matches") if q.most_played else "eps"]
        elif q.kind == "rank" and q.group in ("match", "player_match"):
            q.metrics = ["eps"]  # "my best game"
        elif q.kind == "rank" and q.most_played:
            q.metrics = ["rounds" if round_level else "matches"]
        elif q.kind in ("rank", "compare") and q.group in ("map", "operator", "side", "site", "match_type",
                                                            "playlist", "stage", "event", "opponent", "day",
                                                            "week", "month"):
            q.metrics = ["win_rate", "kd"]
        elif q.kind in ("rank", "compare") and q.group == "result":
            q.metrics = ["kd", "eps", "kost", "kpr", "survival"]  # how you play in wins beside losses
        elif q.kind in ("trend", "rank"):
            q.metrics = ["kd"]  # anything else ranked with nothing named to rank by
        elif q.kind == "count":
            q.metrics = ["matches"]
        elif q.kind == "compare" and q.compare == "team":
            q.metrics = ["win_rate", "wins", "losses", "matches"]  # teams compared by their results
        elif q.kind == "compare" and q.compare in ("player", "period") and not round_level:
            q.metrics = ["kd", "eps", "win_rate", "kpr", "hs", "kost", "survival", "entry", "clutches", "matches"]
        elif q.kind in ("summary", "compare"):
            q.metrics = list(SUMMARY_ROUND if round_level else SUMMARY_MATCH)
    if by_result_only:
        q.metrics = [m for m in q.metrics if m not in RESULT_METRICS] or ["kd"]
    if round_level and "eps" in q.metrics:  # EPS belongs to a whole match
        q.metrics = [m for m in q.metrics if m != "eps"] or ["kd"]
        if q.kind not in ("summary", "compare"):
            q.notes.append("EPS is worked out per match, so it can't be split by round: showing K/D instead.")
    if q.who in ("everyone", "opponents") and q.group != "player" and any(m in RESULT_METRICS for m in q.metrics) \
            and vocab.me:
        q.who = "me"  # every match has a winner and a loser: everyone together wins exactly half
    if q.who in ("me", "my_team", "teammates", "opponents") and not vocab.me:
        q.notes.append("I can't tell which player you are, so this covers everyone. Name a player to narrow it down.")
        q.who = "everyone"
    if q.kind == "rank" and q.group == "player" and q.min_matches is None:
        q.min_matches = {"everyone": 3, "opponents": 2, "teammates": 2, "my_team": 2}.get(q.who, 1)
        if q.last_matches:  # "top fraggers in my last 5 matches": in half of them, not 3 of 5
            q.min_matches = min(q.min_matches, max(1, q.last_matches // 2))
    if q.kind == "rank" and q.group in ("operator", "site") and q.min_rounds is None and not q.most_played:
        q.min_rounds = 5
    if q.kind == "rank" and q.group == "map" and q.min_matches is None and not q.most_played:
        q.min_matches = 2
    if q.kind == "rank" and q.group in ("player", "player_match", *TIME_DIMS) and q.limit is None:
        q.limit = 10
    if q.kind == "matches" and q.limit is None:
        q.limit = q.last_matches or q.first_matches or 10


# ---------------------------------------------------------------------- SQL --


_COMPARE = (">", ">=", "<", "<=", "=", "!=")  # the comparisons a condition can make


class _SQL:
    """FROM/WHERE for a query, with its parameters in order."""

    def __init__(self, q: Query, vocab: Vocab, level: str):
        self.q, self.vocab, self.level = q, vocab, level
        table = "round_players" if level == "round" else "match_players"
        self.from_ = f"{table} t JOIN matches m ON m.match_id = t.match_id"
        self.where: list[str] = []
        self.params: list[Any] = []
        self._scope()
        self._filters()

    def _in(self, column: str, values: list[Any]) -> None:
        self.where.append(f"{column} IN ({', '.join('?' * len(values)) or 'NULL'})")
        self.params.extend(values)

    def _scope(self) -> None:
        q, me = self.q, self.vocab.me
        mine = "SELECT 1 FROM match_players s WHERE s.match_id = t.match_id AND s.player_key = ? AND s.team {op} t.team"
        if q.who == "players":
            self._in("t.player_key", q.players)
        elif q.who == "me":
            self._in("t.player_key", [me])
        elif q.who == "my_team":
            self.where.append(f"EXISTS ({mine.format(op='=')})")
            self.params.append(me)
        elif q.who == "teammates":
            self.where.append(f"EXISTS ({mine.format(op='=')}) AND t.player_key != ?")
            self.params += [me, me]
        elif q.who == "opponents":
            self.where.append(f"EXISTS ({mine.format(op='!=')})")
            self.params.append(me)
        elif q.who == "team":
            # a team played a match when enough of it was on one side; like Build a team, the side with
            # the most of its players counts, and only its own players' numbers do
            keys = self.vocab.rosters.get(q.team, [])
            marks = ", ".join("?" * len(keys)) or "NULL"
            self.where.append(
                f"t.player_key IN ({marks}) AND EXISTS (SELECT 1 FROM (SELECT match_id, team, COUNT(*) AS n,"
                f" ROW_NUMBER() OVER (PARTITION BY match_id ORDER BY COUNT(*) DESC, team) AS pick"
                f" FROM match_players WHERE player_key IN ({marks}) GROUP BY match_id, team) r"
                f" WHERE r.pick = 1 AND r.n >= ? AND r.match_id = t.match_id AND r.team = t.team)")
            self.params += keys + keys + [max(1, min(q.team_min or 3, len(keys)))]

    def _filters(self) -> None:
        q = self.q
        if q.maps:
            self._in("m.map", q.maps)
        if q.opponents:
            self._in(DIMS["opponent"].sql, q.opponents)
        if q.operators and self.level == "round":
            self._in("t.operator", q.operators)
        if q.side and self.level == "round":
            self.where.append("t.side = ?")
            self.params.append(q.side)
        if q.match_type:
            self.where.append(f"? IN (m.match_type, {TYPE_SQL})")  # the replay says so, or you do
            self.params.append(q.match_type)
        if q.tag:
            self.where.append(f"{TYPE_SQL} = ?")
            self.params.append(q.tag)
        if q.stage:  # "Playoffs" has the "Playoffs: Semifinals" in it
            self.where.append(f"({STAGE_SQL} = ? OR {STAGE_SQL} LIKE ?)")
            self.params += [q.stage, q.stage if q.stage_only else q.stage + ": %"]
        if q.events:
            self._in(EVENT_SQL, q.events)
        if q.won is not None:
            if self.level == "round":  # the match's result, not the round's
                self.where.append("EXISTS (SELECT 1 FROM match_players w WHERE w.match_id = t.match_id"
                                  " AND w.player_key = t.player_key AND w.won = ?)")
            else:
                self.where.append("t.won = ?")
            self.params.append(q.won)
        self._advanced()
        if q.since:
            self.where.append("m.played_at >= ?")
            self.params.append(q.since)
        if q.until:
            self.where.append("m.played_at < ?")
            self.params.append(q.until)
        if (q.group in ROUND_DIMS and self.level == "round") or q.group in ("opponent", "stage", "event"):
            self.where.append(f"{DIMS[q.group].sql} IS NOT NULL")

    def _advanced(self) -> None:
        """Charts' filters (q.filters, q.each_conditions). Only known dims, operators and metrics become SQL; one
        that can't apply here (a round's dim, counting matches) is left out."""
        for dim, op, values in self.q.filters:
            values = [v for v in values if isinstance(v, (str, int, float)) and not isinstance(v, bool)][:200]
            if dim in ("teammate", "against") and op == "with" and values:
                marks = ", ".join("?" * len(values))
                self.where.append(f"EXISTS (SELECT 1 FROM match_players o WHERE o.match_id = t.match_id AND o.team "
                                  f"{'=' if dim == 'teammate' else '!='} t.team AND o.player_key IN ({marks}))")
                self.params += values
            elif dim not in DIMS or (dim in ROUND_DIMS and self.level != "round") or dim in TIME_DIMS:
                continue
            elif op == "between" and len(values) == 2:
                self.where.append(f"{DIMS[dim].sql} BETWEEN ? AND ?")
                self.params += values
            elif op == "in":
                self._in(DIMS[dim].sql, values)
            elif op == "not in" and values:  # a match with no opponent's name isn't against the ones left out
                self.where.append(f"({DIMS[dim].sql} IS NULL OR {DIMS[dim].sql} NOT IN ({', '.join('?' * len(values))}))")
                self.params += values
        for key, op, value in self.q.each_conditions:
            if key in METRICS and METRICS[key].match_sql and op in _COMPARE and isinstance(value, (int, float)):
                own = re.sub(r"\bt\.", "c.", METRICS[key].match_sql)  # their one row of this match
                self.where.append(f"(SELECT {own} FROM match_players c WHERE c.match_id = t.match_id"
                                  f" AND c.player_key = t.player_key) {op} ?")
                self.params.append(value)

    def only(self, match_ids: list[str] | None) -> "_SQL":
        if match_ids is not None:
            self._in("t.match_id", match_ids)
        return self

    def where_sql(self) -> str:
        return (" WHERE " + " AND ".join(self.where)) if self.where else ""


def _metric_sql(key: str, level: str) -> str:
    sql = METRICS[key].round_sql if level == "round" else METRICS[key].match_sql
    if sql is None:  # never a stand-in number: interpret keeps EPS off rounds and aces off matches
        raise ValueError(f"{key} can't be worked out per {level}")
    return sql


def _label(key: str, level: str) -> str:
    return _ROUND_WORDS[key][0] if level == "round" and key in _ROUND_WORDS else METRICS[key].label


def _phrase(key: str, level: str) -> str:
    return _ROUND_WORDS[key][1] if level == "round" and key in _ROUND_WORDS else METRICS[key].phrase


def _match_ids(db: StatsDB, q: Query, vocab: Vocab, level: str) -> list[str] | None:
    """The matches a query is limited to, in play order: those where its conditions held
    ("more than 10 kills") and/or the last/first N; None when it isn't limited."""
    per_match = [c for c in q.conditions] if not (q.kind == "rank" and q.group == "player") else []
    n = q.last_matches or q.first_matches
    if not per_match and not n:
        return None
    sql = _SQL(q, vocab, level)
    params = list(sql.params)
    text = f"SELECT t.match_id FROM {sql.from_}{sql.where_sql()} GROUP BY t.match_id"
    if per_match:
        text += " HAVING " + " AND ".join(f"({_metric_sql(k, level)}) {op} ?" for k, op, _ in per_match)
        params += [v for _, _, v in per_match]
    text += f" ORDER BY MAX(m.played_at) {'ASC' if q.first_matches else 'DESC'}"
    if n:
        text += " LIMIT ?"
        params.append(n)
    ids = [r["match_id"] for r in db.query(text, params)]
    return ids if q.first_matches else ids[::-1]


def _descending(q: Query, metric: str) -> bool:
    if q.most_played or q.order == "high":
        return True
    if q.order == "low":
        return False
    better_high = METRICS[metric].higher_is_better
    return not better_high if q.order == "worst" else better_high


def _aggregate(db: StatsDB, q: Query, vocab: Vocab, metrics: list[str], group: str | None, *,
               ids: list[str] | None = None, level: str | None = None, minimums: bool = True,
               limit: int | None = None) -> list[dict[str, Any]]:
    """One aggregate query: a row per group (or one row), with "key" and a column per metric,
    plus "matches" and "rounds"."""
    level = level or q.level
    sql = _SQL(q, vocab, level).only(ids)
    cols = list(dict.fromkeys(metrics + ["matches", "rounds"]))
    select = [f"{_metric_sql(k, level)} AS {k}" for k in cols]
    params = list(sql.params)
    text = ""
    if group:
        select.insert(0, f"{DIMS[group].sql} AS key")
        if group in ("match", "player_match"):
            select += ["MAX(m.played_at) AS played_at", "MAX(m.map) AS map", "MAX(t.player_key) AS player_key"]
        text = f" GROUP BY {DIMS[group].sql}"
        having = []
        if q.kind == "rank" and group == "player":  # "players with more than 50 kills": their totals
            for k, op, v in q.conditions:
                having.append(f"({_metric_sql(k, level)}) {op} ?")
                params.append(v)
        if q.kind == "rank" and metrics and not q.most_played:  # nothing to rank by: no kills for a headshot rate
            having.append(f"({_metric_sql(metrics[0], level)}) IS NOT NULL")
        if minimums and q.min_matches:
            having.append(f"({_metric_sql('matches', level)}) >= ?")
            params.append(q.min_matches)
        if minimums and q.min_rounds and level == "round":
            having.append(f"({_metric_sql('rounds', level)}) >= ?")
            params.append(q.min_rounds)
        if having:
            text += " HAVING " + " AND ".join(having)
        if group in TIME_DIMS and q.kind != "rank":  # a trend, oldest first; "my best matches" rank
            text += " ORDER BY MIN(m.played_at)"
        elif metrics:
            # level on the first: more matches first, then the next stat ("my best day": the 2-0 day, then K/D)
            worse_first = q.order in ("worst", "low")
            then = [f"{k} {'DESC' if METRICS[k].higher_is_better != worse_first else 'ASC'}, "
                    for k in metrics[1:2] if k not in SAMPLE_METRICS]
            text += f" ORDER BY {metrics[0]} {'DESC' if _descending(q, metrics[0]) else 'ASC'}, matches DESC, " \
                    f"{''.join(then)}key"
        if limit:
            text += " LIMIT ?"
            params.append(limit)
    rows = db.query(f"SELECT {', '.join(select)} FROM {sql.from_}{sql.where_sql()}{text}", params)
    return [r for r in rows if not group or r["key"] is not None]


# ----------------------------------------------------------------- answers --


@dataclass
class Answer:
    ok: bool
    understood: str               # what was looked up, in plain English
    headline: str                 # the answer, in one sentence
    columns: list[str] = field(default_factory=list)
    rows: list[dict[str, Any]] = field(default_factory=list)
    chart: dict[str, Any] | None = None   # {"kind": "line" | "bar", "x": column, "y": column}
    notes: list[str] = field(default_factory=list)
    formats: dict[str, str] = field(default_factory=dict)  # column -> ratio | pct | count | eps | signed
    query: Query | None = None


def fmt(value: Any, kind: str) -> str:
    """A number as shown to the user: K/D "1.05", "67%", EPS "112", entry "+3"."""
    if value is None:
        return "—"
    if kind == "ratio":
        return f"{value:.2f}"
    if kind == "pct":
        return f"{value:.0f}%"
    if kind == "signed":  # "+3", "-2", and plain "0"
        return f"{round_eps(value):+d}" if round_eps(value) else "0"
    return f"{round_eps(value)}"


def table_value(value: Any, kind: str) -> Any:
    """A number for a table: rounded the way fmt shows it, still sortable."""
    if value is None:
        return None
    if kind == "ratio":
        return round(value, 2)
    if kind == "pct":
        return round(value, 1)
    return round_eps(value)  # whole numbers, the way the scoreboard rounds EPS


def _plural_word(word: str) -> str:
    return word + ("es" if word.endswith(("ch", "ss", "sh", "x")) else "s")


def _plural(n: int, word: str) -> str:
    return f"{n} {word if n == 1 else _plural_word(word)}"


_SINGULAR = {"kills": "kill", "deaths": "death", "assists": "assist", "clutches": "clutch", "plants": "plant",
             "aces": "ace", "3K rounds": "3K round", "4K rounds": "4K round",
             **{f"1v{n} clutches": f"1v{n} clutch" for n in CLUTCH_SIZES},
             **{f"{one} attempts": f"{one} attempt" for _, _, one, _ in _CLUTCH_WON.values()},
             **{f"{many} lost": f"{one} lost" for _, _, one, many in _CLUTCH_WON.values()},
             "defuser disables": "defuser disable", "wins": "win", "losses": "loss", "trade kills": "trade kill",
             "deaths traded": "death traded", "multikill rounds": "multikill round", "objectives": "objective",
             "entry kills": "entry kill", "entry deaths": "entry death", "rounds won": "round won",
             "rounds lost": "round lost"}


def _count(value: str, phrase: str) -> str:
    """"1 entry kill", "3 entry kills"."""
    return f"{value} {_SINGULAR.get(phrase, phrase) if value == '1' else phrase}"


# the words a sentence can start with that aren't a name: only these are capitalized
_SENTENCE_WORDS = re.compile(r"^(you|your|yours|everyone|everyone's|these|the|nobody|no one|none|your team|"
                             r"your teammates|your opponents|this|that|it|a|an|one|only|some|all)\b")


def _and(names: list[str], most: int = 3) -> str:
    """"Bank", "Bank and Border", "Bank, Border, Villa and Kafe", "Bank, Border, Villa and 3 more"."""
    if len(names) > most + 1:
        names = names[:most] + [f"{len(names) - most} more"]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _cap(text: str) -> str:
    """A sentence's first letter capitalized ("your K/D" -> "Your K/D"), unless the sentence starts with a name:
    gamertags are written exactly as they are ("bryannikolas has the best KOST", never "Bryannikolas")."""
    return text[:1].upper() + text[1:] if _SENTENCE_WORDS.match(text) else text


def _subject(q: Query, vocab: Vocab) -> tuple[str, str]:
    """(who, whose) for sentences: ("you", "your"), ("Paltry.FBRD", "Paltry.FBRD's"), ..."""
    if q.who == "me" or (q.who == "players" and q.players == [vocab.me]):
        return "you", "your"
    if q.who == "players" and len(q.players) == 1:
        name = vocab.players.get(q.players[0], q.players[0])
        return name, f"{name}'s"
    if q.who == "team":
        return q.team or "the team", f"{q.team}'s"
    return {"my_team": ("your team", "your team's"), "teammates": ("your teammates", "your teammates'"),
            "opponents": ("your opponents", "your opponents'"), "everyone": ("everyone", "everyone's"),
            "players": ("these players", "these players'")}[q.who]


def _filters_text(q: Query, *, conditions: bool = True) -> str:
    bits = []
    if q.opponents:
        bits.append("against " + " / ".join(q.opponents))
    if q.maps:
        bits.append("on " + " / ".join(q.maps))
    if q.operators:
        bits.append("as " + " / ".join(q.operators))
    if q.side:
        bits.append(f"on {q.side}")
    if q.match_type:  # "in Ranked", "in Quick Match", "in custom games"
        bits.append(f"in {q.match_type.lower()}s" if q.match_type.endswith(" game") else f"in {q.match_type}")
    if q.tag:  # "in scrims", "in game day matches", "in practice"
        bits.append({"Scrim": "in scrims", "Practice": "in practice"}.get(q.tag, f"in {q.tag.lower()} matches"))
    if q.stage:  # "in the semifinals", "in playoffs"
        bits.append(f"in {q.stage.split(': ')[-1].lower()}")
    if q.events:
        bits.append("in " + " / ".join(q.events))
    if q.won is not None:
        bits.append("in wins" if q.won else "in losses")
    if q.last_matches:
        bits.append("in the last match" if q.last_matches == 1 else f"in the last {q.last_matches} matches")
    if q.first_matches:
        bits.append(f"in the first {_plural(q.first_matches, 'match')}")
    # q.until is where the time stops (midnight after the last day): say the last day itself
    last = nice_day(_stamp(datetime.strptime(q.until, "%Y-%m-%d %H:%M:%S") - timedelta(seconds=1))) if q.until else None
    if q.since and q.until:
        first = nice_day(q.since)
        bits.append(f"on {first}" if first == last else f"from {first} to {last}")
    elif q.since:
        bits.append(f"since {nice_day(q.since)}")
    elif q.until:
        bits.append(f"through {last}")
    if conditions:
        for key, op, value in q.conditions:
            words = {">": "more than", ">=": "at least", "<": "fewer than" if METRICS[key].kind == "count"
                     else "under", "<=": "at most"}[op]
            where = "" if q.kind == "rank" and q.group == "player" else " in the match"
            bits.append(f"with {words} {value:g} {METRICS[key].phrase}{where}")
    return (" " + ", ".join(bits)) if bits else ""


def _name_rows(rows: list[dict[str, Any]], group: str | None, vocab: Vocab) -> None:
    for r in rows:
        if group == "player":
            r["name"] = vocab.players.get(r["key"], r["key"])
        elif group == "side":
            r["name"] = (r["key"] or "").capitalize()
        elif group == "match":
            r["name"] = f"{nice_time(r.get('played_at'))} · {r.get('map') or ''}".strip(" ·")
        elif group == "player_match":
            r["name"] = " · ".join(bit for bit in (vocab.players.get(r["player_key"], r["player_key"]),
                                                   nice_time(r.get("played_at")), r.get("map")) if bit)
        elif group in ("day", "week", "month"):
            r["name"] = nice_day(r["key"])
        else:
            r["name"] = r["key"]


def _table(rows: list[dict[str, Any]], group: str | None, metrics: list[str], level: str,
           extra: tuple[str, ...] = ("matches",), group_label: str | None = None
           ) -> tuple[list[str], list[dict[str, Any]], dict[str, str]]:
    extra = tuple(k for k in extra if k not in metrics)
    head = [group_label or DIMS[group].label] if group or group_label else []
    columns = head + [_label(k, level) for k in metrics] + [_label(k, level) for k in extra]
    formats = {_label(k, level): METRICS[k].kind for k in metrics + list(extra)}
    table = []
    for r in rows:
        row: dict[str, Any] = {head[0]: r["name"]} if head else {}
        for k in metrics + list(extra):
            row[_label(k, level)] = table_value(r.get(k), METRICS[k].kind)
        table.append(row)
    return columns, table, formats


def ask(question: str, db: StatsDB, now: datetime | None = None, vocab: Vocab | None = None,
        q: Query | None = None) -> Answer:
    """Answer a plain-English question from the stats database (q: the question as interpret already read it)."""
    if not question.strip():
        return Answer(False, "", "Type a question about your matches.")
    if not db.summary()["matches"]:
        return Answer(False, "", "There are no matches in your stats yet: load your replays on the Dashboard first.")
    vocab = vocab or Vocab.from_db(db)
    q = q or interpret(question, vocab, now)
    situation = _SITUATION.search(text := _norm(question))
    if q.kind == "unknown" and not situation:
        return Answer(False, "", "I didn't catch what to look up. Try one of the examples, like “my K/D over time”, "
                                 "“best map” or “top 5 players by EPS”.", notes=q.notes, query=q)
    handler = partial(_answer_situations, text=text) if situation else {
        "trend": _answer_trend, "rank": _answer_rank, "compare": _answer_compare, "matches": _answer_matches,
        "summary": _answer_summary}.get(q.kind, _answer_value)
    try:
        answer = handler(db, q, vocab)
    except (ValueError, sqlite3.Error):  # a question read in a way that can't be looked up
        return Answer(False, "", "Sorry, I couldn't work that one out. Try asking it another way.",
                      notes=q.notes, query=q)
    answer.headline = _cap(answer.headline)  # a sentence's first word, never a gamertag
    if set(q.metrics) & CLUTCH_PLAYED and (uncounted := _clutches_uncounted(db, q, vocab)):
        answer.notes.append(uncounted)
    answer.notes = q.notes + answer.notes
    answer.query = q
    return answer


def _clutches_uncounted(db: StatsDB, q: Query, vocab: Vocab) -> str | None:
    """Of the matches a question covers, those added before the clutches played were counted (data version 6),
    which its clutch win rates, attempts and clutches lost leave out: how many, and how to count them."""
    sql = _SQL(q, vocab, "round").only(_match_ids(db, q, vocab, "round"))
    n = db.query(f"SELECT COUNT(DISTINCT t.match_id) AS n FROM {sql.from_}{sql.where_sql()}"
                 f"{' AND ' if sql.where else ' WHERE '}t.clutch_attempt IS NULL", sql.params)[0]["n"]
    if not n:
        return None
    one = n == 1
    return (f"{_plural(n, 'match').capitalize()} {'was' if one else 'were'} added before clutch attempts were "
            f"counted, so {'it is' if one else 'they are'} left out of these clutch numbers: count "
            f"{'it from its replay' if one else 'them from their replays'} on Match History.")


def _not_ranked(db: StatsDB, q: Query, vocab: Vocab, ids: list[str] | None) -> str | None:
    """Why you're not in a ranking of players: nothing to rank you by (no clutch played for a clutch win rate), or
    too few matches."""
    first, level = q.metrics[0], q.level
    mine = _aggregate(db, replace(q, who="me"), vocab, [first], None, ids=ids, level=level)[0]
    if mine["matches"] and mine.get(first) is None:
        return f"You're not in this ranking: there's no {_phrase(first, level)} for you yet."
    if q.min_matches and (mine["matches"] or 0) < q.min_matches:
        return f"You're not in this ranking: it needs at least {_plural(q.min_matches, 'match')}."
    return None


def _untracked(q: Query) -> str:
    """Why an opponent's players can be missing: a match keeps only the players picked when it was added."""
    whose = f"{' or '.join(q.opponents)}'s" if q.opponents else "your opponents'"
    return (f"None of {whose} players are in your stats: a match keeps only the players "
            "picked when it's added. Pick theirs on the Dashboard to see them here.")


def _opponents_untracked(db: StatsDB, q: Query, vocab: Vocab) -> bool:
    """Whether the opponents' numbers are missing only because their players weren't picked: a named
    team's ("PSU's K/D"), or anyone's in matches you've played ("the opponents' kills on Bank")."""
    return q.who == "opponents" and (bool(q.opponents) or bool(
        _aggregate(db, replace(q, who="me"), vocab, ["matches"], None)[0]["matches"]))


def _no_matches(db: StatsDB, q: Query, vocab: Vocab, understood: str) -> Answer:
    who = _subject(q, vocab)[0]
    if _opponents_untracked(db, q, vocab):
        return Answer(False, understood, _untracked(q))
    if why := _unset(q, vocab):
        return Answer(False, understood, why)
    return Answer(False, understood, f"No matches found for {who}{_filters_text(q)}.{_nearest(db, q, vocab)}")


def _nearest(db: StatsDB, q: Query, vocab: Vocab) -> str:
    """When the matches either side of a time with none in it were, as a sentence after the one saying so:
    " Your last match before then was Nov 28; the next, Dec 9." ("" when no time was asked about.)"""
    if not (q.since or q.until):
        return ""
    sql = _SQL(replace(q, since=None, until=None, last_matches=None, first_matches=None), vocab, "match")
    where = f"{sql.where_sql()}{' AND ' if sql.where else ' WHERE '}"
    before = db.query(f"SELECT MAX(m.played_at) AS at FROM {sql.from_}{where}m.played_at < ?",
                      [*sql.params, q.since])[0]["at"] if q.since else None
    after = db.query(f"SELECT MIN(m.played_at) AS at FROM {sql.from_}{where}m.played_at >= ?",
                     [*sql.params, q.until])[0]["at"] if q.until else None
    whose = _subject(q, vocab)[1]
    if before and after:
        return f" {_cap(whose)} last match before then was {nice_day(before)}; the next, {nice_day(after)}."
    if before or after:
        return f" {_cap(whose)} {'last match before' if before else 'next match after'} then was " \
               f"{nice_day(before or after)}."
    return ""


def _unset(q: Query, vocab: Vocab) -> str | None:
    """Why there are none: "my record in scrims" before any match is set to be one."""
    missing = q.tag if q.tag and q.tag not in vocab.types else \
        q.stage if q.stage and not any(s == q.stage or s.startswith(q.stage + ": ") for s in vocab.stages) else None
    return f"No match is set to {missing} yet: set your matches on Match History or Team Analytics." if missing else None


def _answer_value(db: StatsDB, q: Query, vocab: Vocab) -> Answer:
    level = q.level
    ids = _match_ids(db, q, vocab, level)
    rows = _aggregate(db, q, vocab, q.metrics, None, ids=ids, level=level)
    who, whose = _subject(q, vocab)
    understood = f"{_cap(whose)} {', '.join(_phrase(k, level) for k in q.metrics)}{_filters_text(q)}"
    row = rows[0] if rows else {}
    if not row.get("matches"):
        return _no_matches(db, q, vocab, understood)
    row["name"] = ""
    sample = f"over {_plural(row['matches'], 'match')}" if level == "match" else \
        f"over {_plural(row['rounds'], 'round')}"
    first = q.metrics[0]
    value = fmt(table_value(row.get(first), METRICS[first].kind), METRICS[first].kind)
    if q.metrics[:3] == RECORD:
        verb = "are" if who == "you" or q.who in ("teammates", "opponents") else "is"
        headline = f"{_cap(who)} {verb} {row['wins']}–{row['losses']} " \
                   f"({fmt(row['win_rate'], 'pct')} wins) {sample}{_filters_text(q)}."
    elif first in _CLUTCH_RATES and (record := _clutch_record(q, who, row, first, sample)):
        headline = record
    elif METRICS[first].kind == "count":
        verb = "have" if who in ("you", "your teammates", "your opponents") else "has"
        if first in SAMPLE_METRICS:
            played = _plural(row[first], "match" if first == "matches" else "round")
            headline = f"{_cap(who)} {verb} played {played}{_filters_text(q)}."
        else:  # everyone's kills summed: together, not each player's
            subject = "everyone together" if q.who == "everyone" else who
            if first in _CLUTCH_COUNTS:
                done, one, many = _CLUTCH_COUNTS[first]
                said = f"{done} {value} {one if value == '1' else many}"
            else:
                said = _count(value, _phrase(first, level))
            headline = f"{_cap(subject)} {verb} {said} {sample}{_filters_text(q)}."
    else:
        headline = f"{_cap(whose)} {_phrase(first, level)} is {value} {sample}{_filters_text(q)}."
    columns, table, formats = _table([row], None, q.metrics, level,
                                     ("matches",) if level == "match" else ("rounds", "matches"))
    return Answer(True, understood, headline, columns, table, None, [], formats)


def _clutch_record(q: Query, who: str, row: dict[str, Any], rate: str, sample: str) -> str | None:
    """A clutch win rate (`rate`, its key) said with the clutches it's out of: "You have won 3 of 7 clutches (43%)
    over 120 rounds."; None when the row doesn't have those (Query's reading always asks for them with it)."""
    end, one, many = _CLUTCH_RATES[rate]
    if f"clutch_attempts{end}" not in row:
        return None
    played = row[f"clutch_attempts{end}"]
    subject = "everyone together" if q.who == "everyone" else who
    plural = who in ("you", "your teammates", "your opponents")
    if played is None:  # only matches added before the clutches played were counted: ask's note says so
        return f"No {many} are counted for {who} yet{_filters_text(q)}."
    if not played:
        return f"{_cap(subject)} {'have' if plural else 'has'}n't played a {one} yet " \
               f"{sample.replace('over', 'in', 1)}{_filters_text(q)}."
    return f"{_cap(subject)} {'have' if plural else 'has'} won {_won_of(row, rate)} " \
           f"{one if played == 1 else many} ({fmt(row.get(rate), 'pct')}) {sample}{_filters_text(q)}."


def _won_of(row: dict[str, Any], rate: str) -> str | None:
    """The clutches a row's clutch win rate (`rate`, its key) is out of: "3 of 13"; None when it has none of them."""
    end = _CLUTCH_RATES[rate][0]
    played, lost = row.get(f"clutch_attempts{end}"), row.get(f"clutches_lost{end}")
    return f"{played - lost} of {played}" if played and lost is not None else None


def _answer_team_summary(db: StatsDB, q: Query, vocab: Vocab) -> Answer:
    """How a team is doing, as a team: maps, rounds, and the situations that decide rounds."""
    level = q.level
    # the team's side of each match, within the question's filters, its last N and its per-match conditions
    sql = _SQL(q, vocab, level).only(_match_ids(db, q, vocab, level))
    ids = [r["match_id"] for r in db.query(f"SELECT DISTINCT t.match_id FROM {sql.from_}{sql.where_sql()}",
                                           sql.params)]
    understood = f"How {q.team} is doing as a team{_filters_text(q)}"
    if not ids:
        return _no_matches(db, q, vocab, understood)
    s = team_summary(db, vocab.rosters.get(q.team, []), q.team_min or 3, ids, side=q.side)
    row = {"Maps": s["maps"], "Maps won": s["maps_won"], "Maps lost": s["maps_lost"],
           "Rounds won": s["rounds_won"], "Rounds lost": s["rounds_lost"],
           "Round win %": rate(s["rounds_won"], s["rounds_won"] + s["rounds_lost"]),
           "Opening duel %": rate(s["first_blood"], s["first_blood"] + s["first_death"]),
           "Opening won: round win %": rate(s["first_blood_won"], s["first_blood"]),
           "Opening lost: round win %": rate(s["first_death_won"], s["first_death"]),
           "After a won round: win %": rate(s["after_win_won"], s["after_win"]),
           "After a lost round: win %": rate(s["after_loss_won"], s["after_loss"]),
           "First round win %": rate(s["first_rounds_won"], s["first_rounds"]),
           "Man-down rounds": s["man_down"],
           "Man-down back to even %": rate(s["man_down_even"], s["man_down"]),
           "Man-down win %": rate(s["man_down_won"], s["man_down"]),
           "Plant %": rate(s["plants"], s["attack_rounds"]),
           "Plant stopped %": rate(s["defense_rounds"] - s["enemy_plants"], s["defense_rounds"]),
           "Post-plant win %": rate(s["post_plant_won"], s["post_plant"]),
           "Retake win %": rate(s["retakes_won"], s["retakes"])}
    row = {k: table_value(v, "pct") if k.endswith("%") else v for k, v in row.items()}
    headline = (f"{q.team}{_filters_text(q)}: {_plural(s['maps'], 'map')}, {s['maps_won']}–{s['maps_lost']}; "
                f"rounds {s['rounds_won']}–{s['rounds_lost']} ({fmt(row['Round win %'], 'pct')} won); of the "
                f"{_plural(s['man_down'], 'round')} it went down 2+ players, it got back to even in "
                f"{s['man_down_even']} and won {s['man_down_won']}.")
    formats = {k: "pct" if k.endswith("%") else "count" for k in row}
    return Answer(True, understood, headline, list(row), [row], None, [], formats)


def _answer_summary(db: StatsDB, q: Query, vocab: Vocab) -> Answer:
    if q.who == "team" and q.team:  # a team's numbers are its own, never its players' added up
        answer = _answer_team_summary(db, q, vocab)
        if answer.ok and not q.maps and q.level == "match":
            maps = _aggregate(db, replace(q, kind="rank", min_matches=2, order="best", group="map", notes=[]),
                              vocab, ["win_rate"], "map", ids=_match_ids(db, q, vocab, "match"), limit=1)
            if maps and maps[0].get("win_rate") is not None:
                answer.notes.append(f"Best map: {maps[0]['key']} ({fmt(maps[0]['win_rate'], 'pct')} wins over "
                                    f"{_plural(maps[0]['matches'], 'match')}).")
        return answer
    answer = _answer_value(db, q, vocab)
    if not answer.ok:
        return answer
    row = answer.rows[0]
    who, whose = _subject(q, vocab)
    bits = []
    if "Wins" in row:
        bits.append(f"{row['Wins']}–{row['Losses']} ({fmt(row['Win %'], 'pct')} wins)")
    for label, kind in (("K/D", "ratio"), ("EPS", "eps"), ("Round win %", "pct"), ("KOST %", "pct")):
        if row.get(label) is not None:
            bits.append(f"{'KOST' if label == 'KOST %' else label} {fmt(row[label], kind)}")
    sample = f"{_plural(row['Matches'], 'match')}" if "Matches" in row else f"{_plural(row.get('Rounds', 0), 'round')}"
    answer.headline = f"{'You' if who == 'you' else who}: {sample}, {', '.join(bits)}{_filters_text(q)}."
    answer.understood = f"A summary of {whose} stats{_filters_text(q)}"
    # where they do best and what they play most, unless that's what was asked about
    if q.who in ("me", "players", "team", "my_team") and not q.maps and q.level == "match":
        maps = _aggregate(db, replace(q, kind="rank", min_matches=2, order="best", group="map", notes=[]), vocab,
                          ["win_rate"], "map", ids=_match_ids(db, q, vocab, "match"), limit=1)
        if maps and maps[0].get("win_rate") is not None:
            answer.notes.append(f"Best map: {maps[0]['key']} ({fmt(maps[0]['win_rate'], 'pct')} wins over "
                                f"{_plural(maps[0]['matches'], 'match')}).")
    if q.who in ("me", "players") and not q.operators:
        ops_q = replace(q, kind="rank", most_played=True, group="operator", notes=[])
        ops = _aggregate(db, ops_q, vocab, ["rounds"], "operator", level="round", limit=1,
                         ids=_match_ids(db, ops_q, vocab, "round"))
        if ops:
            answer.notes.append(f"Most played operator: {ops[0]['key']} ({_plural(ops[0]['rounds'], 'round')}).")
    return answer


# The situations that decide rounds: what only a team's rounds can tell (team_summary). Read from the question's
# own words, whatever else interpret makes of them: "our post-plant win rate" names a win rate, but it's the rounds
# after planting; "when we lose the opening duel" isn't "in our losses".

def _norm(text: str) -> str:
    """A question as these patterns read it: lowercase, no accents, only letters, digits and apostrophes, and a
    clutch's size as "1v2"."""
    return _one_vs(re.sub(r"\s+", " ", re.sub(r"[^0-9a-z' ]", " ", fold(text))).strip())


# a round after its opening duel: "how often do we win after the opening kill?", "when we lose the first duel"
# (not "my opening duel %": that's a player's)
_OPENING = re.compile(r"\b(after|when|once) ((we|i) )?((win|won|lose|lost|get|got|take|took|winning|losing|getting|"
                      r"taking) )?((the|an?) )?(opening|first) (kills?|duels?|picks?|blood|deaths?|fights?)\b")
# the round after a won or lost one: "do we bounce back after losing a round?", "our momentum", "after a lost round",
# "our round win rate after a loss" (a loss in a question about rounds is a round's)
_MOMENTUM = re.compile(r"\b(bounc(e|es|ed|ing) back|momentum|tilt(s|ed|ing)?|(after|when) (we |i )?(los(e|ing)|lost|"
                       r"drop(s|ped|ping)?|win(ning)?|won|tak(e|ing)|took) (a|one|the (last|previous)) rounds?|"
                       r"after (a|one) (lost|won|losing|winning) rounds?|round after (a|one) (loss|win)|"
                       r"after (a|one) round (loss|win)|rounds? (.+ )?after (a|one) (loss|win))\b")
_AFTER_WIN = re.compile(r"\b((after|when) (we |i )?(win(ning)?|won|tak(e|ing)|took)|after (a|one) (won|winning)|"
                        r"round after (a|one) win|after (a|one) (round )?win)\b")  # ...the round after a won one, first
# the map's first round: "how do we do after losing the first round?", "our first round win rate", "round 1 win %"
# (not "kills in the first round": that's a player's)
_FIRST_ROUND = re.compile(r"\b((win|won|lose|lost|winning|losing|take|took|taking|drop|dropped|dropping) (the |our )?"
                          r"((first|opening|1st) rounds?|round (1|one))|(first|opening|1st) rounds? (wins?|won|"
                          r"loss(es)?|lost|record|results?)|round (1|one) (wins?|won|loss(es)?|lost|record)|"
                          r"win(ning)? ((rate|percent\w*) )?(in|on|of|for) (the |our )?(first|opening|1st) rounds?)\b")
# ...asked as what came after it: "when we lose the opening round, do we win the map?"
_AFTER_FIRST = re.compile(r"\b(after|when|once|if) (we |i )?(win|won|winning|take|took|taking|(lose|lost|losing|drop|"
                          r"dropped|dropping)) (the |our )?((first|opening|1st) round|round (1|one))\b")
# the round situations a team's stats cover: "how often do we win after planting?", "our retake %"
# "how often do we get the first kill?", "what % of rounds do we win the opening duel": the team's opening duels
_OPENING_RATE = re.compile(r"(\bhow often|\bpercent\w*|%|\brate\b|\bshare\b).*\b(we|our team)\b.*"
                           r"\b(get|got|win|won|take|took|getting|winning|taking)( the| an?)? (first|opening) "
                           r"(kills?|blood|picks?|duels?|fights?)\b")
# "how often do we win a 4v5?", "our 5v4s": the round after the opening duel lost, or won
_NUMBERS = re.compile(r"\b(?P<down>(4|four) ?(v|vs|versus|on) ?(5|five))s?\b|"
                      r"\b(?P<up>(5|five) ?(v|vs|versus|on) ?(4|four))s?\b")
# "how do we do in overtime?", "our OT record" (not "over time": a trend)
_OVERTIME = re.compile(r"\b(overtimes?|(in|to|into) ot|ot (record|rounds?|wins?|losses|games|matches|maps|win rate))\b")
_POST_PLANT = r"post ?plants?|(after|when|once) ((we|i)( have|'ve|’ve)? )?plant(ed|ing)?"
_SITUATION = re.compile(r"\b(" + _POST_PLANT + r"|"
                        r"retakes?|retaking|after (they|the enemy|the other team) plant(ed)?|plant (rate|%|percent\w*)|"
                        r"how often (do|did) (we|i) plant|man ?down|men down|down (a|one|two|2) (players?|men|man)|"
                        r"player disadvantage|outnumbered|stop(ped)? the plant|deny the plant|"
                        r"(?<!clutch )(?<!1v\d )situations?)\b|"  # not "clutch situations", "1v2 situations"
                        + _OPENING.pattern + "|" + _MOMENTUM.pattern + "|" + _FIRST_ROUND.pattern + "|"
                        + _OPENING_RATE.pattern + "|" + _NUMBERS.pattern + "|" + _OVERTIME.pattern)


def my_team(vocab: Vocab, db: StatsDB) -> str | None:
    """The saved team the user plays on (the one with the most matches, if it's on more than one), if any."""
    mine = [t for t, ps in vocab.rosters.items() if vocab.me in ps] if vocab.me else []
    if len(mine) < 2:
        return mine[0] if mine else None
    return max(mine, key=lambda t: len(db.team_matches(vocab.rosters[t], min(3, len(vocab.rosters[t])))))


def _answer_situations(db: StatsDB, q: Query, vocab: Vocab, text: str) -> Answer:
    """How a team does in the situations that decide rounds: post-plant, retakes, man down, the opening duel,
    the round after a won or lost one, and the map's first round. The team named, else your saved team (as on
    Team Analytics), else your side of every match you're in; kept to the question's maps, opponents, side,
    dates, match type, tag, stage, events, wins or losses and last or first N matches. text: the question, as
    _norm reads it."""
    team = q.team if q.who == "team" and q.team in vocab.rosters else my_team(vocab, db)
    if team:
        players = vocab.rosters[team]
        need, who = min(q.team_min or 3, len(players)), team
        scope = replace(q, who="team", team=team, team_min=need)
    elif vocab.me:
        players, need, who, scope = [vocab.me], 1, "your side", replace(q, who="me")
    else:
        return Answer(False, "", "I need to know which player is you first: add a match you recorded.")
    # "when we lose the opening duel", "after we lose a round": the duel or the round lost, not the match
    won = None if any(p.search(text) for p in (_OPENING, _MOMENTUM, _FIRST_ROUND, _NUMBERS, _OVERTIME)) else q.won
    scope = replace(scope, players=[], operators=[], conditions=[], won=won, kind="value", group=None, notes=[])
    understood = f"How {who} does in the situations that decide rounds{_filters_text(scope)}"
    ids = None
    if _filters_text(scope):  # only the matches asked about
        sql = _SQL(scope, vocab, "match").only(_match_ids(db, scope, vocab, "match"))
        ids = [r["match_id"] for r in db.query(f"SELECT DISTINCT t.match_id FROM {sql.from_}{sql.where_sql()}",
                                               sql.params)]
    where = _filters_text(replace(scope, last_matches=None, first_matches=None))
    s = team_summary(db, players, need, ids, side=scope.side)
    if not s["rounds"]:
        return Answer(False, understood, f"{_cap(who)} has no rounds with the details this needs{where} yet.")

    def pct(part: int, whole: int) -> str:
        return f"{fmt(rate(part, whole), 'pct')} ({part} of {whole})" if whole else "— (no rounds yet)"

    openings = s["first_blood"] + s["first_death"]
    after = {"lost": pct(s["after_loss_won"], s["after_loss"]), "won": pct(s["after_win_won"], s["after_win"])}
    first, then = ("won", "lost") if _AFTER_WIN.search(text) else ("lost", "won")
    after_first = {"winning": pct(s["first_won_maps_won"], s["first_rounds_won"]),
                   "losing": pct(s["first_lost_maps_won"], s["first_rounds"] - s["first_rounds_won"])}
    first_rate = f"{who} won the first round on {pct(s['first_rounds_won'], s['first_rounds'])} of maps"
    if not s["first_rounds"]:
        first_line = f"{who} has no first rounds counted yet."
    elif asked := _AFTER_FIRST.search(text):  # what came after the first round asked about, then how often it's won
        lead, other = ("losing", "winning") if asked.group(4) else ("winning", "losing")
        first_line = (f"After {lead} the first round, {who} won {after_first[lead]} of those maps; after {other} it, "
                      f"{after_first[other]}. {_cap(first_rate)}.")
    else:
        first_line = (f"{first_rate}. After winning it, {who} won {after_first['winning']} of those maps; after "
                      f"losing it, {after_first['losing']}.")
    lines = {
        "plant": f"On attack, {who} planted in {pct(s['plants'], s['attack_rounds'])} of rounds.",
        "post": f"After planting, {who} won {pct(s['post_plant_won'], s['post_plant'])}.",
        "stop": f"On defense, {who} stopped the plant in "
                f"{pct(s['defense_rounds'] - s['enemy_plants'], s['defense_rounds'])} of rounds.",
        "retake": f"After the other team planted, {who} won {pct(s['retakes_won'], s['retakes'])} (retakes).",
        "down": f"Down 2+ players, {who} got back to even in {pct(s['man_down_even'], s['man_down'])} and won "
                f"{pct(s['man_down_won'], s['man_down'])}.",
        "opening": f"{who} won the opening duel in {pct(s['first_blood'], openings)} of rounds and went on to win "
                   f"{pct(s['first_blood_won'], s['first_blood'])} of those; after losing it, {who} won "
                   f"{pct(s['first_death_won'], s['first_death'])}." if openings else
                   f"{who} has no opening duels counted yet.",
        "numbers": (f"Down 4v5 after losing the opening duel, {who} won {pct(s['first_death_won'], s['first_death'])}; "
                    f"up 5v4 after winning it, {pct(s['first_blood_won'], s['first_blood'])}." if openings else
                    f"{who} has no opening duels counted yet."),
        "overtime": (f"{who} went to overtime on {pct(s['overtime_maps'], s['maps_with_regulation'])} of maps and "
                     f"won {pct(s['overtime_maps_won'], s['overtime_maps'])} of them, and "
                     f"{pct(s['overtime_rounds_won'], s['overtime_rounds'])} of the overtime rounds."
                     if s["overtime_maps"] else
                     f"{who} hasn't gone to overtime in {_plural(s['maps_with_regulation'], 'map')} yet."
                     if s["maps_with_regulation"] else f"{who} has no maps with overtime counted yet."),
        "momentum": f"After a {first} round, {who} won the next {after[first]}; after a {then} round, {after[then]}.",
        "first": first_line,
    }
    if re.search(r"\bretak|after (they|the enemy|the other team) plant", text):
        order = ["retake", "stop"]
    elif re.search(r"\b(" + _POST_PLANT + ")", text):
        order = ["post", "plant"]
    elif re.search(r"\bplant (rate|%|percent)|how often (do|did) (we|i) plant", text):
        order = ["plant", "post"]
    elif re.search(r"\bstop(ped)? the plant|deny the plant", text):
        order = ["stop", "retake"]
    elif re.search(r"\b(man ?down|men down|down (a|one|two|2)|disadvantage|outnumbered)", text):
        order = ["down"]
    elif _FIRST_ROUND.search(text):
        order = ["first"]
    elif _OVERTIME.search(text):
        order = ["overtime"]
    elif numbers := _NUMBERS.search(text):
        order = ["numbers"]
        if numbers["up"] and openings:  # "our 5v4s": those first
            lines["numbers"] = (f"Up 5v4 after winning the opening duel, {who} won "
                                f"{pct(s['first_blood_won'], s['first_blood'])}; down 4v5 after losing it, "
                                f"{pct(s['first_death_won'], s['first_death'])}.")
    elif _OPENING.search(text) or _OPENING_RATE.search(text):
        order = ["opening"]
    elif _MOMENTUM.search(text):
        order = ["momentum"]
    else:  # the opening duel too once there are any (none in the matches added before they were counted)
        order = ["plant", "post", "stop", "retake", "down"] + (["opening"] if openings else []) + ["momentum"]
    notes = [] if team else ["Save your team on Team Analytics to count just its matches."]
    if q.operators:
        notes.append(f"These are all of {who}'s rounds: a situation is the whole team's, not one operator's.")
    if "overtime" in order and s["maps_without_regulation"]:
        older = s["maps_without_regulation"]
        notes.append(f"{_plural(older, 'match')} here {'was' if older == 1 else 'were'} added before overtime was "
                     f"counted: count {'it' if older == 1 else 'them'} in one click on Match History.")
    if {"opening", "numbers"} & set(order) and s["maps_without_openings"]:
        older = s["maps_without_openings"]
        notes.append(f"{_plural(older, 'match')} here {'was' if older == 1 else 'were'} added before opening duels "
                     f"were counted: count {'its' if older == 1 else 'theirs'} in one click on Team Analytics.")
    head = ""
    if ids is not None:
        whose = "your" if vocab.me in players else f"{team}'s"
        span = f"{whose} last {_plural(q.last_matches, 'match')}" if q.last_matches else \
            f"{whose} first {_plural(q.first_matches, 'match')}" if q.first_matches else _plural(s["maps"], "match")
        head = f"Over {span}{where}: "
    return Answer(True, understood, head + " ".join(_cap(lines[k]) for k in order), ["Situation", "%", "Rounds"],
                  situation_table(s), None, notes, {"%": "pct"})


def _answer_rank(db: StatsDB, q: Query, vocab: Vocab) -> Answer:
    level = q.level
    ids = _match_ids(db, q, vocab, level)
    rows = _aggregate(db, q, vocab, q.metrics, q.group, ids=ids, level=level)
    relaxed = False
    if not rows and (q.min_matches or q.min_rounds):
        rows = _aggregate(db, q, vocab, q.metrics, q.group, ids=ids, level=level, minimums=False)
        relaxed = bool(rows)
    _name_rows(rows, q.group, vocab)
    shown = rows[:q.limit] if q.limit else rows
    first = q.metrics[0]
    dim = DIMS[q.group]
    who, whose = _subject(q, vocab)
    among = {"teammates": " among your teammates", "opponents": " among your opponents", "team": f" on {q.team}",
             "my_team": " on your team"}.get(q.who, "") if q.group in ("player", "player_match") else f" for {who}"
    word = {"best": "best", "worst": "worst", "high": "most", "low": "least"}.get(q.order or "", "best")
    if METRICS[first].kind == "count" and word in ("best", "worst"):  # "the most kills", "the fewest deaths"
        word = "most" if (word == "best") == METRICS[first].higher_is_better else "fewest"
    elif METRICS[first].kind != "count" and word in ("most", "least") and q.group not in ("player", "player_match"):
        # "where do we win the most?": your best map by win rate (a map isn't "highest")
        word = "best" if (word == "most") == METRICS[first].higher_is_better else "worst"
    elif METRICS[first].kind != "count" and word in ("most", "least"):
        word = "highest" if word == "most" else "lowest"
    ranked_by = "most played" if q.most_played else f"{word} {_phrase(first, level)}"
    understood = f"{dim.nouns.capitalize()} ranked by {ranked_by}{among}{_filters_text(q)}"
    if q.group == "result":
        understood = f"{_cap(_phrase(first, level))} in wins beside losses{among}{_filters_text(q)}"
    if q.group in ("match", "player_match"):
        understood = f"Single matches ranked by {ranked_by}{among}{_filters_text(q)}"
    if q.by_result:
        understood += ", in wins beside losses"
    if relaxed:
        notes = ["Nothing had enough matches for a fair ranking, so everything is shown."]
    else:
        notes = []
        if q.min_matches and q.group not in ("match", "player_match"):
            understood += f" (at least {_plural(q.min_matches, 'match')})"
        if q.min_rounds and level == "round":
            understood += f" (at least {q.min_rounds} rounds)"
    if not shown:
        if q.group == "player" and _opponents_untracked(db, q, vocab):
            return Answer(False, understood, _untracked(q), notes=notes)
        if why := _unset(q, vocab):
            return Answer(False, understood, why, notes=notes)
        return Answer(False, understood, f"No {dim.nouns} found{among}{_filters_text(q)}.{_nearest(db, q, vocab)}",
                      notes=notes)
    top = shown[0]
    kind = METRICS[first].kind
    if kind == "count" and METRICS[first].higher_is_better and not q.most_played and q.order != "low" \
            and not any(r.get(first) for r in shown):  # "most clutches": nobody has any
        nobody = "nobody" if q.group in ("player", "player_match") else f"no {dim.noun}"
        columns, table, formats = _table(shown, q.group, q.metrics, level, ())
        return Answer(True, understood, f"{_cap(nobody)} has any {_phrase(first, level)} yet{among}{_filters_text(q)}.",
                      columns, table, None, notes, formats)
    value = fmt(table_value(top.get(first), kind), kind)
    sample = _plural(top["matches"], "match") if level == "match" else _plural(top["rounds"], "round")
    if first in _CLUTCH_RATES and (won := _won_of(top, first)):  # "23% (3 of 13 won)"
        sample = f"{won} won"
    # level with the leader as shown ("1" and "1", "61%" and "61%"): a tie, you first if you're in it
    tied = [r for r in rows if fmt(table_value(r.get(first), kind), kind) == value]
    tied.sort(key=lambda r: r.get("key") != vocab.me)
    if q.group in ("match", "player_match"):  # "Your most kills in a match: 11 (Sep 23, 9:30 PM · Villa)."
        where = top["name"]
        if q.group == "match":
            headline = f"{_cap(whose)} {word} {_phrase(first, level)} in a match: {value} ({where})."
        else:
            name = "You" if top["player_key"] == vocab.me else vocab.players.get(top["player_key"], "")
            where = where.split(" · ", 1)[1] if " · " in where else where
            headline = f"{name} had the {word} {_phrase(first, level)} in a match{among}: {value} ({where})."
    elif q.group == "player":
        name = "You" if top["key"] == vocab.me else top["name"]
        verb = "have" if name == "You" else "has"
        if q.most_played:
            unit = "rounds" if first == "rounds" else "matches"  # "who plays Twitch?" counts rounds on Twitch
            headline = f"{name} played the most {unit}{_filters_text(q)}{among}: {top[unit]}."
        else:
            # everyone ranked and an opponent on top: say so, and who leads your side
            mine: set[str] = set()
            if q.who == "everyone" and vocab.me and any(r["key"] != vocab.me for r in tied):
                mine = {r["player_key"] for r in db.query(
                    "SELECT DISTINCT t.player_key FROM match_players t JOIN match_players s "
                    "ON s.match_id = t.match_id AND s.player_key = ? AND s.team = t.team", [vocab.me])}
            ours = next((r for r in rows if r["key"] in mine), None)
            names = [("You" if r["key"] == vocab.me else r["name"]) + (" (an opponent)" if ours and r["key"] not in mine
                                                                       else "") for r in tied]
            what = f"the {word} {_phrase(first, level)}{_filters_text(q)}{among}"
            headline = f"{_and(names)} share {what}: {value} each." if len(tied) > 1 else \
                f"{names[0]} {verb} {what}: {value} ({sample})."
            if ours and not any(r["key"] in mine for r in tied):
                who_ours = "you" if ours["key"] == vocab.me else ours["name"]
                headline += f" On your side: {who_ours} ({fmt(table_value(ours.get(first), kind), kind)})."
        if q.highlight_me and vocab.me:
            # your place as shown: level with the one above you is the same place
            shown_as = {r["key"]: fmt(table_value(r.get(first), kind), kind) for r in rows}
            place = next((i for i, r in enumerate(rows, 1) if vocab.me in shown_as
                          and shown_as[r["key"]] == shown_as[vocab.me]), None)
            if place is None and (why := _not_ranked(db, q, vocab, ids)):
                notes.append(why)
            elif place and place > 1:  # at #1 the headline already says so
                headline += f" You're #{place} of {len(rows)}."
    elif q.group == "result":  # "Your K/D: 1.46 in wins and 0.81 in losses."
        by = {r["key"]: fmt(table_value(r.get(first), kind), kind) for r in rows}
        results = (("Won", "wins"), ("Lost", "losses"))
        said = " and ".join(f"{by[name]} in {word}" for name, word in results if name in by)
        none = next((f"; no {word} yet" for name, word in results if name not in by), "")
        headline = f"{_cap(whose)} {_phrase(first, level)}: {said}{none}{_filters_text(q)}."
    else:
        what = dim.noun
        # "the week of Sep 7", "the weeks of Aug 31 and Sep 7": a week goes by its Monday
        listed = _and([r["name"] for r in tied])
        if q.group == "week":
            listed = f"the week{'s' if len(tied) > 1 else ''} of {listed}"
        if q.most_played:
            played = _plural(top[first], {"matches": "match", "rounds": "round"}[first]) \
                if first in SAMPLE_METRICS else f"{value} {_phrase(first, level)}"  # "1 match", not "1 matches"
            headline = f"{_cap(whose)} most played {what} is {top['name']}: {played}."
        else:
            # "Your best map by K/D is Bank", "Your map with the most kills is Border"
            if q.group == "opponent":  # the opponent you win least against is the hardest, not the "worst"
                word = {"best": "easiest", "worst": "hardest"}.get(word, word)
            what = dim.nouns if len(tied) > 1 else what  # "your best maps by win rate are Bank and Border"
            what += f" on {q.side}" if q.side else ""  # "your best map on attack"
            by = f"{word} {what} by {_phrase(first, level)}" if word not in ("most", "fewest", "least") else \
                f"{what} with the {word} {_phrase(first, level)}"
            headline = f"{_cap(whose)} {by} are {listed}: {value} each." if len(tied) > 1 \
                else f"{_cap(whose)} {by} is {listed}: {value} ({sample})."
            if len(rows) == 1:  # nothing to rank it against: no "hardest" opponent at a 100% win rate
                plain = dim.noun + (f" on {q.side}" if q.side else "")
                headline = (f"Only one {plain} so far: {listed}, {_phrase(first, level)} {value} ({sample}). "
                            f"Play more to compare.")
    if q.group in ("match", "player_match"):
        extra: tuple[str, ...] = ()  # each row is one match
    else:
        extra = ("matches",) if level == "match" else ("rounds", "matches")
    columns, table, formats = _table(shown, q.group, q.metrics, level, extra)
    if q.by_result:
        headline += " " + _in_wins_and_losses(db, q, vocab, ids, shown, (columns, table, formats),
                                              minimums=not relaxed)
    chart = {"kind": "bar", "x": dim.label, "y": _label(first, level)} if len(table) > 1 else None
    return Answer(True, understood, headline, columns, table, chart, notes, formats)


def _in_wins_and_losses(db: StatsDB, q: Query, vocab: Vocab, ids: list[str] | None, shown: list[dict[str, Any]],
                        shape: tuple[list[str], list[dict[str, Any]], dict[str, str]], *, minimums: bool) -> str:
    """A ranking's first stat in wins and in losses, as two columns beside it (added to its table's columns,
    rows and formats, in place); who or what leads each, as a sentence ("In wins: Sacri (1.60); in losses: you
    (0.95)."). minimums: each needs the matches or rounds the ranking does, in wins or losses alone."""
    columns, table, formats = shape
    first, level = q.metrics[0], q.level
    kind, label = METRICS[first].kind, _label(first, level)
    at, said = columns.index(label) + 1, []
    for won, word in ((1, "wins"), (0, "losses")):
        # each row's own numbers in those matches (a total it was kept for, "more than 50 kills", is all of them)
        by = {r["key"]: r.get(first) for r in _aggregate(db, replace(q, won=won, conditions=[]), vocab, [first],
                                                         q.group, ids=ids, level=level, minimums=minimums)}
        column = f"{label} in {word}"
        columns.insert(at, column)
        at += 1
        formats[column] = kind
        for r, row in zip(shown, table):
            row[column] = table_value(by.get(r["key"]), kind)
        if ranked := [r for r in shown if by.get(r["key"]) is not None]:
            top = (max if _descending(q, first) else min)(ranked, key=lambda r: by[r["key"]])
            name = "you" if q.group == "player" and top["key"] == vocab.me else top["name"]
            said.append(f"in {word}: {name} ({fmt(table_value(by[top['key']], kind), kind)})")
        else:
            said.append(f"in {word}: not enough yet")
    text = "; ".join(said)
    return text[0].upper() + text[1:] + "."


def _answer_trend(db: StatsDB, q: Query, vocab: Vocab) -> Answer:
    level = q.level
    ids = _match_ids(db, q, vocab, level)
    rows = _aggregate(db, q, vocab, q.metrics, q.group, ids=ids, level=level)
    _name_rows(rows, q.group, vocab)
    first = q.metrics[0]
    who, whose = _subject(q, vocab)
    unit = {"match": "match", "day": "day", "week": "week", "month": "month"}[q.group]
    understood = f"{_cap(whose)} {', '.join(_phrase(k, level) for k in q.metrics)} per {unit}{_filters_text(q)}"
    if not rows:
        return _no_matches(db, q, vocab, understood)
    columns, table, formats = _table(rows, q.group, q.metrics, level, () if q.group == "match" else ("matches",))
    chart = {"kind": "line", "x": DIMS[q.group].label, "y": _label(first, level)}
    kind = METRICS[first].kind
    overall = _aggregate(db, q, vocab, [first], None, ids=ids, level=level)[0].get(first)
    if len(rows) < 4:
        headline = f"Only {_plural(len(rows), unit)} so far, too few for a trend: {whose} " \
                   f"{_phrase(first, level)} is {fmt(table_value(overall, kind), kind)}."
        return Answer(True, understood, headline, columns, table, chart, [], formats)
    # the earlier half against the later half, each from its own totals (not an average of averages)
    half = len(rows) // 2
    if q.group == "match":
        early_ids, late_ids = [r["key"] for r in rows[:half]], [r["key"] for r in rows[-half:]]
    else:
        early_ids = _period_ids(db, q, vocab, level, ids, rows[:half])
        late_ids = _period_ids(db, q, vocab, level, ids, rows[-half:])
    early = _aggregate(db, q, vocab, [first], None, ids=early_ids, level=level)[0].get(first)
    late = _aggregate(db, q, vocab, [first], None, ids=late_ids, level=level)[0].get(first)
    headline = f"{_cap(whose)} {_phrase(first, level)} went from {fmt(table_value(early, kind), kind)} to " \
               f"{fmt(table_value(late, kind), kind)}: {_direction(early, late, METRICS[first])}."
    notes = [f"That's the first {_plural(half, unit)} against the last {half}. Overall: "
             f"{fmt(table_value(overall, kind), kind)}."]
    return Answer(True, understood, headline, columns, table, chart, notes, formats)


def _period_ids(db: StatsDB, q: Query, vocab: Vocab, level: str, ids: list[str] | None,
                periods: list[dict[str, Any]]) -> list[str]:
    """The match ids in some days/weeks/months of a trend."""
    sql = _SQL(q, vocab, level).only(ids)
    keys = [p["key"] for p in periods]
    rows = db.query(f"SELECT DISTINCT t.match_id FROM {sql.from_}{sql.where_sql()}"
                    f"{' AND ' if sql.where else ' WHERE '}{DIMS[q.group].sql} IN ({', '.join('?' * len(keys))})",
                    sql.params + keys)
    return [r["match_id"] for r in rows]


def _direction(early: float | None, late: float | None, metric: Metric) -> str:
    if early is None or late is None:
        return "not enough data to tell"
    change = (late - early) / abs(early) if early else (1.0 if late else 0.0)
    if abs(change) < 0.05:
        return "holding steady"
    return "improving" if (change > 0) == metric.higher_is_better else "slipping"


def _answer_compare(db: StatsDB, q: Query, vocab: Vocab) -> Answer:
    level = q.level
    if q.compare in ("team", "period"):
        rows = []
        runs = [(team, replace(q, who="team", team=team, notes=[])) for team in q.teams] if q.compare == "team" else \
            [(label, replace(q, since=since, until=until, periods=[], notes=[])) for label, since, until in q.periods]
        for name, sub in runs:
            got = _aggregate(db, sub, vocab, q.metrics, None, ids=_match_ids(db, sub, vocab, level), level=level)
            rows.append(dict(got[0] if got else {}, key=name, name=name))
        label = "Team" if q.compare == "team" else "Period"
        if q.compare == "period":
            return _answer_periods(q, vocab, rows, level)
        rows = [r for r in rows if r.get("matches")]
    else:
        rows = _aggregate(db, q, vocab, q.metrics, q.group, ids=_match_ids(db, q, vocab, level), level=level,
                          minimums=False)
        if q.compare == "match_type":
            rows = [r for r in rows if r["key"] in q.match_types]
        _name_rows(rows, q.group, vocab)
        label = DIMS[q.group].label
    things = DIMS[q.group].nouns if q.group and q.compare not in ("team", "period") else f"{label.lower()}s"
    understood = f"{things.capitalize()} side by side{_filters_text(q)}"
    if len(rows) < 2:
        have = ", ".join(r["name"] for r in rows) or "none of them"
        return Answer(False, understood, f"I need two with matches to compare; only {have} had any.")
    first = next((k for k in q.metrics if k not in SAMPLE_METRICS | {"wins", "losses"}), q.metrics[0])
    metric = METRICS[first]
    ranked = sorted(rows, key=lambda r: (r.get(first) is None,
                                         -(r.get(first) or 0) if metric.higher_is_better else (r.get(first) or 0)))
    lead, other = ranked[0], ranked[1]
    a, b = (fmt(table_value(r.get(first), metric.kind), metric.kind) for r in (lead, other))
    if a == b and len(rows) == 2:  # the same as shown: nobody's ahead
        names = [("you" if r.get("key") == vocab.me else r["name"]) for r in (lead, other)]
        headline = f"{_cap(names[0])} and {names[1]} are level on {_phrase(first, level)}: {a} each."
    elif q.compare == "opponent":  # your numbers against each, not theirs: "you do better against Metro Tech"
        who = _subject(q, vocab)[0]
        verb = "do" if who in ("you", "your teammates", "your opponents", "these players") else "does"
        headline = (f"{_cap(who)} {verb} better against {lead['name']} by {_phrase(first, level)}: {a} vs {b} "
                    f"(against {other['name']}).")
    elif q.compare in ("side", "match_type"):
        better = "stronger side" if q.compare == "side" else "better match type"
        headline = f"{lead['name']} is {_subject(q, vocab)[1]} {better} by {_phrase(first, level)}: {a} vs {b}."
    else:
        name = "You" if lead.get("key") == vocab.me else lead["name"]
        if metric.kind == "count":
            ahead = "more" if metric.higher_is_better else "fewer"
        else:
            ahead = "the higher" if metric.higher_is_better else "the lower"
        headline = f"{name} {'have' if name == 'You' else 'has'} {ahead} {_phrase(first, level)}: {a} vs {b}" \
                   f" ({other['name'] if other.get('key') != vocab.me else 'you'})."
    extra = ("matches",) if level == "match" else ("rounds",)
    columns, table, formats = _table(rows, q.group if q.compare != "team" else None, q.metrics, level, extra,
                                     group_label=label)
    return Answer(True, understood, headline, columns, table, None, [], formats)


def _answer_periods(q: Query, vocab: Vocab, rows: list[dict[str, Any]], level: str) -> Answer:
    """"This week vs last week": the same numbers for each period, in the order asked."""
    who, whose = _subject(q, vocab)
    understood = f"{_cap(whose)} stats, {' vs '.join(r['name'] for r in rows)}{_filters_text(q)}"
    played = [r for r in rows if r.get("matches")]
    if not played:
        return Answer(False, understood, f"No matches found for {who} in {' or '.join(r['name'] for r in rows)}.")
    first = q.metrics[0]
    kind = METRICS[first].kind
    parts = [f"{fmt(table_value(r.get(first), kind), kind) if r.get('matches') else 'no matches'} {r['name']}" for r in rows]
    headline = f"{_cap(whose)} {_phrase(first, level)}: {' vs '.join(parts)}."
    if len(played) == len(rows) == 2 and all(r.get(first) is not None for r in rows):
        starts = {label: since for label, since, _ in q.periods}
        early, late = sorted(rows, key=lambda r: starts[r["name"]])  # whichever order they were asked in
        change = {"improving": "better than", "slipping": "worse than", "holding steady": "about the same as"}[
            _direction(early[first], late[first], METRICS[first])]
        headline += f" {_cap(late['name'])} is {change} {early['name']}."
    for r in rows:
        r["name"] = _cap(r["name"])
    columns, table, formats = _table(rows, None, q.metrics, level, ("matches",), group_label="Period")
    return Answer(True, understood, headline, columns, table, None, [], formats)


def _answer_matches(db: StatsDB, q: Query, vocab: Vocab) -> Answer:
    sql = _SQL(q, vocab, "match").only(_match_ids(db, replace(q, last_matches=None, first_matches=None,
                                                                   notes=[]), vocab, "match"))
    cols = {k: _metric_sql(k, "match") for k in ("kills", "deaths", "kd", "eps")}
    text = ("SELECT t.match_id, MAX(m.played_at) AS played_at, MAX(m.map) AS map, MAX(m.match_type) AS match_type,"
            " MAX(m.score0) AS score0, MAX(m.score1) AS score1, MAX(t.team) AS team, MAX(t.won) AS won, "
            f" MAX({DIMS['opponent'].sql}) AS opponent, "
            + ", ".join(f"{s} AS {k}" for k, s in cols.items())
            + f" FROM {sql.from_}{sql.where_sql()} GROUP BY t.match_id"
            f" ORDER BY MAX(m.played_at) {'ASC' if q.first_matches else 'DESC'} LIMIT ?")
    rows = db.query(text, sql.params + [q.limit or 10])
    who, whose = _subject(q, vocab)
    # "your last 3 matches", not "your matches in the last 3 matches"
    edge = "first" if q.first_matches else "last" if q.last_matches else None
    filters = _filters_text(replace(q, last_matches=None, first_matches=None))
    asked = f"{edge} {_plural(q.first_matches or q.last_matches, 'match')}" if edge else "matches"
    understood = f"{_cap(whose)} {asked}{filters}, {'oldest' if q.first_matches else 'newest'} first"
    if not rows:
        return _no_matches(db, q, vocab, understood)
    table = []
    named = any(named_team(r["opponent"]) for r in rows)  # Ranked's ENEMY TEAM every time: no column
    for r in rows:
        own, other = (r["score0"], r["score1"]) if r["team"] == 0 else (r["score1"], r["score0"])
        table.append({"When": nice_time(r["played_at"]), "Map": r["map"], "Type": r["match_type"],
                      **({"Opponent": r["opponent"] if named_team(r["opponent"]) else ""} if named else {}),
                      "Result": {1: "Win", 0: "Loss"}.get(r["won"], "Draw"), "Score": f"{own}–{other}",
                      "Kills": r["kills"], "Deaths": r["deaths"], "K/D": table_value(r["kd"], "ratio"),
                      "EPS": table_value(r["eps"], "eps")})
    wins = sum(t["Result"] == "Win" for t in table)
    losses = sum(t["Result"] == "Loss" for t in table)
    if edge and len(table) == 1:
        only = table[0]
        result = {"Win": "a win", "Loss": "a loss"}.get(only["Result"], "a draw")
        against = f" against {only['Opponent']}" if only.get("Opponent") else ""
        headline = f"{_cap(whose)} {edge} match{filters}: {result} on {only['Map']}{against}, {only['Score']}."
    elif edge:
        headline = f"{_cap(whose)} {edge} {len(table)} matches{filters}: {wins} won, {losses} lost."
    elif q.won is not None and not edge:  # "show my losses": "Your 2 losses on Villa, newest first."
        rest = _filters_text(replace(q, won=None))
        order = ", newest first" if len(table) > 1 else ""
        headline = f"{_cap(whose)} {_plural(len(table), 'win' if q.won else 'loss')}{rest}{order}."
    else:
        headline = f"{_plural(len(table), 'match').capitalize()}{filters}: {wins} won, {losses} lost."
    return Answer(True, understood, headline, list(table[0]), table, None, [],
                  {"Kills": "count", "Deaths": "count", "K/D": "ratio", "EPS": "eps"})


TEAM_PLAYER_METRICS = ["eps", "kills", "deaths", "assists", "entry_kills", "entry_deaths", "kost", "kpr", "hs", "survival",
                       "clutches", "multikills", "objectives", "traded", "trade_kills"]


def team_sides(keys: list[str], min_players: int = 3, match_ids: list[str] | None = None) -> tuple[str, list]:
    """The SQL (and its parameters) for a team's side in each of its matches: (match_id, team) where
    at least min_players of the player keys `keys` were on one side, the side with the most of them.
    match_ids limits it to those matches. Build a team and the map pool both count matches this way."""
    only = f" AND match_id IN ({', '.join('?' * len(match_ids))})" if match_ids is not None else ""
    sql = (f"SELECT match_id, team FROM (SELECT match_id, team, COUNT(*) AS n, ROW_NUMBER() OVER (PARTITION BY "
           f"match_id ORDER BY COUNT(*) DESC, team) AS pick FROM match_players WHERE player_key IN "
           f"({', '.join('?' * len(keys))}){only} GROUP BY match_id, team) WHERE pick = 1 AND n >= ?")
    return sql, keys + list(match_ids or []) + [max(1, min(min_players, len(keys)))]


def team_summary(db: StatsDB, players: list[str], min_players: int = 3, match_ids: list[str] | None = None,
                 side: str | None = None) -> dict[str, Any]:
    """A team's stats as a team, never added up from its players: the maps it played (at least
    min_players of `players` on one side, the side with the most of them) and its record, and from
    those maps' rounds, each counted once for the whole team:
    - rounds won and lost;
    - the opening duel (the round's first death): rounds where the other team lost the first player
      (first_blood) and where this team did (first_death), and how many of each it won;
    - momentum: the rounds right after one it won (after_win) and right after one it lost
      (after_loss) on the same map, and how many of each it won;
    - man down: rounds where it was two or more players down at some point, and of those, how many
      it brought back to even numbers (won or not) and how many it won;
    - on attack, how often it planted the defuser, and won once it was down (post-plant);
    - on defense, how often it stopped the plant, and won once the defuser was down (retake);
    - the map's first round: how many it played (first_rounds: maps whose replay has every round the score
      counts, so its first round is the map's) and won, and the maps it won after winning it and after losing it;
    - overtime: of the maps whose replay says how many rounds come before it (maps_with_regulation), those that
      went to it (overtime_maps) and were won, and the rounds after the regulation ones (the last rounds played,
      so a replay that started late counts them too) and how many it won.
    match_ids limits it to those matches; side to attack or defense rounds. maps_without_openings
    counts the maps added before opening duels were (data version 5): their rounds have none; and
    maps_without_regulation those added before their rounds before overtime were (7)."""
    keys = db.keys_of(players)
    empty = dict.fromkeys(("maps", "maps_won", "maps_lost", "rounds", "rounds_won", "rounds_lost", "first_blood",
                           "first_blood_won", "first_death", "first_death_won", "after_win", "after_win_won",
                           "after_loss", "after_loss_won", "man_down", "man_down_even",
                           "man_down_won", "attack_rounds", "plants", "post_plant", "post_plant_won", "defense_rounds",
                           "enemy_plants", "retakes", "retakes_won", "first_rounds", "first_rounds_won",
                           "first_won_maps_won", "first_lost_maps_won", "maps_without_rounds",
                           "maps_without_openings", "maps_with_regulation", "maps_without_regulation",
                           "overtime_maps", "overtime_maps_won", "overtime_rounds", "overtime_rounds_won"), 0)
    if not keys or match_ids == []:
        return empty
    sides, params = team_sides(keys, min_players, match_ids)
    # the map's first round: a replay that starts late (its first round missing) has every round but that one
    first = "r.round = 1 AND r.won IS NOT NULL AND m.rounds = m.score0 + m.score1"
    map_won = "(CASE WHEN s.team = 0 THEN m.score0 > m.score1 ELSE m.score1 > m.score0 END)"
    # a map that went past its regulation rounds, and its rounds after them: the last ones played (the score counts
    # them all, a replay that started late too)
    overtime = "m.regulation > 0 AND m.score0 + m.score1 > m.regulation"
    in_overtime = f"{overtime} AND r.round > m.rounds - (m.score0 + m.score1 - m.regulation)"
    maps = db.query(
        f"WITH sides AS ({sides}) SELECT COUNT(*) AS maps,"
        " SUM(CASE WHEN s.team = 0 THEN m.score0 > m.score1 ELSE m.score1 > m.score0 END) AS maps_won,"
        " SUM(CASE WHEN s.team = 0 THEN m.score0 < m.score1 ELSE m.score1 < m.score0 END) AS maps_lost,"
        " SUM(NOT EXISTS (SELECT 1 FROM team_rounds r WHERE r.match_id = s.match_id)) AS maps_without_rounds,"
        " SUM(EXISTS (SELECT 1 FROM team_rounds r WHERE r.match_id = s.match_id) AND NOT EXISTS (SELECT 1 FROM"
        " team_rounds r WHERE r.match_id = s.match_id AND r.opening IS NOT NULL)) AS maps_without_openings,"
        " SUM(m.regulation > 0) AS maps_with_regulation, SUM(m.regulation IS NULL) AS maps_without_regulation,"
        f" SUM({overtime}) AS overtime_maps, SUM({overtime} AND {map_won}) AS overtime_maps_won"
        " FROM sides s JOIN matches m ON m.match_id = s.match_id", params)[0]
    rounds = db.query(
        f"WITH sides AS ({sides}) SELECT COUNT(*) AS rounds, SUM(r.won = 1) AS rounds_won,"
        " SUM(r.won = 0) AS rounds_lost,"
        " SUM(r.opening = 1 AND r.won IS NOT NULL) AS first_blood, SUM(r.opening = 1 AND r.won = 1) AS first_blood_won,"
        " SUM(r.opening = 0 AND r.won IS NOT NULL) AS first_death, SUM(r.opening = 0 AND r.won = 1) AS first_death_won,"
        " SUM(p.won = 1 AND r.won IS NOT NULL) AS after_win, SUM(p.won = 1 AND r.won = 1) AS after_win_won,"
        " SUM(p.won = 0 AND r.won IS NOT NULL) AS after_loss, SUM(p.won = 0 AND r.won = 1) AS after_loss_won,"
        " SUM(r.man_down AND r.won IS NOT NULL) AS man_down, SUM(r.man_down AND r.won = 1) AS man_down_won,"
        " SUM(r.man_down AND r.back_to_even AND r.won IS NOT NULL) AS man_down_even,"
        " SUM(r.side = 'attack') AS attack_rounds, SUM(r.side = 'attack' AND r.planted) AS plants,"
        " SUM(r.side = 'attack' AND r.planted AND r.won IS NOT NULL) AS post_plant,"
        " SUM(r.side = 'attack' AND r.planted AND r.won = 1) AS post_plant_won,"
        " SUM(r.side = 'defense') AS defense_rounds, SUM(r.side = 'defense' AND r.planted) AS enemy_plants,"
        " SUM(r.side = 'defense' AND r.planted AND r.won IS NOT NULL) AS retakes,"
        " SUM(r.side = 'defense' AND r.planted AND r.won = 1) AS retakes_won,"
        f" SUM({first}) AS first_rounds, SUM({first} AND r.won = 1) AS first_rounds_won,"
        f" SUM({first} AND r.won = 1 AND {map_won}) AS first_won_maps_won,"
        f" SUM({first} AND r.won = 0 AND {map_won}) AS first_lost_maps_won,"
        f" SUM({in_overtime} AND r.won IS NOT NULL) AS overtime_rounds,"
        f" SUM({in_overtime} AND r.won = 1) AS overtime_rounds_won"
        " FROM sides s JOIN team_rounds r ON r.match_id = s.match_id AND r.team = s.team"
        " JOIN matches m ON m.match_id = s.match_id"
        # the round before, by the table's key: one at most
        " LEFT JOIN team_rounds p ON p.match_id = r.match_id AND p.round = r.round - 1 AND p.team = r.team"
        + (" WHERE r.side = ?" if side else ""), params + ([side] if side else []))[0]
    return {k: int((maps | rounds).get(k) or 0) for k in empty}


def rate(part: int, whole: int) -> float | None:
    """part of whole as a percentage, or None when there's nothing to go on."""
    return 100 * part / whole if whole else None


def situation_table(s: dict[str, int]) -> list[dict[str, Any]]:
    """A team's situations from its team_summary, as Team Analytics and Ask list them (Situation, %, Rounds): each
    kind's first row counts all its rounds, the rows after it only the rounds that row counts or (lost) the rest of
    them; the momentum rows count the rounds right after a won and a lost one, and the first round's and the first
    overtime row, the maps."""
    return [{"Situation": name, "%": table_value(rate(part, whole), "pct"), "Rounds": f"{part} of {whole}"}
            for name, part, whole in (
                ("Opening duel: won it", s["first_blood"], s["first_blood"] + s["first_death"]),
                ("Opening duel won: won the round", s["first_blood_won"], s["first_blood"]),
                ("Opening duel lost: won the round anyway", s["first_death_won"], s["first_death"]),
                ("Man down: went down 2+ players", s["man_down"], s["rounds_won"] + s["rounds_lost"]),
                ("Man down: got back to even numbers", s["man_down_even"], s["man_down"]),
                ("Man down: won the round anyway", s["man_down_won"], s["man_down"]),
                ("Attack: planted the defuser", s["plants"], s["attack_rounds"]),
                ("Attack: won after planting", s["post_plant_won"], s["post_plant"]),
                ("Defense: stopped the plant", s["defense_rounds"] - s["enemy_plants"], s["defense_rounds"]),
                ("Defense: won after their plant", s["retakes_won"], s["retakes"]),
                ("After a won round: won the next", s["after_win_won"], s["after_win"]),
                ("After a lost round: won the next", s["after_loss_won"], s["after_loss"]),
                ("First round: won it", s["first_rounds_won"], s["first_rounds"]),
                ("First round won: won the map", s["first_won_maps_won"], s["first_rounds_won"]),
                ("First round lost: won the map anyway", s["first_lost_maps_won"],
                 s["first_rounds"] - s["first_rounds_won"]),
                ("Overtime: won the map", s["overtime_maps_won"], s["overtime_maps"]),
                ("Overtime: won the round", s["overtime_rounds_won"], s["overtime_rounds"]))]


def eps_by_player(db: StatsDB, players: list[str], match_ids: list[str] | None = None) -> dict[str, int | None]:
    """Each player's EPS, rounds-weighted like EPS everywhere, by player key: over every match
    they played (their all-time EPS), or only over match_ids."""
    keys = db.keys_of(players)
    if not keys or match_ids == []:
        return dict.fromkeys(keys)
    only = f" AND match_id IN ({', '.join('?' * len(match_ids))})" if match_ids is not None else ""
    rows = db.query(f"SELECT player_key, {METRICS['eps'].match_sql} AS eps FROM match_players t "
                    f"WHERE player_key IN ({', '.join('?' * len(keys))}){only} GROUP BY player_key",
                    keys + list(match_ids or []))
    found = {r["player_key"]: table_value(r["eps"], "eps") for r in rows}
    return {k: found.get(k) for k in keys}


def player_report(db: StatsDB, player: str, match_ids: list[str]) -> dict[str, Any] | None:
    """All scoreboard metrics for one player's exact counted season matches."""
    vocab = Vocab.from_db(db)
    q = Query(kind="rank", who="players", players=[db.key_of(player)], group="player")
    rows = _aggregate(db, q, vocab, TEAM_PLAYER_METRICS, "player", ids=match_ids, minimums=False)
    if not rows:
        return None
    row = rows[0]
    row["name"] = vocab.players.get(row["key"], player)
    row["all_time_eps"] = eps_by_player(db, [player]).get(db.key_of(player))
    return row


def team_report(db: StatsDB, team: str, min_players: int = 3, match_ids: list[str] | None = None) -> dict[str, Any]:
    """Build a team: over a saved team's matches (at least min_players of it on one side, the side with
    the most of them; StatsDB.team_matches lists them), its stats as a team (team_summary), and each player's
    own stats from playing for it, with their all-time EPS. match_ids limits it to those matches."""
    vocab = Vocab.from_db(db)
    q = Query(kind="rank", who="team", team=team, team_min=min_players, group="player")
    players = _aggregate(db, q, vocab, TEAM_PLAYER_METRICS, "player", ids=match_ids, minimums=False)
    roster = db.rosters().get(team, [])
    career = eps_by_player(db, roster)
    for r in players:
        r["name"] = vocab.players.get(r["key"], r["key"])
        r["all_time_eps"] = career.get(r["key"])
    found = {r["key"] for r in players}
    return {"team": team, "players": players,
            "summary": team_summary(db, roster, min_players, match_ids),
            "missing": [p for p in roster if db.key_of(p) not in found]}


def operator_table(db: StatsDB, player: str, match_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Every operator a player has played, most played first, over all their matches (or only match_ids). Opening
    duel % is the share of the rounds' first fights they won on it, None when they were in none."""
    vocab = Vocab.from_db(db)
    q = Query(kind="rank", group="operator", who="players", players=[db.key_of(player)], most_played=True)
    rows = _aggregate(db, q, vocab, ["rounds", "win_rate", "kd", "kpr", "hs", "entry_rate"], "operator",
                      ids=match_ids, level="round")
    return [{"Operator": r["key"], "Rounds": r["rounds"], "Round win %": table_value(r["win_rate"], "pct"),
             "K/D": table_value(r["kd"], "ratio"), "KPR": table_value(r["kpr"], "ratio"), "Headshot %": table_value(r["hs"], "pct"),
             "Opening duel %": table_value(r["entry_rate"], "pct")}
            for r in rows]


def operator_sides(db: StatsDB, player: str) -> dict[str, str]:
    """Each operator's side ("⚔ Attack" or "♜ Defense"), from the rounds this player picked it in."""
    sides: dict[str, str] = {}
    for r in db.operator_picks(player):
        if r["side"]:
            sides.setdefault(r["operator"], side_label(r["side"]))  # the side it was picked on most
    return sides


def operator_side_table(db: StatsDB, player: str, match_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """operator_table with each operator's side after its name, as Operator Analytics lists them."""
    sides = operator_sides(db, player)  # an operator's side is the same in every match
    return [{"Operator": r["Operator"], "Side": sides.get(r["Operator"], ""),
             **{k: v for k, v in r.items() if k != "Operator"}} for r in operator_table(db, player, match_ids)]


def suggestions(vocab: Vocab, db: StatsDB, count: int = 8) -> list[str]:
    """Example questions that work with this database: the ones about the user's own teammate and
    team come before the general ones that are cut first."""
    mine = []
    if vocab.me:
        mates = db.teammates(vocab.players.get(vocab.me, vocab.me), limit=1)
        if mates:
            mine.append(f"Compare me and {mates[0][0]}")
    if vocab.rosters:
        mine.append(f"How is {next(iter(vocab.rosters))} doing?")
    if len(vocab.opponents) >= 2:
        mine.append("Which opponent is the hardest?")
    out = ["How has my K/D changed over my last 10 matches?", "What's my best map?", "My most kills in a match",
           "Which operators do I play most?", *mine, "Attack vs defense win rate", "My record this week",
           "Top 5 players by EPS"]
    return out[:count]
