"""Tests for the assistant: assistant.py (answers to anything, analysis, follow-ups), assistant_knowledge.py,
question_reports.py, and its panel on every page (assistant_ui.py) and the Ask page's Report button.
Run from the repo root:  python -m unittest discover -s scripts"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

from streamlit.testing.v1 import AppTest

import assistant
import assistant_knowledge as kb
import demo_season
import desktop_settings
import parser as replay_parser
import question_reports as qr
import season_stats
from ask_engine import Vocab
from assistant import Conversation, answer_anything, as_message, starters
from stats_db import StatsDB
from tab import PAGES
from ui import md

APP = str(Path(__file__).with_name("app.py"))
NOW = datetime(2026, 10, 17, 12, 0)


class TestAnswers(unittest.TestCase):
    """Every kind of question gets an answer, and says when it couldn't really answer."""

    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def answer(self, question: str):
        return answer_anything(question, self.db, now=NOW)

    def test_stats_questions_go_to_the_ask_engine(self):
        reply = self.answer("What is my KOST?")
        self.assertEqual((reply.kind, reply.answered), ("stats", True))
        self.assertTrue(reply.text.startswith("Your KOST is"))
        self.assertIsNotNone(reply.answer)
        self.assertTrue(self.answer("my best map").table[1])

    def test_a_stat_explained(self):
        for question in ("What is KOST?", "what does EPS mean", "explain K/D"):
            with self.subTest(question):
                reply = self.answer(question)
                self.assertEqual(reply.kind, "define")
                self.assertTrue(reply.answered)

    def test_how_to_use_the_app(self):
        cases = {"How do I add my matches?": "dashboard", "where are my replays": "download",
                 "how do I export a csv": "export", "how do I build a team": "teams",
                 "how do I change the colors": "theme", "how do I link a smurf": "players",
                 "does it keep a teammate's stats when they change their name?": "players"}
        for question, page in cases.items():
            with self.subTest(question):
                reply = self.answer(question)
                self.assertEqual(reply.kind, "guide")
                self.assertEqual(reply.links[0][0], page)
                self.assertIn(reply.links[0][0], PAGES)

    def test_taking_the_stats_somewhere_is_about_the_app(self):
        """Asks to export, share, send or sync, and whether the data is private: the page that does it, even
        when they name a stat; "my share of the kills" is still a stat."""
        cases = {"share my stats with my team": "export", "download the season as excel": "export",
                 "export operators": "export", "share my K/D with the team": "export",
                 "send matches to my coach": "export", "export my profile": "players",
                 "how do I make a player card": "players", "send the scouting report to discord": "matchday",
                 "sync my stats to another pc": "devices", "is my data private": "privacy",
                 "can the developers see my stats": "privacy", "are my replays uploaded": "privacy"}
        for question, page in cases.items():
            with self.subTest(question):
                reply = self.answer(question)
                self.assertEqual((reply.kind, reply.links[0][0]), ("guide", page))
        for question in ("what's my share of the kills", "my k/d", "who has the most kills"):
            with self.subTest(question):
                self.assertEqual(self.answer(question).kind, "stats")

    def test_more_of_the_app_found(self):
        """Pages with no guide before, how-tos that read as a stat, and a page's name on its own."""
        cases = {"how do i use the replay viewer": "replay", "how do i watch a round": "replay",
                 "heat maps": "heatmaps", "how do I make a team board": "board", "how do I add my teammates": "dashboard",
                 "how do i back up my stats": "privacy", "where are my stats saved": "privacy",
                 "delete all my data": "privacy", "how do i mark a match as a scrim": "history",
                 "can i use this on my phone": "download", "does it work on mac": "download",
                 "match history": "history", "operator analytics": "operators", "players": "players",
                 "team hub": "team", "dashboard": "dashboard"}
        for question, page in cases.items():
            with self.subTest(question):
                reply = self.answer(question)
                self.assertEqual((reply.kind, reply.links[0][0]), ("guide", page))
        for question in ("how do i do on bank", "players with the most kills", "how many kills do i have"):
            with self.subTest(question):
                self.assertEqual(self.answer(question).kind, "stats")

    def test_a_ranking_isnt_mistaken_for_the_league_page(self):
        self.assertEqual(self.answer("where do I rank in my league").kind, "stats")

    def test_next_milestones(self):
        import player_profile

        ahead = [m.text for m in player_profile.milestones(self.db, self.db.me())]
        reply = self.answer("what are my next milestones?")
        self.assertEqual(reply.text, "Your next milestones, over every match you are in:\n"
                         + "\n".join(f"- {line}" for line in ahead))
        self.assertTrue(self.answer("how am I doing on my goals").text.endswith(
            "**Next milestones**\n" + "\n".join(f"- {line}" for line in ahead)))
        self.assertTrue(self.answer("Kanto's next milestone").text.startswith("Kanto's next milestones, over every"))

    def test_analysis_of_me_another_player_a_team_and_a_match(self):
        from ask_engine import team_summary

        mine = self.answer("analyze my stats")
        self.assertEqual(mine.kind, "analysis")
        self.assertIn("Strengths", mine.text)
        self.assertIn("What to work on", mine.text)
        self.assertEqual(mine.columns, ["Stat", "Fabian", "Average"])
        focus = self.answer("what should I work on?")
        self.assertNotIn("**Strengths**", focus.text)  # only what to work on
        # and the Coach's: gaps in their own matches, each with what it's over, and a link to the rounds behind them
        self.assertIn("**From the Coach**", focus.text)
        self.assertIn("(28 of 69 rounds)", focus.text)
        self.assertNotIn("**From the Coach**", mine.text)  # the full analysis links to it instead
        self.assertEqual(focus.links[0][0], "coach")
        self.assertEqual(mine.links[0][2], {"player": self.db.key_of(self.db.me())})
        self.assertIn("Sacri's analysis", self.answer("analyze Sacri").text)
        team = self.answer("analyze my team")
        self.assertIn("Lakeside Varsity: team analysis", team.text)
        self.assertIn("**Opening duels won 63%**", team.text)  # the demo team wins most first fights
        s = team_summary(self.db, [self.db.me()], 1)
        with mock.patch("assistant.team_summary", return_value={**s, "first_rounds": 8, "first_rounds_won": 2}):
            self.assertIn("**First rounds won 25%**. The other team takes the map's first round too often",
                          self.answer("analyze my team").text.split("What to work on")[1])
        self.assertEqual(team.columns[0], "Player")
        match = self.answer("analyze my last match")
        self.assertIn("Border", match.text)
        self.assertIn("You lost **5–7**", match.text)

    def test_more_stats_than_ask(self):
        self.assertIn("losing streak", self.answer("what's my win streak").text)
        self.assertIn("You last played against **Metro Tech** on", self.answer("when did I last play?").text)
        duo = self.answer("who do I win most with")
        self.assertIn("You win most with", duo.text)
        self.assertEqual(duo.columns, ["Teammate", "Matches", "Record", "Win %"])

    def test_small_talk_and_arithmetic(self):
        self.assertEqual(self.answer("hey").kind, "smalltalk")
        self.assertEqual(self.answer("thanks!").kind, "smalltalk")
        self.assertEqual(self.answer("2 + 2 * 3").text, "**8**")
        self.assertIsNone(answer_anything("__import__('os')", self.db).answer)  # nothing is evaluated
        self.assertEqual(self.answer("2^10").text, "**1024**")

    def test_arithmetic_too_big_is_turned_down_at_once(self):
        """A power of a power of a power, a dozen characters, isn't worked out: it would take minutes."""
        for question in ("(((10^100)^100)^100)^100", "((((99^99)^99)^99)^99)", "9^9^9^9", "10^301", "(10^200)*(10^200)"):
            with self.subTest(question):
                started = time.monotonic()
                self.assertIsNone(assistant._arithmetic(question))
                self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(assistant._arithmetic("(10^100)^2"), 1e200)
        self.assertEqual(assistant._arithmetic("0.5^-10"), 1024)
        self.assertIsNone(assistant._arithmetic("(-8)^0.5"))  # not a real number

    def test_what_it_cant_answer_is_still_answered_and_can_be_reported(self):
        for question in ("what's the weather like", "asdkjh qwe", "how many teabags do I have"):
            with self.subTest(question):
                reply = self.answer(question)
                self.assertFalse(reply.answered)
                self.assertTrue(reply.text)
                self.assertEqual(len(reply.suggestions), 3)  # questions close to it
        self.assertIn("teabags", self.answer("how many teabags do I have").text)

    def test_a_guide_it_doesnt_have_says_so_and_shows_the_stats(self):
        reply = self.answer("how do I play Bank")
        self.assertFalse(reply.answered)
        self.assertIn("map guides", reply.text)
        self.assertIn("Bank", reply.text)

    def test_with_no_matches_it_says_how_to_start(self):
        with StatsDB(":memory:") as empty:
            reply = answer_anything("analyze my stats", empty)
            self.assertEqual(reply.kind, "guide")
            self.assertIn("no matches in your stats yet", reply.text)
            self.assertEqual(answer_anything("what is KOST", empty).kind, "define")
            self.assertEqual(answer_anything("", empty).kind, "empty")

    def test_this_page(self):
        reply = answer_anything("what does this page do?", self.db, page="history")
        self.assertEqual(reply.links, [("history", "Open Match History")])
        for page in PAGES:
            self.assertTrue(starters(page))


