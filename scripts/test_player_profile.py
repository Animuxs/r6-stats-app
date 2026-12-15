"""Tests for player_profile.py: a player's profile and two players compared, on the demo season and
on small made-up databases where the right answer is easy to see."""

from __future__ import annotations

import unittest
from dataclasses import replace

import demo_season
import player_profile as pp
from ask_engine import Vocab, ask
from sample_data import SAMPLE_MATCH
from stats_db import StatsDB


class TestDemoSeason(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)
        cls.me = cls.db.me()
        cls.mate = cls.db.teammates(cls.me, 1)[0][0]

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def test_profile_matches_ask(self):
        """The Players tab and Ask give the same numbers for the same player."""
        p = pp.profile(self.db, self.me)
        self.assertEqual(p.name, self.me)
        self.assertEqual(p.matches, 12)
        answer = ask("my K/D", self.db, vocab=Vocab.from_db(self.db))
        self.assertIn(p.show("kd"), answer.headline)

    def test_profile_parts(self):
        p = pp.profile(self.db, self.me.upper())  # any spelling
        self.assertEqual(len(p.form), pp.FORM_MATCHES)
        self.assertEqual(set(p.form[0]), {"Played", "Map", "Result", "K-D-A", "K/D", "EPS", "match_id"})
        self.assertTrue(p.maps and all(m["Matches"] >= pp.MIN_MAP_MATCHES for m in p.maps))
        wins = [m["Win %"] for m in p.maps]
        self.assertEqual(wins, sorted(wins, reverse=True))
        self.assertLessEqual(len(p.operators), 5)
        rounds = [o["Rounds"] for o in p.operators]
        self.assertEqual(rounds, sorted(rounds, reverse=True))
        self.assertEqual(set(p.sides), {"attack", "defense"})
        self.assertEqual(sum(s["rounds"] for s in p.sides.values()), p.stats["rounds"])
        self.assertIn(pp.form_trend(p.form), ("up", "down", "steady"))

    def test_compare_teammates(self):
        a, b = pp.profile(self.db, self.me), pp.profile(self.db, self.mate)
        rows = pp.comparison(a, b)
        self.assertEqual([r["key"] for r in rows], pp.COMPARE)
        lead_a, lead_b = pp.score(rows)
        self.assertLessEqual(lead_a + lead_b, len(rows) - 2)  # matches and rounds aren't "ahead"
        self.assertIn(a.name if lead_a > lead_b else b.name, pp.verdict(a, b, rows))
        both = pp.shared(self.db, self.me, self.mate)
        self.assertEqual(len(both.together), 12)
        self.assertEqual(both.against, [])
        self.assertEqual(sum(both.together_record), 12)
        self.assertIsNotNone(both.together_win_rate)

    def test_next_milestones(self):
        """Each is the next step past their career total, the fewest matches away first."""
        found = pp.milestones(self.db, self.me.upper())  # any spelling
        self.assertEqual(len(found), pp.SHOWN_MILESTONES)
        totals = self.db.query("SELECT COUNT(*) AS matches, SUM(kills) AS kills FROM match_players WHERE player_key = ?",
                               [self.db.key_of(self.me)])[0]
        every = {m.key: m for m in pp.milestones(self.db, self.me, count=len(pp.MILESTONES))}
        self.assertEqual(len(every), len(pp.MILESTONES))
        kills = every["kills"]
        self.assertEqual((kills.total, kills.per_match), (totals["kills"], totals["kills"] / totals["matches"]))
        self.assertEqual(kills.target, min(s for s in pp.STEPS if s > totals["kills"]))
        self.assertEqual(every["matches"].matches_away, every["matches"].to_go)  # one match a match
        away = [m.matches_away for m in found]
        self.assertEqual(away, sorted(away))
        self.assertTrue(all(0 <= m.progress < 1 for m in every.values()))
        self.assertEqual(pp.milestones(self.db, "nobody at all"), [])

    def test_a_milestone_in_words(self):
        m = pp.Milestone("kills", "kills", 913, 1000, 9.7)
        self.assertEqual(m.text, "1,000 kills: 913, 87 to go (about 9 matches at this pace)")
        self.assertAlmostEqual(m.progress, 413 / 500)
        self.assertEqual(pp.Milestone("clutches", "clutches won", 0, 10, 0.0).text, "10 clutches won: 0, 10 to go")
        self.assertEqual(pp.Milestone("kills", "kills", 99, 100, 5).matches_away, 1)

    def test_unknown_player(self):
        p = pp.profile(self.db, "nobody at all")
        self.assertEqual(p.matches, 0)
        self.assertEqual((p.form, p.maps, p.operators, p.sides), ([], [], [], {}))
        self.assertEqual(p.show("kd"), "—")
        rows = pp.comparison(p, pp.profile(self.db, self.me))
        self.assertEqual(pp.score(rows), (0, 0))
        self.assertIn("no matches", pp.verdict(p, pp.profile(self.db, self.me), rows))


