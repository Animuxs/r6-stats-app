"""Tests for coaching.py: the Coach's findings, on made-up players where the right answer is easy to see, and on the
demo season, where every number has to match Ask's."""

from __future__ import annotations

import unittest
from dataclasses import replace

import coaching
import demo_season
from ask_engine import METRICS
from coaching import FOCUS, STAT, STATS, Coach, Match, Round
from stats_db import StatsDB


def match(i: int, map_name: str = "Bank") -> Match:
    return Match(f"m{i:02d}", f"Match-2026-09-{i + 1:02d}_20-00-00-1", f"2026-09-{i + 1:02d} 20:00:00", map_name,
                 "Rivals", "Won 7-3", 100.0, 10)


def rounds_of(m: Match, count: int = 10, **changes) -> list[Round]:
    """A match's rounds, everyone alive with KOST and the round won, unless `changes` says otherwise (a value, or a
    function of the round's number)."""
    out = []
    for n in range(1, count + 1):
        values = {k: v(n) if callable(v) else v for k, v in changes.items()}
        base = Round(m.match_id, n, side="attack" if n <= count // 2 else "defense", operator="Ash", won=1, kills=0,
                     died=0, headshots=0, entry_kill=0, entry_death=0, traded=0, kost=1, clutch=None, clutch_attempt=0)
        out.append(replace(base, **values))
    return out


def coach(matches: list[Match], rounds: list[Round], teammates: list[Round] | None = None) -> Coach:
    return Coach("you", "You", {m.match_id: m for m in matches}, rounds, teammates or [])


class TestMadeUpPlayers(unittest.TestCase):
    def test_opening_duels_lost_lately(self):
        """Six matches winning four opening duels each, then six losing four: down, clearly, shown by the duels lost."""
        matches = [match(i) for i in range(12)]
        rounds = []
        for i, m in enumerate(matches):
            lately = i >= 6
            rounds += rounds_of(m, entry_kill=lambda n, x=lately: int(n <= 4 and not x),
                                entry_death=lambda n, x=lately: int(n <= 4 and x),
                                kills=lambda n, x=lately: int(n <= 4 and not x), died=lambda n, x=lately: int(n <= 4 and x))
        r = coach(matches, rounds).report()
        self.assertEqual(r.recent, 6)
        found = next(f for f in r.of("declining") if f.stat.key == "entry_rate")
        self.assertEqual(found.confidence, "clear")
        self.assertEqual(found.title, "Opening duel % is down")
        self.assertIn("0% over the last 6 matches (0 of 24 opening duels)", found.detail)
        self.assertIn("100% in the 6 before (24 of 24 opening duels)", found.detail)
        self.assertEqual(found.practice, STAT["entry_rate"].practice)
        self.assertEqual(len(found.evidence), coaching.EVIDENCE_MATCHES)
        for e in found.evidence:
            self.assertIn(e.match.match_id, {m.match_id for m in matches[6:]})  # lately
            self.assertEqual(e.rounds, (1, 2, 3, 4))  # the duels lost
            self.assertEqual(e.numbers, "0 of 4 opening duels")
        self.assertEqual(found.evidence[0].match.match_id, "m11")  # the newest first, on a tie
        self.assertIn(found, r.focus)
        self.assertFalse(r.of("improving"))

    def test_too_few_matches_for_a_trend(self):
        matches = [match(i) for i in range(coaching.MIN_TREND_MATCHES - 1)]
        r = coach(matches, [x for m in matches for x in rounds_of(m)]).report()
        self.assertEqual((r.recent, r.form), (0, None))
        self.assertFalse(r.of("improving") + r.of("declining"))

    def test_behind_teammates(self):
        """KOST in 3 of 10 rounds, teammates in 8 of 10, in the same rounds: a weakness, with something to practice."""
        matches = [match(i) for i in range(8)]
        rounds, mates = [], []
        for m in matches:
            rounds += rounds_of(m, kost=lambda n: int(n <= 3))
            for _ in range(4):
                mates += rounds_of(m, kost=lambda n: int(n <= 8))
        r = coach(matches, rounds, mates).report()
        found = next(f for f in r.of("weakness") if f.stat.key == "kost")
        self.assertEqual(found.title, "KOST: behind teammates")
        self.assertEqual(found.confidence, "clear")
        self.assertIn("30% (24 of 80 rounds), against 80% for teammates in the same rounds (256 of 320 rounds)",
                      found.detail)
        self.assertEqual(found.evidence[0].rounds, tuple(range(4, 11)))  # the rounds without KOST
        self.assertFalse([f for f in r.findings if f.stat.key == "win_rate" and "teammates" in f.title])

    def test_attack_and_defense_say_only_the_weaker_one(self):
        """Every attack round won and most defense rounds lost: one finding, defense, not its mirror too."""
        matches = [match(i) for i in range(8)]
        rounds = [x for m in matches for x in rounds_of(m, won=lambda n: int(n <= 5 or n == 10))]
        r = coach(matches, rounds).report()
        sides = [f for f in r.findings if f.stat.key == "win_rate" and f.title.startswith("Round win % on ")]
        self.assertEqual([(f.kind, f.title) for f in sides], [("weakness", "Round win % on defense")])
        self.assertIn("20% on defense (8 of 40 rounds), against 100% on attack (40 of 40 rounds)", sides[0].detail)
        self.assertIn("defense", sides[0].practice)

    def test_one_map_much_worse(self):
        """Three maps, one where almost every round is lost: a clear weakness on that map."""
        matches = [match(i, ("Bank", "Oregon", "Chalet")[i % 3]) for i in range(12)]
        rounds = [x for m in matches for x in rounds_of(m, won=lambda n, bad=m.map == "Oregon": int(not bad or n == 1))]
        r = coach(matches, rounds).report()
        maps = [f for f in r.findings if f.stat.key == "win_rate" and f.title.endswith("on Oregon")]
        self.assertEqual([f.kind for f in maps], ["weakness"])
        self.assertEqual(maps[0].confidence, "clear")
        self.assertIn("Oregon", maps[0].practice)
        self.assertTrue(all(e.match.map == "Oregon" for e in maps[0].evidence))

    def test_focus_is_the_surest_one_per_stat(self):
        matches = [match(i) for i in range(12)]
        rounds = [x for i, m in enumerate(matches) for x in rounds_of(
            m, kost=lambda n, late=i >= 6: int(not late or n <= 2), died=lambda n, late=i >= 6: int(late and n > 2))]
        r = coach(matches, rounds).report()
        keys = [f.stat.key for f in r.focus]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertLessEqual(len(keys), FOCUS)
        self.assertTrue(all(f.kind in ("weakness", "declining") for f in r.focus))
        clear = [f.confidence == "clear" for f in r.focus]
        self.assertEqual(clear, sorted(clear, reverse=True))

    def test_counts_read_well(self):
        self.assertEqual(STAT["clutch_rate"].count(1, 1), "1 of 1 clutch")
        self.assertEqual(STAT["clutch_rate"].count(0, 3), "0 of 3 clutches")
        self.assertEqual(STAT["kpr"].count(1, 1), "1 kill in 1 round")
        self.assertEqual(STAT["kpr"].show(0.756), "0.76")
        self.assertEqual(STAT["kost"].show(0.5), "50%")