class TestMoreAnswers(unittest.TestCase):
    """Questions the Ask engine alone got wrong or couldn't answer."""

    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def text(self, question: str) -> str:
        return answer_anything(question, self.db, now=NOW).text

    def test_a_stat_with_a_filter_is_a_question_not_a_definition(self):
        self.assertTrue(self.text("what is our trade kills when we won").startswith("Your team has"))
        self.assertTrue(self.text("what is the team's rating when we won").startswith("Your team"))

    def test_whose(self):
        self.assertTrue(self.text("everyone's headshot percentage on Bank").startswith("Everyone's"))
        self.assertTrue(self.text("the team's aces").startswith("Your team"))
        self.assertEqual(self.text("how many matches have we won"), "Your team has 6 wins over 12 matches.")
        self.assertTrue(self.text("what's our record").startswith("Your team is 6–6"))

    def test_ban_or_pick_a_map(self):
        self.assertTrue(self.text("which map should we ban").startswith("Ban **Kafe Dostoyevsky**"))
        self.assertTrue(self.text("which map should we pick").startswith("Pick **Bank**"))
        self.assertIn("matchday", [page for page, _ in answer_anything("which map should we ban", self.db).links])
        self.assertTrue(answer_anything("how does the map veto work", self.db).text.startswith("**Match day**"))

    def test_when_i_play_best(self):
        self.assertIn("Evening", self.text("do I play better in the evening"))
        day = answer_anything("which day do I play best", self.db, now=NOW)
        self.assertIn("Thursdays", day.text)
        self.assertEqual(day.columns[0], "When")
        # a date, not the day of the week
        self.assertEqual(answer_anything("which day did I get the most kills", self.db, now=NOW).answer.columns[0],
                         "Day")

    def test_consistency_and_improvement(self):
        self.assertIn("consistent", self.text("how consistent am I"))
        self.assertIn("has improved the most", self.text("who's improving the most"))

    def test_averages_per_match(self):
        self.assertEqual(self.text("my average kills per game"), "You average **8.2 kills** per match (98 over 12 matches).")
        self.assertTrue(self.text("Sacri's average deaths per match").startswith("Sacri averages"))

    def test_a_ranking_where_nobody_has_any(self):
        self.assertEqual(self.text("who has the most aces"), "Nobody has any aces yet.")