class TestShownTheSameEverywhere(unittest.TestCase):
    """What the Players page and the browser edition's both show, worked out once."""

    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)
        cls.me = cls.db.me()

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def test_the_picker_has_you_then_your_teammates(self):
        choices = pp.player_choices(self.db)
        self.assertEqual(choices[0], (self.me.casefold(), f"{self.me} (you)"))
        mates = [name.casefold() for name, _ in self.db.teammates(self.me, limit=50)]
        self.assertEqual([k for k, _ in choices[1:len(mates) + 1]], mates)
        self.assertEqual({k for k, _ in choices}, set(self.db.players()))
        self.assertTrue(all(label.endswith(" (opponent)") for k, label in choices[len(mates) + 1:]))

    def test_the_lines(self):
        self.assertEqual(pp.side_line({"rounds": 48, "win_rate": 54.2, "kd": 1.123, "kost": 70.6}),
                         "48 rounds · round win 54% · K/D 1.12 · KOST 71%")
        run = pp.Streaks(current=3, current_won=1, best_win=4, best_loss=2, matches=9)
        self.assertEqual(pp.streak_line("Ana", run),
                         "Ana is on a 3-match win streak. Longest win streak: 4 · longest losing streak: 2.")
        self.assertIn("on a **3-match win streak**.", pp.streak_line("Ana", run, bold=lambda s: f"**{s}**"))
        self.assertIn("Ana is coming off a draw.", pp.streak_line("Ana", replace(run, current_won=None)))

    def test_the_sheets_leave_out_empty_tables(self):
        p = pp.profile(self.db, self.me)
        sheets = pp.profile_sheets(p)
        self.assertEqual(list(sheets), ["Profile", "Recent form", "Maps", "Operators", "Opponents"])
        self.assertEqual([r["Stat"] for r in sheets["Profile"]], [pp.METRICS[k].label for k in pp.HEADLINE])
        self.assertNotIn("match_id", sheets["Recent form"][0])
        self.assertEqual(list(pp.profile_sheets(replace(p, maps=[], opponents=[]))),
                         ["Profile", "Recent form", "Operators"])

    def test_a_player_called_stat_keeps_their_column(self):
        a, b = pp.profile(self.db, self.me), pp.profile(self.db, self.db.teammates(self.me, 1)[0][0])
        rows = pp.comparison(a, b)
        table = pp.comparison_table(replace(a, name="Stat"), b, rows)
        self.assertEqual(list(table[0]), ["Stat", "Stat (1)", f"{b.name} (2)"])
        self.assertTrue(all(r["Stat (1)"].startswith("✅ ") == (row["leader"] == 0) for r, row in zip(table, rows)))


