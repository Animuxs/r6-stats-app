"""Tests for chemistry.py: made-up lineups where the right answer is easy to see, and the demo season, whose five
always play together."""

from __future__ import annotations

import unittest

import demo_season
from chemistry import Chemistry, Unit, chemistry
from coaching import Coach
from stats_db import StatsDB

NAMES = {k: k.upper() for k in "abcdef"}


def season(matches: int, lineups: list[tuple[str, int, int]]) -> Chemistry:
    """`matches` matches, each with these (players, rounds, rounds won) lineups."""
    units = []
    for i in range(matches):
        for players, rounds, won in lineups:
            units += [Unit(f"m{i}", frozenset(players), n < won) for n in range(rounds)]
    return Chemistry(units, NAMES)


class TestMadeUpLineups(unittest.TestCase):
    def test_a_duo_that_wins_together(self):
        """A and B together win 8 of 10 rounds a match, the lineups without them both 3 of 10: clearly better."""
        team = season(10, [("abc", 10, 8), ("acd", 5, 2), ("bcd", 5, 1)])
        duos = team.groups(2)
        best = duos[0]
        self.assertEqual(best.names, ("A", "B"))
        self.assertTrue(best.better)
        self.assertEqual(best.difference.confidence, "clear")
        self.assertEqual((best.difference.a.hits, best.difference.a.tries), (80, 100))
        self.assertEqual((best.difference.b.hits, best.difference.b.tries), (30, 100))
        self.assertEqual(best.matches, 10)
        self.assertFalse(best.always)
        self.assertEqual(best.apart, 0.3)
        # C and D only play the losing lineups: worse together
        self.assertTrue(next(g for g in duos if g.keys == ("c", "d")).worse)
        # C plays every round, so A and C's rounds are A's
        ac = next(g for g in duos if g.keys == ("a", "c"))
        self.assertEqual(ac.difference.a.tries, 150)

    def test_always_together(self):
        team = season(5, [("abcde", 12, 6)])
        for size in (2, 3):
            groups = team.groups(size)
            self.assertEqual(len(groups), 10)  # 5 choose 2, 5 choose 3
            self.assertTrue(all(g.always and g.apart is None and not g.better and not g.worse for g in groups))
            self.assertTrue(all(g.together == 0.5 for g in groups))

    def test_too_few_rounds_or_matches(self):
        team = season(2, [("abc", 10, 9), ("acd", 10, 1)])
        ab = next(g for g in team.groups(2) if g.keys == ("a", "b"))
        self.assertIsNone(ab.difference.confidence)  # two matches: could be chance, however big the gap
        self.assertFalse(ab.better)
        self.assertEqual([g.keys for g in team.groups(2, min_rounds=21)], [("a", "c")])  # only A and C have 40

    def test_six_players_make_twenty_trios(self):
        self.assertEqual(len(season(3, [("abcdef", 20, 10)]).groups(3)), 20)


class TestDemoSeason(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)
        cls.team = next(iter(cls.db.rosters().values()))

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def test_the_five_always_play_together(self):
        found = chemistry(self.db, self.team, 3)
        self.assertEqual([len(found[2]), len(found[3])], [10, 10])
        rounds = [r for r in Coach.load(self.db, self.db.me()).rounds if r.won is not None]
        wins = sum(r.won for r in rounds)
        for group in found[2] + found[3]:
            self.assertTrue(group.always)
            self.assertEqual((group.difference.a.hits, group.difference.a.tries), (wins, len(rounds)))
            self.assertEqual(group.matches, 12)

    def test_some_matches_and_any_spelling(self):
        ids = [m["match_id"] for m in self.db.query("SELECT match_id FROM matches ORDER BY played_at LIMIT 4")]
        found = chemistry(self.db, [p.upper() for p in self.team] + ["", "  "], 3, ids)
        self.assertEqual({g.matches for g in found[2]}, {4})
        self.assertEqual(chemistry(self.db, [], 3), {2: [], 3: []})


if __name__ == "__main__":
    unittest.main()