class TestRepliesAreMarkdown(unittest.TestCase):
    """A reply's text is Markdown, drawn as it is: its bold shows as bold, while the names in it and the Ask
    engine's words show as written ("_Kanto_" isn't an italic Kanto)."""

    NAME = "_Kanto_"

    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        roster = [cls.NAME if n == "Kanto" else n for n in demo_season.ROSTER]
        with cls.db.adding_many():
            for folder, match in demo_season.season().items():
                match = json.loads(json.dumps(match).replace('"Kanto"', json.dumps(cls.NAME)))
                cls.db.import_match(folder, match, files=len(match["rounds"]), players=roster)
        cls.db.save_roster(demo_season.TEAM, roster)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def answer(self, question: str):
        return answer_anything(question, self.db, now=NOW)

    def test_names_are_escaped_and_bold_is_not(self):
        for question in ("who do I win most with", "who should I bench", "what should our lineup be",
                         "who has improved the most", "analyze _Kanto_", "analyze my team", "How is _Kanto_ doing?",
                         "_Kanto_'s win streak", "who has the most kills in a round", "who is on my team"):
            with self.subTest(question=question):
                text = self.answer(question).text
                self.assertNotIn(self.NAME, text.replace(md(self.NAME), ""))  # every mention escaped
                self.assertNotIn("\\*", text)  # an escaped asterisk: bold that would show its stars

    def test_the_name_is_in_the_reply(self):
        self.assertIn(md(self.NAME), self.answer("How is _Kanto_ doing?").text)
        self.assertIn(f"**{md(self.NAME)}**", self.answer("analyze my team").text + self.answer("who do I win most with").text)

    def test_the_reply_is_drawn_as_it_is(self):
        def draw(message):
            from assistant_ui import show_reply
            show_reply(message)

        reply = self.answer("who do I win most with")
        at = AppTest.from_function(draw, args=(as_message(reply),)).run()
        self.assertEqual(at.markdown[0].value, reply.text)
        self.assertTrue(reply.text.startswith("You win most with **"))

    def test_a_report_summary_shows_names_as_written(self):
        summary = self.answer("How is _Kanto_ doing?").summary()
        self.assertIn("Kanto", summary)
        self.assertNotIn("\\", summary)