class TestSomeMatches(unittest.TestCase):
    """A profile over only some matches (the buttons on the Players tab: scrims, a tournament, the playoffs):
    every part of it over those matches alone, the same numbers as Ask's for them."""

    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)  # three scrims and nine game days
        cls.me = cls.db.me().casefold()
        cls.mate = cls.db.teammates(cls.me, 1)[0][0]
        cls.scrims = [m["match_id"] for m in cls.db.match_list(cls.me) if m["player"] and m["type"] == "Scrim"]

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def test_every_part_is_over_those_matches(self):
        p = pp.profile(self.db, self.me, self.scrims)
        self.assertEqual((p.matches, p.match_ids), (3, self.scrims))
        rounds = self.db.query(f"SELECT COUNT(*) AS n FROM round_players WHERE player_key = ? AND match_id IN "
                               f"({', '.join('?' * len(self.scrims))})", [self.me, *self.scrims])[0]["n"]
        self.assertEqual(p.stats["rounds"], rounds)
        self.assertEqual({r["match_id"] for r in p.form}, set(self.scrims))
        self.assertEqual(sum(s["rounds"] for s in p.sides.values()), rounds)
        self.assertLessEqual(sum(o["Rounds"] for o in p.operators), rounds)
        self.assertTrue(all(m["Matches"] <= 3 for m in p.maps))
        self.assertLessEqual(sum(o["Matches"] for o in p.opponents), 3)
        self.assertTrue(p.bests)
        self.assertTrue(all(b["match_id"] in self.scrims for b in p.bests if b["match_id"]))
        self.assertEqual(p.streak.matches, 3)
        answer = ask("my K/D in scrims", self.db, vocab=Vocab.from_db(self.db))
        self.assertIn(f"{p.show('kd')} over 3 matches", answer.headline)  # the same as Ask

    def test_every_match_is_the_profile_as_before(self):
        whole = pp.profile(self.db, self.me)
        self.assertEqual(pp.profile(self.db, self.me, None), whole)
        every = [m["match_id"] for m in self.db.match_list(self.me) if m["player"]]
        self.assertEqual(replace(pp.profile(self.db, self.me, every), match_ids=None), whole)  # listed: the same

    def test_no_matches_picked(self):
        p = pp.profile(self.db, self.me, [])
        self.assertEqual((p.matches, p.form, p.maps, p.operators, p.sides, p.bests, p.opponents, p.streak),
                         (0, [], [], [], {}, [], [], None))

    def test_two_players_over_some_matches(self):
        both = pp.shared(self.db, self.me, self.mate, self.scrims)
        self.assertEqual(sorted(both.together), sorted(self.scrims))  # the demo team plays every match together
        self.assertEqual(both.together_record, (pp.results(self.db, self.me, self.scrims).count(1),
                                                pp.results(self.db, self.me, self.scrims).count(0)))
        self.assertEqual(pp.shared(self.db, self.me, self.mate, []).together, [])


class TestRules(unittest.TestCase):
    def test_leader(self):
        self.assertEqual(pp.leader("kd", 1.2, 1.0), 0)
        self.assertEqual(pp.leader("kd", 0.9, 1.0), 1)
        self.assertEqual(pp.leader("dpr", 0.5, 0.7), 0)  # fewer deaths per round is better
        self.assertIsNone(pp.leader("kd", 1.001, 1.004))  # the same as shown
        self.assertIsNone(pp.leader("kd", None, 1.0))

    def test_form_trend(self):
        rows = lambda *kds: [{"K/D": k} for k in kds]  # noqa: E731  newest first
        self.assertIsNone(pp.form_trend(rows(2, 2, 1, 1)))  # five or fewer matches: too few to say
        self.assertIsNone(pp.form_trend(rows(2, 2, 2, 1, 1)))
        self.assertEqual(pp.form_trend(rows(2.0, 2.1, 1.9, 1.0, 1.1, 0.9)), "up")
        self.assertEqual(pp.form_trend(rows(1.0, 1.1, 0.9, 2.0, 2.1, 1.9)), "down")
        self.assertEqual(pp.form_trend(rows(1, 1, 1, 1, 1, 1)), "steady")
        # a fifth lower, which the old rule called down: within chance over five matches a side, so steady
        self.assertEqual(pp.form_trend(rows(1.38, 0.86, 1.0, 1.6, 0.55, 1.22, 1.4, 2.0, 0.9, 1.33)), "steady")
        self.assertEqual(pp.form_trend(rows(2.0, 2.1, 1.9, 9.9, 1.0, 1.1, 0.9)), "up")  # the odd middle one: neither

    def test_verdict_wording(self):
        a = pp.Profile("a", "A", {"matches": 1})
        b = pp.Profile("b", "B", {"matches": 5})
        tie = [{"leader": 0}, {"leader": 1}]
        self.assertIn("Dead even", pp.verdict(a, b, tie))
        ahead = [{"leader": 1}, {"leader": 1}, {"leader": 0}]
        text = pp.verdict(a, b, ahead)
        self.assertTrue(text.startswith("B leads 2"))
        self.assertIn("few matches", text)


