"""Team chemistry: which duos and trios of a team win more rounds when they play together than the team does
without them together, and how sure that is.

A team's rounds are the rounds of its matches where enough of its players were on the same side. A duo's (or
trio's) rounds together are those with all of them in; its rounds apart are the team's other rounds. The two
round win rates are compared match by match (confidence.compare), so a lineup that only played one good match
isn't mistaken for chemistry. When a group always plays together there's nothing to compare it with: its win
rate is shown, without a verdict."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations
from typing import Iterable

from confidence import Difference, compare
from player_profile import only_matches
from stats_db import StatsDB

SIZES = (2, 3)  # duos and trios
MIN_ROUNDS = 12  # rounds together before a group is shown at all
SHOWN = 10  # groups listed per size


@dataclass(frozen=True, slots=True)
class Group:
    """Some of a team's players, and how the team did with all of them in a round against without."""

    keys: tuple[str, ...]
    names: tuple[str, ...]
    matches: int  # matches they played a round together in
    difference: Difference  # a: their rounds together, b: the team's other rounds

    @property
    def together(self) -> float | None:
        return self.difference.a.value

    @property
    def apart(self) -> float | None:
        return self.difference.b.value if self.difference.b.tries else None

    @property
    def better(self) -> bool:
        """They win more rounds together than the team does without them together, and it's unlikely to be
        chance."""
        return bool(self.difference.confidence) and self.difference.gap > 0

    @property
    def worse(self) -> bool:
        return bool(self.difference.confidence) and self.difference.gap < 0

    @property
    def always(self) -> bool:
        """They played every one of the team's rounds together: nothing to compare them with."""
        return not self.difference.b.tries


@dataclass(frozen=True, slots=True)
class Unit:
    """One round of one team: who of the roster played it, and whether it was won."""

    match_id: str
    keys: frozenset[str]
    won: bool


class Chemistry:
    """The duos and trios of a roster, from its rounds."""

    def __init__(self, units: list[Unit], names: dict[str, str]):
        self.units, self.names = units, names

    @classmethod
    def load(cls, db: StatsDB, players: Iterable[str], need: int, match_ids: list[str] | None = None) -> Chemistry:
        """The rounds of `players` (names or keys) in `match_ids` (every match if None), on a side with at least
        `need` of them."""
        keys = list(dict.fromkeys(db.key_of(p) for p in players if p and p.strip()))
        if not keys:
            return cls([], {})
        only, ids = only_matches("t", match_ids)
        rows = db.query(f"""SELECT t.match_id, t.round, t.team, t.player_key, t.won FROM round_players t
                            WHERE t.player_key IN ({", ".join("?" * len(keys))}) AND t.won IS NOT NULL{only}""",
                        [*keys, *ids])
        rounds: dict[tuple[str, int, int], set[str]] = defaultdict(set)
        won: dict[tuple[str, int, int], bool] = {}
        for r in rows:
            unit = (r["match_id"], r["round"], r["team"])
            rounds[unit].add(r["player_key"])
            won[unit] = r["won"] == 1
        names = db.players()
        return cls([Unit(u[0], frozenset(k), won[u]) for u, k in rounds.items() if len(k) >= max(need, 2)],
                   {k: names.get(k, k) for k in keys})

    def groups(self, size: int, min_rounds: int = MIN_ROUNDS) -> list[Group]:
        """Every group of `size` players with at least `min_rounds` together: the ones surest to win more together
        first, then by round win % together."""
        seen: dict[tuple[str, ...], None] = {}
        for unit in self.units:
            for group in combinations(sorted(unit.keys), size):
                seen.setdefault(group)
        found = []
        for group in seen:
            members = set(group)
            parts: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
            for unit in self.units:
                part = parts[unit.match_id]
                i = 0 if members <= unit.keys else 2
                part[i] += unit.won
                part[i + 1] += 1
            difference = compare(map(tuple, parts.values()))
            if difference.a.tries >= min_rounds:
                found.append(Group(group, tuple(self.names.get(k, k) for k in group),
                                   sum(1 for p in parts.values() if p[1]), difference))
        found.sort(key=lambda g: (-g.difference.z if g.better else 0, -(g.together or 0), -g.difference.a.tries))
        return found


def chemistry(db: StatsDB, players: Iterable[str], need: int, match_ids: list[str] | None = None
              ) -> dict[int, list[Group]]:
    """A roster's duos and trios ({size: groups}), each list at most SHOWN long."""
    team = Chemistry.load(db, players, need, match_ids)
    return {size: team.groups(size)[:SHOWN] for size in SIZES}