class TestEverydayQuestions(unittest.TestCase):
    """Questions people really ask, each sent where it belongs: found in a sweep where they were answered
    the wrong way round ("who should I bench?" named the best player), without what was asked ("did we win
    our last match?"), or not at all ("how was September?")."""

    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)
        cls.now = datetime(2026, 10, 12)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def answer(self, question: str):
        return answer_anything(question, self.db, now=self.now)

    def test_bench_names_the_lowest_eps(self):
        reply = self.answer("who should I bench")
        lowest = min(reply.rows, key=lambda r: r["EPS"])
        self.assertIn(f"**{lowest['Player']}** has had the lowest EPS", reply.text)
        self.assertEqual(self.answer("who is the weakest link on our team").text, reply.text)

    def test_lineup_is_the_best_five_by_eps(self):
        reply = self.answer("what should our lineup be?")
        self.assertEqual([r["EPS"] for r in reply.rows], sorted((r["EPS"] for r in reply.rows), reverse=True))
        five = ["you" if r["Player"].casefold() == self.db.me().casefold() else r["Player"] for r in reply.rows[:5]]
        self.assertTrue(reply.text.startswith(f"On the numbers, your strongest five by EPS: **{', '.join(five[:4])} "
                                              f"and {five[4]}**."), reply.text)
        self.assertEqual(self.answer("who should start").text, reply.text)
        self.assertIn("win most with", self.answer("who should I play with").text)  # a duo, not the five

    def test_slump_leads_with_the_biggest_drop(self):
        reply = self.answer("who's in a slump")
        self.assertEqual(reply.rows[0]["Change"], min(r["Change"] for r in reply.rows))
        self.assertIn("dropped the most", reply.text)
        self.assertIn("improved the most", self.answer("who is improving").text)

    def test_last_match_result(self):
        for question in ("did we win our last match", "how did our last match go", "how was the match",
                         "did I win last game"):
            with self.subTest(question):
                self.assertIn("and lost (5–7)", self.answer(question).text)  # the demo's last: lost 5-7 on Border

    def test_how_was_a_period(self):
        self.assertIn("from Sep 1 to Sep 30", self.answer("how was September").text)
        self.assertIn("since Oct 1", self.answer("how was this month").text)
        self.assertEqual(self.answer("how is the weather").kind, "fallback")

    def test_about_the_app(self):
        for question in ("who made this app", "who developed this"):
            with self.subTest(question):
                self.assertEqual(self.answer(question).text.splitlines()[0], "**About R6 Match Stats**")
        for question in ("what's new", "What's new?", "what changed in this update", "changelog"):
            with self.subTest(question):  # this version's (welcome.WHATS_NEW)
                self.assertTrue(self.answer(question).text.startswith("**What's new in "), question)
        self.assertEqual(self.answer("is my data uploaded anywhere").text.splitlines()[0], "**Your data**")
        self.assertEqual(self.answer("help").text.splitlines()[0], "**The assistant**")
        for question in ("who built the best record", "who made the most kills"):  # stats, not the app
            with self.subTest(question):
                self.assertEqual(self.answer(question).kind, "stats")

    def test_round_situations(self):
        """Post-plant, retakes and man down: your side's numbers, the one asked about first."""
        from ask_engine import fmt, rate, situation_table, team_summary

        s = team_summary(self.db, [self.db.me()], 1)
        reply = self.answer("how often do we win when we plant")
        self.assertTrue(reply.text.startswith("After planting, "), reply.text)
        self.assertIn(f"({s['post_plant_won']} of {s['post_plant']})", reply.text)
        self.assertTrue(self.answer("retake percentage").text.startswith("After the other team planted, "))
        self.assertIn(f"({s['retakes_won']} of {s['retakes']})", self.answer("our retakes").text)
        self.assertTrue(self.answer("how do we do man down").text.startswith("Down 2+ players, "))
        self.assertTrue(self.answer("plant rate").text.startswith("On attack, "))
        self.assertEqual(reply.table[1], situation_table(s))  # the table Team Analytics shows
        # after the opening duel: the duel won or lost, never the match ("when we lose" isn't "in our losses")
        for question in ("how often do we win after the opening kill", "round win % after first blood",
                         "do we win rounds when we lose the opening duel"):
            with self.subTest(question):
                opening = self.answer(question)
                self.assertRegex(opening.text, r"^[^:]+ won the opening duel in ")
                self.assertIn(f"({s['first_blood']} of {s['first_blood'] + s['first_death']}) of rounds", opening.text)
                lost = fmt(rate(s["first_death_won"], s["first_death"]), "pct")
                self.assertIn(f"after losing it, Lakeside Varsity won {lost} ({s['first_death_won']} of "
                              f"{s['first_death']})", opening.text)
        self.assertTrue(self.answer("my opening duel %").text.startswith("Your opening duel win rate is"))  # a player's
        self.assertIn("Opening duel: won it", [r["Situation"] for r in reply.table[1]])
        # the round after a lost one, and after a won one ("after losing a round" isn't "in our losses")
        for question in ("do we bounce back after losing a round", "how often do we win after a lost round",
                         "our momentum", "win % when we lose a round", "what's our round win rate after a loss"):
            with self.subTest(question):
                momentum = self.answer(question)
                self.assertTrue(momentum.text.startswith("After a lost round, "), momentum.text)
                self.assertIn(f"won the next {fmt(rate(s['after_loss_won'], s['after_loss']), 'pct')} "
                              f"({s['after_loss_won']} of {s['after_loss']}); after a won round, ", momentum.text)
        self.assertIn("After a lost round: won the next", [r["Situation"] for r in reply.table[1]])
        self.assertTrue(self.answer("how often do we win after winning a round").text.startswith(
            f"After a won round, Lakeside Varsity won the next {fmt(rate(s['after_win_won'], s['after_win']), 'pct')} "
            f"({s['after_win_won']} of {s['after_win']}); after a lost round, "))
        # the map's first round, then the maps won after winning and after losing it (not "in our losses")
        first = f"{fmt(rate(s['first_rounds_won'], s['first_rounds']), 'pct')} ({s['first_rounds_won']} of " \
                f"{s['first_rounds']})"
        lost = s["first_rounds"] - s["first_rounds_won"]
        maps = {"winning": f"{fmt(rate(s['first_won_maps_won'], s['first_rounds_won']), 'pct')} "
                           f"({s['first_won_maps_won']} of {s['first_rounds_won']})",
                "losing": f"{fmt(rate(s['first_lost_maps_won'], lost), 'pct')} ({s['first_lost_maps_won']} of {lost})"}
        self.assertEqual(self.answer("how do we do after losing the first round").text,
                         f"After losing the first round, Lakeside Varsity won {maps['losing']} of those maps; after "
                         f"winning it, {maps['winning']}. Lakeside Varsity won the first round on {first} of maps.")
        for question in ("our first round win rate", "round 1 win %", "how often do we win the first round",
                         "do we usually win the map when we take the first round"):
            with self.subTest(question):
                self.assertIn(f"Lakeside Varsity won the first round on {first} of maps.", self.answer(question).text)
        self.assertTrue(self.answer("when we win the opening round do we win the map").text.startswith(
            f"After winning the first round, Lakeside Varsity won {maps['winning']} of those maps; "))
        self.assertIn("First round: won it", [r["Situation"] for r in reply.table[1]])
        self.assertNotIn("first round", self.answer("my kills in the first round").text)  # a player's, not a team's
        self.assertIn("After a lost round, ", self.answer("our round situations").text)
        self.assertEqual(self.answer("what is momentum").kind, "define")
        # matches added before opening duels were counted: how to count theirs, only when it's about them
        with mock.patch("ask_engine.team_summary", return_value={**s, "maps_without_openings": 2}):
            self.assertIn("2 matches here were added before opening duels were counted: count theirs in one click "
                          "on Team Analytics.", self.answer("do we win after the opening kill").answer.notes)
            self.assertNotIn("opening", " ".join(self.answer("our retakes").answer.notes))
        self.assertEqual(self.answer("what is a retake").kind, "define")
        self.assertTrue(self.answer("how many clutch situations did I win").text.startswith("You have 1 clutch"))
        self.assertEqual(self.answer("how many plants do I have").text[:12], "You have 4 p"[:12])

    def test_tell_me_is_who_asks(self):
        """"Tell me about Sacri": the "me" asking isn't whose stats, so it's Sacri's, not you against Sacri."""
        self.assertTrue(self.answer("tell me about Sacri").text.startswith("Sacri: "))
        self.assertTrue(self.answer("show me my K/D").text.startswith("Your K/D is "))
        self.assertIn("vs", self.answer("show me Sacri vs me").text)

    def test_second_sweep(self):
        """More everyday questions, each sent where it belongs."""
        from ask_engine import team_summary

        self.assertIn("played the most matches", self.answer("who plays the most matches").text)
        self.assertIn("most played operator", self.answer("what's Fabian's main").text)
        for question in ("ban suggestion", "what should we pick", "our map pool"):
            with self.subTest(question):
                self.assertRegex(self.answer(question).text, r"^(Ban|Pick) \*\*")
        self.assertTrue(self.answer("best attack map").text.startswith("Your best map on attack by "))
        self.assertEqual(self.answer("open players page").text.splitlines()[0], "**Players**")
        self.assertEqual(self.answer("go to charts").links, [("charts", "Open Charts")])
        # rounds are counted as rounds, matches as matches
        s = team_summary(self.db, [self.db.me()], 1)
        self.assertIn(f"{s['rounds_won']} rounds won over {s['rounds']} rounds", self.answer("how many rounds have we won").text)
        self.assertIn("6 wins over 12 matches", self.answer("how many matches did we win").text)

    def test_the_last_match_score_is_from_your_side(self):
        from assistant import _last_played

        last = self.db.match_list(self.db.me())[0]
        with mock.patch.object(self.db, "match_list", return_value=[{**last, "team": 1, "score0": 7, "score1": 5}]):
            self.assertIn("(5–7)", _last_played("when did I last play", self.db, Vocab.from_db(self.db)).text)