class TestAgainst(unittest.TestCase):
    """Two players on opposite teams: their head-to-head record."""

    def test_against(self):
        db = StatsDB(":memory:")
        db.import_match("sample", SAMPLE_MATCH)  # everyone, both teams
        opponents = db.query("SELECT a.player_key AS a, b.player_key AS b FROM match_players a JOIN match_players b "
                             "ON a.match_id = b.match_id AND a.team = 0 AND b.team = 1 LIMIT 1")[0]
        both = pp.shared(db, opponents["a"], opponents["b"])
        self.assertEqual(both.together, [])
        self.assertTrue(both.against)
        self.assertEqual(len(both.against), 1)
        self.assertEqual(sum(both.against_record), 1)  # one of them won it
        db.close()


class TestStreaks(unittest.TestCase):
    def test_streaks(self):
        run = pp.streaks([1, 1, 0, 0, 0, 1])  # newest first
        self.assertEqual((run.current, run.current_won, run.best_win, run.best_loss, run.matches), (2, 1, 2, 3, 6))
        run = pp.streaks([None, 1, 1, 1])  # a draw ends any streak
        self.assertEqual((run.current, run.current_won, run.best_win), (0, None, 3))
        self.assertEqual(pp.streaks([0]).best_loss, 1)


class TestBests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def test_most_kills_is_the_most(self):
        me = self.db.me().casefold()
        best = {b["label"]: b for b in pp.bests(self.db, me)}
        top = self.db.query("SELECT MAX(kills) AS k FROM match_players WHERE player_key = ? AND rounds >= 5", (me,))[0]
        self.assertEqual(best["Most kills"]["value"], f"{top['k']} kills")
        self.assertTrue(best["Most kills"]["when"] and best["Most kills"]["map"])
        self.assertIn("Best EPS", best)

    def test_nothing_isnt_a_best(self):
        db = StatsDB(":memory:")
        db.import_match("sample", SAMPLE_MATCH)
        for key in db.players():
            for best in pp.bests(db, key):
                self.assertFalse(best["value"].startswith("0 "), best)
                self.assertNotIn(" 1 kills", " " + best["value"])
        self.assertEqual(pp.bests(db, "nobody"), [])
        db.close()

    def test_best_kd_is_a_ratio_and_the_best_round_is_one_round(self):
        me = self.db.me().casefold()
        bests = {b["label"]: b for b in pp.bests(self.db, me)}
        self.assertRegex(bests["Best K/D"]["value"], r"^\d+\.\d\d \(\d+–\d+\)$")  # "2.67 (16–6)"
        most = self.db.query("SELECT MAX(kills) AS n FROM round_players WHERE player_key = ?", [me])[0]["n"]
        self.assertTrue(bests["Most kills in a round"]["value"].startswith(f"{most} kills"))
        self.assertIn("round", bests["Most kills in a round"]["when"])
        # out of every clutch played, won or lost; without that when some of them weren't counted
        won, played = self.db.query("SELECT SUM(clutch IS NOT NULL) AS won, SUM(clutch_attempt > 0) AS played "
                                    "FROM round_players WHERE player_key = ?", [me])[0].values()
        self.assertTrue(won)
        self.assertRegex(bests["Clutches won"]["value"], rf"^{won} of {played} \(biggest 1v[1-5]\)$")
        where = "WHERE player_key = ? AND round = 1"
        saved = [(r["clutch_attempt"], r["match_id"])
                 for r in self.db.query(f"SELECT * FROM round_players {where}", [me])]
        with self.db._conn:
            self.db._conn.execute(f"UPDATE round_players SET clutch_attempt = NULL {where}", [me])
        try:
            self.assertRegex({b["label"]: b for b in pp.bests(self.db, me)}["Clutches won"]["value"],
                             rf"^{won} \(biggest 1v[1-5]\)$")
        finally:
            with self.db._conn:
                self.db._conn.executemany(f"UPDATE round_players SET clutch_attempt = ? {where} AND match_id = ?",
                                          [(attempt, me, match_id) for attempt, match_id in saved])

    def test_profile_has_them(self):
        p = pp.profile(self.db, self.db.me())
        self.assertTrue(p.bests)
        self.assertEqual(p.streak.matches, 12)
        self.assertIsNone(pp.profile(self.db, "nobody").streak)