class TestDemoSeason(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)
        cls.me = cls.db.me()

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def test_rates_match_ask(self):
        """Each rate over all a player's rounds is the one Ask's SQL gives."""
        c = Coach.load(self.db, self.me)
        for stat in STATS:
            if stat.key not in METRICS:
                continue
            with self.subTest(stat=stat.key):
                sql = self.db.query(f"SELECT {METRICS[stat.key].round_sql} AS v FROM round_players t "
                                    "WHERE t.player_key = ?", [c.key])[0]["v"]
                tries = sum(map(stat.tries, c.rounds))
                ours = sum(map(stat.hits, c.rounds)) / tries if tries else None
                self.assertAlmostEqual(ours * (100 if stat.share else 1), sql)

    def test_every_finding_is_backed(self):
        for name, _ in [(self.me, 0), *self.db.teammates(self.me, 4)]:
            c = Coach.load(self.db, name)
            mine = {(r.match_id, r.round) for r in c.rounds}
            r = c.report()
            self.assertEqual((r.matches, r.rounds), (12, len(c.rounds)))
            for f in r.findings:
                with self.subTest(player=name, finding=f.title):
                    self.assertIn(f.confidence, ("clear", "likely"))
                    self.assertGreaterEqual(min(f.difference.a.tries, f.difference.b.tries), f.stat.min_tries)
                    self.assertEqual(bool(f.practice), f.kind in ("weakness", "declining"))
                    self.assertTrue(f.evidence)
                    for e in f.evidence:
                        self.assertIn(e.match.match_id, c.matches)
                        self.assertTrue(e.match.source)
                        self.assertTrue(all((e.match.match_id, n) in mine for n in e.rounds))

    def test_some_matches_only(self):
        ids = [m["match_id"] for m in self.db.team_matches([self.me], 1)][:4]
        r = coaching.report(self.db, self.me.upper(), ids)  # any spelling
        self.assertEqual(r.name, self.me)
        self.assertEqual(r.matches, 4)
        self.assertEqual(r.recent, 0)
        self.assertTrue(all(e.match.match_id in ids for f in r.findings for e in f.evidence))
        self.assertEqual(coaching.report(self.db, self.me, []).matches, 0)


class TestMatchTitle(unittest.TestCase):
    def row(self, **changes) -> dict:
        return {"match_id": "m1", "source": None, "played_at": "2026-09-25 20:00:00", "map": "Bank",
                "opponent": "Rivals", "team": 1, "won": 1, "score0": 5, "score1": 7, "rating": 1.1, "rounds": 12,
                **changes}

    def test_the_result_is_the_players_own_with_the_score_from_their_side(self):
        self.assertEqual(Match.of(self.row()).result, "Won 7-5")
        self.assertEqual(Match.of(self.row(team=0, won=0)).result, "Lost 5-7")

    def test_a_match_without_its_score_still_says_who_won(self):
        """It used to be "Draw" when the replay had no score: the result comes from the player's own row, as on
        every other page."""
        self.assertEqual(Match.of(self.row(score0=None, score1=None)).result, "Won")
        self.assertEqual(Match.of(self.row(won=None, score0=6, score1=6)).result, "Draw 6-6")


if __name__ == "__main__":
    unittest.main()