class TestNeverCrashes(unittest.TestCase):
    """Random and hostile input never raises, always gets words back, and charts always draw."""

    def setUp(self):
        # a chart reads the appearance saved beside the stats database: throwaway ones, never this PC's real ones
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        for patch in (mock.patch.object(season_stats, "DEFAULT_DB_PATH", folder / "stats.db"),
                      mock.patch("branding.DEFAULT_DB_PATH", folder / "stats.db"),
                      mock.patch.dict(os.environ, {"LOCALAPPDATA": str(folder)})):
            patch.start()
            self.addCleanup(patch.stop)

    def test_random_questions(self):
        import random

        from chart_engine import build, parse
        from chart_view import altair_chart
        rng = random.Random(11)
        words = ("my our Sacri Sens BC Lakeside Varsity K/D kills EPS KOST aces clutches win rate best worst top 5 "
                 "most over time per week by map by operator on attack defense Bank Thorn ranked scrims last 3 "
                 "matches since Sep 20 vs compare analyze chart pie heatmap scatter histogram box how what who "
                 "which why ? % 0 -1 999999999999999999999 ; DROP TABLE matches -- <b> 🙂 Jäger").split()
        hostile = ["", "?", "a" * 3000, "\x00", "' OR 1=1 --", "my kills in my last 10000000000000000000000 matches",
                   "last 99999999 weeks", "9" * 400 + "+1", "2**99999", "10/0", "compare me and me", "and?", "why?"]
        with StatsDB(":memory:") as db, StatsDB(":memory:") as empty:
            demo_season.load(db)
            vocab = Vocab.from_db(db)
            chat = Conversation()
            for q in hostile + [" ".join(rng.choice(words) for _ in range(rng.randint(1, 10))) for _ in range(300)]:
                with self.subTest(q=q[:60]):
                    self.assertTrue(answer_anything(q, db, now=NOW).text.strip())
                    self.assertTrue(answer_anything(q, empty, now=NOW).text.strip())
                    self.assertTrue(chat.reply(q, db, now=NOW).text.strip())
                    chart = build(parse(q, vocab, NOW), db, vocab)
                    if chart.ok:
                        altair_chart(chart).to_dict()