class TestLinkFromAnswers(unittest.TestCase):
    """Asking to compare two players links to Players with both of them picked."""

    def test_two_players_link_to_players(self):
        import assistant

        db = StatsDB(":memory:")
        demo_season.load(db)
        me, mate = db.me(), db.teammates(db.me(), 1)[0][0]
        reply = assistant.answer_anything(f"compare me and {mate}", db)
        self.assertEqual(reply.links, [("players", "See them side by side on Players",
                                        {"player": me.casefold(), "vs": mate.casefold()})])
        self.assertEqual(assistant.answer_anything("my K/D", db).links, [])
        # a summary of one player links to their profile
        self.assertEqual(assistant.answer_anything(f"tell me about {mate}", db).links,
                         [("players", "Full profile on Players", {"player": mate.casefold()})])
        self.assertEqual(assistant.answer_anything("how is our team doing", db).links, [])
        db.close()


class TestAgainstOpponents(unittest.TestCase):
    def test_each_opponent(self):
        db = StatsDB(":memory:")
        demo_season.load(db)
        rows = pp.against(db, db.me().casefold())
        self.assertEqual({r["Opponent"] for r in rows}, set(Vocab.from_db(db).opponents))
        self.assertEqual(sum(r["Matches"] for r in rows), 12)
        for r in rows:
            wins, losses = map(int, r["Record"].split("–"))
            self.assertEqual(wins + losses, r["Matches"])
        self.assertEqual(pp.profile(db, db.me()).opponents, rows)
        db.close()

    def test_stand_in_names_are_left_out(self):
        db = StatsDB(":memory:")
        db.import_match("sample", {**SAMPLE_MATCH, "team_names": ["Team A", "Team B"]})
        self.assertEqual(pp.against(db, next(iter(db.players()))), [])
        db.close()


class TestGoals(unittest.TestCase):
    def setUp(self):
        self.db = StatsDB(":memory:")
        demo_season.load(self.db)

    def tearDown(self):
        self.db.close()

    def test_set_measure_and_clear(self):
        self.assertEqual(pp.goal_progress(self.db, "Fabian"), [])
        self.db.save_goal("Fabian", "kd", 99)  # out of reach
        self.db.save_goal("FABIAN", "dpr", 5)  # deaths per round: lower is better, so met
        goals = {g["key"]: g for g in pp.goal_progress(self.db, "fabian")}
        recent = pp.stats_for(self.db, "fabian", [r["match_id"] for r in pp.form(self.db, "fabian", pp.GOAL_MATCHES)])
        self.assertAlmostEqual(goals["kd"]["value"], recent["kd"])
        self.assertFalse(goals["kd"]["met"])
        self.assertLess(goals["kd"]["progress"], 0.1)
        self.assertTrue(goals["dpr"]["met"])
        self.assertEqual(goals["dpr"]["progress"], 1.0)
        self.db.save_goal("Fabian", "kd", None)
        self.assertEqual(set(self.db.goals("fabian")), {"dpr"})
        self.db.save_goal("Fabian", "dpr", None)
        self.assertEqual(self.db.goals("fabian"), {})

    def test_measured_over_the_matches_picked(self):
        self.db.save_goal("Fabian", "kd", 1.0)
        scrims = [m["match_id"] for m in self.db.match_list("fabian") if m["player"] and m["type"] == "Scrim"]
        goal = pp.goal_progress(self.db, "fabian", scrims)[0]
        # fewer scrims than the goal's 10 matches, so it's over all of them
        self.assertAlmostEqual(goal["value"], pp.stats_for(self.db, "fabian", scrims)["kd"])
        self.assertNotAlmostEqual(goal["value"], pp.goal_progress(self.db, "fabian")[0]["value"])

    def test_a_damaged_setting_is_no_goals(self):
        with self.db._conn:
            self.db._conn.execute("INSERT OR REPLACE INTO stats_meta VALUES ('goals', 'not json')")
        self.assertEqual(self.db.goals("fabian"), {})
        self.db.save_goal("Fabian", "kd", 1.0)  # and saving starts over
        self.assertEqual(self.db.goals("fabian"), {"kd": 1.0})

    def test_the_assistant_reports_them(self):
        import assistant

        self.assertIn("no goals yet", assistant.answer_anything("my goals", self.db).text)
        self.db.save_goal("Fabian", "kd", 99)
        reply = assistant.answer_anything("how am I doing on my goals", self.db)
        self.assertTrue(reply.text.startswith("You have met 0 of 1 goal"))
        self.assertEqual(reply.links, [("players", "Set goals on Players", {"player": "fabian"})])
        self.assertEqual(assistant.answer_anything("how do I set a goal", self.db).kind, "guide")


if __name__ == "__main__":
    unittest.main()
