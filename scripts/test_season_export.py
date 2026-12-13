"""Tests for season_export.py: the season's tables for a spreadsheet, on the demo season."""

from __future__ import annotations

import unittest
from collections import Counter
from datetime import datetime

import demo_season
from ask_engine import eps_by_player
from season_export import SHEETS, SeasonExport
from stats_db import StatsDB

ALL = [s.name for s in SHEETS]


class TestSeasonExport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)
        cls.me = cls.db.me()
        cls.every = SeasonExport(cls.db, None, cls.me).sheets(ALL)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def count(self, table: str) -> int:
        return self.db.query(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"]

    def test_the_sheets_asked_for_in_order(self):
        self.assertEqual(list(self.every), ALL)
        self.assertEqual(list(SeasonExport(self.db).sheets(["Maps", "Matches", "Not a sheet"])), ["Matches", "Maps"])

    def test_every_match_newest_first_with_your_result(self):
        matches = self.every["Matches"]
        self.assertEqual(len(matches), self.count("matches"))
        dates = [m["Date"] for m in matches]
        self.assertTrue(all(isinstance(d, datetime) for d in dates))
        self.assertEqual(dates, sorted(dates, reverse=True))
        self.assertEqual({m["Result"] for m in matches} - {"Win", "Loss", "Draw"}, set())
        self.assertEqual({m["Your team"] for m in matches}, {demo_season.TEAM})

    def test_totals_agree_with_ask_and_with_each_match(self):
        lines, totals = self.every["Player lines"], {r["Player"]: r for r in self.every["Player totals"]}
        self.assertEqual(len(lines), self.count("match_players"))
        mine = totals[self.me]
        self.assertEqual(mine["EPS"], eps_by_player(self.db, [self.me])[self.me.casefold()])
        self.assertEqual(mine["K/D"], round(mine["Kills"] / mine["Deaths"], 2))
        self.assertEqual(mine["Matches"], mine["Wins"] + mine["Losses"] + sum(
            1 for r in lines if r["Player"] == self.me and r["Result"] == "Draw"))
        for column in ("Kills", "Deaths", "Rounds", "Plants"):
            added = Counter()
            for r in lines:
                added[r["Player"]] += r[column]
            self.assertEqual(added, Counter({p: r[column] for p, r in totals.items()}), column)

    def test_operators_and_rounds_cover_every_round(self):
        rounds = self.every["Round by round"]
        self.assertEqual(len(rounds), self.count("round_players"))
        played = Counter(r["Player"] for r in rounds if r["Operator"])
        on_operators = Counter()
        for r in self.every["Operators"]:
            on_operators[r["Player"]] += r["Rounds"]
            self.assertEqual(r["Rounds won"] + r["Rounds lost"], r["Rounds"])
        self.assertEqual(on_operators, played)

    def test_maps_with_your_record_and_without_anyone(self):
        maps = self.every["Maps"]
        self.assertEqual(sum(m["Matches"] for m in maps), self.count("matches"))
        self.assertTrue(all("Attack round win %" in m for m in maps))
        self.assertEqual(set(SeasonExport(self.db).maps()[0]), {"Map", "Matches", "Rounds"})

    def test_only_the_matches_picked(self):
        two = [m["Match id"] for m in self.every["Matches"][:2]]
        picked = SeasonExport(self.db, two, self.me).sheets(ALL)
        self.assertEqual([m["Match id"] for m in picked["Matches"]], two)
        self.assertEqual({r["Match id"] for r in picked["Player lines"]}, set(two))
        self.assertEqual({r["Match id"] for r in picked["Round by round"]}, set(two))
        self.assertEqual(sum(m["Matches"] for m in picked["Maps"]), 2)
        self.assertTrue(all(r["Matches"] <= 2 for r in picked["Player totals"]))
        self.assertEqual({name: len(rows) for name, rows in SeasonExport(self.db, [], self.me).sheets(ALL).items()},
                         dict.fromkeys(ALL, 0))


if __name__ == "__main__":
    unittest.main()