class TestConversation(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def test_follow_ups(self):
        chat = Conversation()
        self.assertEqual(chat.reply("my K/D on Bank", self.db, now=NOW).text, "Your K/D is 1.20 over 2 matches on Bank.")
        defense = chat.reply("what about on defense?", self.db, now=NOW)
        self.assertEqual(defense.resolved, "my K/D on Bank on defense")
        self.assertIn("on defense", defense.text)
        other = chat.reply("and Sacri?", self.db, now=NOW)
        self.assertTrue(other.text.startswith("Sacri's K/D"))
        attack = chat.reply("how does he do on attack", self.db, now=NOW)
        self.assertEqual(attack.resolved, "how does Sacri do on attack")
        self.assertIn("Sacri", chat.reply("why?", self.db).text)
        kills = chat.reply("kills instead", self.db, now=NOW)
        self.assertIn("kills", kills.text)
        self.assertIn("Sacri", kills.text)
        self.assertEqual(chat.reply("more", self.db).links, [("ask", "Open it on Ask")])

    def test_a_new_name_replaces_the_old_one(self):
        """"What about against Harbor State?" is instead of Metro Tech, not as well; the same for maps and
        operators, and "the easiest" after "the hardest"."""
        chat = Conversation()
        chat.reply("my K/D vs Metro Tech", self.db, now=NOW)
        other = chat.reply("what about against Harbor State?", self.db, now=NOW)
        self.assertNotIn("Metro Tech", other.resolved)
        self.assertTrue(other.text.endswith("against Harbor State."), other.text)
        chat = Conversation()
        chat.reply("my K/D as Thorn", self.db, now=NOW)
        self.assertTrue(chat.reply("and as Solis?", self.db, now=NOW).text.endswith(" as Solis."))
        chat = Conversation()
        chat.reply("which opponent is the hardest", self.db, now=NOW)
        self.assertIn("easiest opponent", chat.reply("and the easiest?", self.db, now=NOW).text)

    def test_he_is_the_player_the_answer_named(self):
        """"Who should I bench?" names a player: "analyze him" is about them, not you."""
        chat = Conversation()
        bench = chat.reply("who should I bench", self.db, now=NOW)
        low = min(bench.rows, key=lambda r: r["EPS"])["Player"]
        self.assertEqual(chat.reply("analyze him", self.db, now=NOW).resolved, f"analyze {low}")

    def test_a_question_after_an_analysis_isnt_the_analysis_again(self):
        """"Analyze Kanto" then "and his worst map?" is Kanto's worst map, not his whole analysis a second time;
        a team's the same, and "my" after someone else's analysis is still you."""
        for first, then, resolved, starts in [
                ("analyze Kanto", "and his worst map?", "Kanto's worst map", "Kanto's worst map"),
                ("analyze Kanto", "what about his K/D?", "Kanto's K/D", "Kanto's K/D is"),
                ("analyze Kanto", "and my worst map?", "my worst map", "Your worst map"),
                ("analyze my stats", "and my worst map?", "my worst map", "Your worst map"),
                ("analyze Lakeside Varsity", "and their best map?", "Lakeside Varsity best map",
                 "Lakeside Varsity's best map")]:
            chat = Conversation()
            chat.reply(first, self.db, now=NOW)
            reply = chat.reply(then, self.db, now=NOW)
            self.assertEqual(reply.resolved, resolved)
            self.assertTrue(reply.text.startswith(starts), (first, then, reply.text[:80]))
        chat = Conversation()
        chat.reply("analyze Kanto", self.db, now=NOW)
        self.assertEqual(chat.reply("and Sacri?", self.db, now=NOW).resolved, "Sacri analyze")  # another analysis

    def test_a_tie_is_a_tie(self):
        answer = Conversation().reply("compare me and Sacri on Bank", self.db, now=NOW)
        self.assertEqual(answer.text, "You and Sacri are level on K/D: 1.20 each.")

    def test_a_new_question_isnt_read_as_a_follow_up(self):
        chat = Conversation()
        chat.reply("my K/D on Bank", self.db, now=NOW)
        reply = chat.reply("Who has the most clutches?", self.db, now=NOW)
        self.assertEqual(reply.resolved, "")
        self.assertEqual(chat.reply("Sens", self.db, now=NOW).resolved, "")  # a name alone: how they're doing

    def test_the_memory_is_plain_values(self):
        state = {}
        Conversation(state).reply("analyze Sacri", self.db)
        json.dumps(state)  # the Session can keep it
        self.assertEqual(state["last_player"], "Sacri")


class TestKnowledge(unittest.TestCase):

    def test_every_guide_links_to_a_real_tab(self):
        for topic in kb.GUIDE:
            with self.subTest(topic.key):
                self.assertTrue(topic.page is None or topic.page in PAGES)
                self.assertTrue(topic.words and topic.text)

    def test_keys_are_unique(self):
        keys = [t.key for t in kb.GUIDE + kb.GLOSSARY]
        self.assertEqual(len(keys), len(set(keys)))

    def test_a_question_that_isnt_a_definition(self):
        self.assertIsNone(kb.define("my KOST over time"))
        self.assertIsNone(kb.guide("my best map"))


class TestReports(unittest.TestCase):

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)

    def test_saved_newest_first_and_the_same_question_once(self):
        qr.save_report(self.folder, qr.new_report("How many teabags?", where="Ask"))
        qr.save_report(self.folder, qr.new_report("my clutch rate", where="Assistant", comment="a percentage"))
        qr.save_report(self.folder, qr.new_report("how many TEABAGS?", where="Assistant"))
        reports = qr.load_reports(self.folder)
        self.assertEqual([r["question"] for r in reports], ["how many TEABAGS?", "my clutch rate"])
        qr.delete_report(self.folder, reports[0]["id"])
        self.assertEqual([r["question"] for r in qr.load_reports(self.folder)], ["my clutch rate"])

    def test_a_damaged_file_loses_only_the_damaged_lines(self):
        qr.save_report(self.folder, qr.new_report("one"))
        with open(self.folder / qr.REPORTS_FILE, "a", encoding="utf-8") as file:
            file.write('{not json\n[1, 2]\n{"question": 5}\n{"question": ""}\n')
        self.assertEqual([r["question"] for r in qr.load_reports(self.folder)], ["one"])
        qr.save_report(self.folder, qr.new_report("two"))  # and saving the next one goes as ever
        self.assertEqual([r["question"] for r in qr.load_reports(self.folder)], ["two", "one"])
        self.assertEqual(qr.load_reports(self.folder / "missing"), [])
        self.assertEqual(qr.load_reports(None), [])

    def test_the_github_issue_is_filled_in(self):
        report = qr.new_report("How many teabags do I have?", answer="I couldn't work that one out.",
                               where="Assistant", page="history", comment="Count them please", version="1.6.5")
        url = urlparse(qr.issue_url(report, "julio208920/r6-dissect"))
        self.assertEqual(url.netloc + url.path, "github.com/julio208920/r6-dissect/issues/new")
        query = parse_qs(url.query)
        self.assertEqual(query["title"], ["Ask couldn't answer: How many teabags do I have?"])
        self.assertEqual(query["labels"], [qr.ISSUE_LABEL])
        body = query["body"][0]
        for text in ("> How many teabags do I have?", "Count them please", "Assistant (on history)", "1.6.5"):
            self.assertIn(text, body)

    def test_every_line_of_an_answer_is_quoted(self):
        report = qr.new_report("my K/D\nby map", answer="| Map | K/D |\n|---|---|\n| Bank | 1.20 |\n\nMore below.")
        body = qr.issue_body(report)
        self.assertIn("> my K/D\n> by map\n", body)
        self.assertIn("> | Map | K/D |\n> |---|---|\n> | Bank | 1.20 |\n>\n> More below.\n", body)

    def test_long_reports_are_cut_short(self):
        report = qr.new_report("x" * 5000, comment="y" * 5000)
        self.assertEqual(len(report["question"]), 1000)
        self.assertLess(len(qr.issue_url(report, "o/r")), 9000)
        self.assertTrue(qr.issue_title(report).endswith("…"))


class TestSettings(unittest.TestCase):

    def test_settings_are_kept_side_by_side(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertTrue(desktop_settings.setting(folder, "assistant"))
            desktop_settings.save_setting(folder, "assistant", False)
            desktop_settings.save_launch_chime(folder, False)
            self.assertFalse(desktop_settings.setting(folder, "assistant"))
            self.assertFalse(desktop_settings.launch_chime_enabled(folder))
            desktop_settings.save_setting(folder, "assistant", True)
            self.assertTrue(desktop_settings.setting(folder, "assistant"))
            self.assertFalse(desktop_settings.launch_chime_enabled(folder))


class TestPanel(unittest.TestCase):
    """The panel on every page, with the demo season."""

    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        self.data = Path(folder) / "R6MatchStats"
        for patch in (mock.patch.object(season_stats, "DEFAULT_DB_PATH", Path(folder) / "stats.db"),
                      mock.patch.object(replay_parser, "find_replay_folders", return_value=[]),
                      mock.patch("rosters.update_on_launch"),
                      mock.patch("app_info.latest_releases", return_value={"stable": None, "beta": None}),
                      mock.patch("app_info.is_loopback", return_value=True),  # on this PC: reports are saved
                      mock.patch.dict(os.environ, {"LOCALAPPDATA": folder})):
            patch.start()
            self.addCleanup(patch.stop)

    def start(self) -> AppTest:
        at = AppTest.from_file(APP, default_timeout=60)
        at.query_params["demo"] = "1"
        return at.run()

    def chat(self, at: AppTest) -> list[dict]:
        return at.session_state["assistant_chat"] if "assistant_chat" in at.session_state else []

    def test_ask_it_change_tabs_and_the_conversation_stays(self):
        at = self.start()
        self.assertFalse(at.exception)
        at.button(key="assistant_launch").click().run()
        self.assertTrue(at.session_state["assistant_open"])
        at.chat_input(key="assistant_input").set_value("analyze my stats").run()
        self.assertFalse(at.exception)
        chat = self.chat(at)
        self.assertEqual([m["role"] for m in chat], ["user", "assistant"])
        self.assertEqual(chat[1]["kind"], "analysis")
        at.chat_input(key="assistant_input").set_value("what about on defense?").run()
        at.switch_page("history.py").run()
        self.assertFalse(at.exception)
        self.assertEqual(len(self.chat(at)), 4)
        self.assertTrue(at.session_state["assistant_open"])  # still open on the new tab
        self.assertTrue(any(b.key == "assistant_close" for b in at.button))

    def test_a_starter_question_and_clearing(self):
        at = self.start()
        at.button(key="assistant_launch").click().run()
        at.button(key="assistant_start_0").click().run()
        self.assertEqual(self.chat(at)[0]["text"], starters("dashboard")[0])
        at.button(key="assistant_clear").click().run()
        self.assertEqual(self.chat(at), [])

    def test_report_from_the_chat(self):
        at = self.start()
        at.button(key="assistant_launch").click().run()
        at.chat_input(key="assistant_input").set_value("what's the weather like").run()
        at.button(key="assistant_report_1_button").click().run()
        at.text_area(key="assistant_report_1_comment").input("Not about R6, fine")
        at.button(key="FormSubmitter:assistant_report_1_form-Save report").click().run()
        self.assertFalse(at.exception)
        [report] = qr.load_reports(self.data)
        self.assertEqual((report["question"], report["where"], report["comment"]),
                         ("what's the weather like", "Assistant", "Not about R6, fine"))

    def test_turned_off_it_is_gone_everywhere(self):
        at = self.start()
        at.toggle(key="assistant_toggle").set_value(False).run()
        self.assertFalse([b for b in at.button if b.key == "assistant_launch"])
        at.switch_page("ask.py").run()
        self.assertFalse([b for b in at.button if b.key == "assistant_launch"])

    def test_the_windows_app_remembers_it_off(self):
        with mock.patch.dict(os.environ, {"R6_DESKTOP": "1"}):
            at = self.start()
            at.toggle(key="assistant_toggle").set_value(False).run()
        self.assertFalse(desktop_settings.setting(self.data, "assistant"))

    def test_the_ask_page_answers_anything_and_reports(self):
        at = self.start()
        at.switch_page("ask.py").run()
        at.text_input(key="ask_question").set_value("how many teabags do I have")
        at.button(key="FormSubmitter:ask_form-Ask").click().run()
        self.assertFalse(at.exception)
        self.assertTrue(any("teabags" in i.value for i in at.info))
        at.button(key="ask_report_button").click().run()
        at.button(key="FormSubmitter:ask_report_form-Save report").click().run()
        self.assertEqual(qr.load_reports(self.data)[0]["question"], "how many teabags do I have")
        self.assertTrue(any("saved on this computer" in s.value for s in at.success))
        self.assertTrue(any("Reported questions" in e.label for e in at.expander))
        at.text_input(key="ask_question").set_value("analyze my team")
        at.button(key="FormSubmitter:ask_form-Ask").click().run()
        self.assertTrue(any("team analysis" in m.value for m in at.markdown))


    def test_a_report_the_disk_wont_take_is_kept_for_the_session_and_listed(self):
        at = self.start()
        at.switch_page("ask.py").run()
        at.text_input(key="ask_question").set_value("how many teabags do I have")
        at.button(key="FormSubmitter:ask_form-Ask").click().run()
        at.button(key="ask_report_button").click().run()
        with mock.patch("assistant_ui.save_report", side_effect=PermissionError(13, "Permission denied")):
            at.button(key="FormSubmitter:ask_report_form-Save report").click().run()
        self.assertFalse(at.exception)
        self.assertEqual(qr.load_reports(self.data), [])
        self.assertTrue(any("kept until you close the app" in s.value for s in at.success))
        self.assertTrue(any(e.label == "Reported questions (1)" for e in at.expander))

if __name__ == "__main__":
    unittest.main()
