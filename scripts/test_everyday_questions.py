"""Everyday questions that got the wrong answer when asked about real replays: each test is one of them."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import assistant_knowledge as kb
import demo_season
import player_profile
from ask_engine import Vocab, ask, interpret, my_team, team_summary
from assistant import Conversation, answer_anything
from stats_db import StatsDB, nice_day, nice_time


class TestEverydayQuestions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)
        cls.vocab = Vocab.from_db(cls.db)
        cls.mine = [m for m in cls.db.match_list(cls.vocab.me) if m.get("player")]  # newest first

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def answer(self, question):
        return answer_anything(question, self.db).text

    def test_when_did_we_last_play_a_map(self):  # was: the last match, on any map
        newest = self.mine[0]
        other = next(m for m in self.mine if m["map"] != newest["map"])
        reply = self.answer(f"when did we last play {other['map']}?")
        self.assertIn(nice_time(other["played_at"]), reply)
        self.assertIn(f"on {other['map']}", reply)

    def test_what_map_did_we_play_last(self):  # was: your best map
        self.assertIn(f"on {self.mine[0]['map']}", self.answer("what map did we play last?"))

    def test_show_my_losses_lists_them(self):  # was: how many
        answer = ask("show my losses", self.db, vocab=self.vocab)
        losses = [m for m in self.mine if m["won"] == 0]
        self.assertEqual(answer.query.kind, "matches")
        self.assertEqual(len(answer.rows), len(losses))
        self.assertTrue(answer.headline.startswith(f"Your {len(losses)} loss"), answer.headline)
        self.assertEqual(ask("how many losses do I have", self.db, vocab=self.vocab).query.kind, "count")

    def test_how_many_headshots_is_a_count(self):  # was: the headshot rate
        answer = ask("how many headshots did I get?", self.db, vocab=self.vocab)
        self.assertEqual(answer.query.metrics, ["headshots"])
        total = self.db.query("SELECT SUM(headshots) AS n FROM match_players WHERE player_key = ?",
                              [self.vocab.me])[0]["n"]
        self.assertEqual(answer.rows[0]["Headshots"], total)
        self.assertEqual(ask("my headshot rate", self.db, vocab=self.vocab).query.metrics, ["hs"])

    def test_the_ace_is_a_five_kill_round(self):  # was: the operator Ace
        for question in ("who got the ace?", "did anyone get an ace?"):
            query = ask(question, self.db, vocab=self.vocab).query
            self.assertEqual((query.metrics, query.operators), (["aces"], []), question)
        self.assertEqual(ask("my K/D as Ace", self.db, vocab=self.vocab).query.operators, ["Ace"])

    def test_a_type_no_match_has_says_how_to_set_it(self):  # was: "No matches found" (the History page's starter)
        for question in ("My record in practice", "who's best in practice?", "best map in practice"):
            self.assertTrue(self.answer(question).startswith("No match is set to Practice yet: set your matches on "
                                                             "Match History"), question)

    def test_what_operators_does_someone_play(self):  # was: their best operator by win rate
        self.assertIn("most played operator", self.answer("what operators do I play?"))

    def test_last_night_and_tonight(self):  # were: the time of day ("plays best in the Late night")
        played = datetime.strptime(self.mine[0]["played_at"][:19], "%Y-%m-%d %H:%M:%S")
        morning_after = played.replace(hour=10) + timedelta(days=1)
        query = interpret("my K/D last night", self.vocab, morning_after)
        self.assertLessEqual(query.since, self.mine[0]["played_at"])
        self.assertGreater(query.until, self.mine[0]["played_at"])
        # past midnight, tonight is still the evening that began yesterday
        after_midnight = played.replace(hour=1) + timedelta(days=1)
        self.assertLessEqual(interpret("my K/D tonight", self.vocab, after_midnight).since, self.mine[0]["played_at"])
        mate = self.db.query("SELECT player FROM match_players WHERE match_id = ? AND team = ? AND player_key != ?",
                             [self.mine[0]["match_id"], self.mine[0]["team"], self.vocab.me])[0]["player"]
        reply = answer_anything(f"how did {mate} do last night?", self.db, now=morning_after).text
        self.assertTrue(reply.startswith(mate), reply)  # their numbers, not the session's recap

    def test_when_do_i_play_best_or_worst(self):  # were: Match day's schedule; and "best" for "worst"
        self.assertIn("play best in the", self.answer("what time do I play best?"))
        self.assertIn("Match day", self.answer("when do we play next?"))
        db = StatsDB(":memory:")
        demo_season.load(db)
        late = [m["match_id"] for m in self.mine[::2]]  # half the matches late at night, so there's a worst time
        db._conn.execute(f"UPDATE matches SET played_at = substr(played_at, 1, 11) || '23:30:00' "
                        f"WHERE match_id IN ({', '.join('?' * len(late))})", late)
        best, worst = (answer_anything(f"when do I play {w}?", db).text for w in ("best", "worst"))
        self.assertIn("play worst in the", worst)
        self.assertNotEqual(best.split("**")[1], worst.split("**")[1])
        db.close()

    def test_where_do_i_is_a_map(self):  # was: a total over every map
        for question in ("where do I die the most?", "where do we lose the most rounds?", "where do I get the most kills?"):
            self.assertEqual(ask(question, self.db, vocab=self.vocab).query.group, "map", question)
        self.assertIn("best map by win rate", ask("where do we win the most?", self.db, vocab=self.vocab).headline)

    def test_most_kills_in_a_round(self):  # was: every kill, added up
        mine = self.db.query("SELECT MAX(kills) AS n FROM round_players WHERE player_key = ?", [self.vocab.me])[0]["n"]
        self.assertTrue(self.answer("my most kills in a round").startswith(f"Your most kills in a round: **{mine}**"))
        anyone = self.db.query("SELECT MAX(kills) AS n FROM round_players")[0]["n"]
        self.assertIn(f"**{anyone}**", self.answer("who had the most kills in a round?"))
        self.assertNotIn("in a round:", self.answer("which map has my best round win rate?"))

    def test_best_round_on_a_map_as_an_operator_in_a_month(self):
        best = self.db.query("SELECT r.kills, r.operator, m.map, m.played_at FROM round_players r "
                             "JOIN matches m ON m.match_id = r.match_id WHERE r.player_key = ? AND r.operator != '' "
                             "ORDER BY r.kills DESC LIMIT 1", [self.vocab.me])[0]
        month = datetime.strptime(best["played_at"][:10], "%Y-%m-%d").strftime("%B %Y")
        reply = self.answer(f"my best round on {best['map']} as {best['operator']} in {month}")
        self.assertTrue(reply.startswith(f"Your most kills in a round: **{best['kills']}**"), reply)
        self.assertIn(f"on {best['map']} as {best['operator']}", reply)

    def test_3k_and_4k_rounds(self):  # was: EPS, and "you played 12 matches"
        threes = self.db.query("SELECT player_key, SUM(kills = 3) AS n FROM round_players GROUP BY player_key "
                               "ORDER BY n DESC LIMIT 1")[0]
        answer = ask("who has the most 3ks?", self.db, vocab=self.vocab)
        self.assertEqual(answer.query.metrics, ["triples"])
        self.assertIn(f"the most 3K rounds: {threes['n']}", answer.headline)
        fours = self.db.query("SELECT SUM(kills = 4) AS n FROM round_players WHERE player_key = ?",
                              [self.vocab.me])[0]["n"]
        answer = ask("how many 4ks do I have?", self.db, vocab=self.vocab)
        self.assertEqual((answer.query.kind, answer.query.metrics), ("count", ["quads"]))
        self.assertTrue(answer.headline.startswith(f"You have {fours} 4K round"), answer.headline)
        self.assertEqual(ask("my triple kills", self.db, vocab=self.vocab).query.metrics, ["triples"])

    def test_after_planting_is_the_post_plant(self):  # was: "once we've planted" not read
        post_plant = self.answer("how often do we win after planting?")
        self.assertTrue(post_plant.startswith("After planting,"), post_plant)
        self.assertEqual(self.answer("how often do we win once we've planted?"), post_plant)

    def test_how_often_first_kill_is_the_opening_duel(self):  # was: the number of entry kills
        self.assertEqual(ask("how often do I get the first kill?", self.db, vocab=self.vocab).query.metrics,
                         ["entry_rate"])
        self.assertEqual(ask("what % of my rounds do I get first blood?", self.db, vocab=self.vocab).query.metrics,
                         ["entry_rate"])
        self.assertEqual(ask("how many first kills do I have?", self.db, vocab=self.vocab).query.metrics,
                         ["entry_kills"])
        team = self.answer("what percentage of rounds do we get the first kill?")
        self.assertIn("won the opening duel in", team)

    def test_how_do_we_do_in_game_days_is_stats(self):  # was: how to set a match's type
        reply = answer_anything("how do we do in game day matches?", self.db)
        self.assertEqual(reply.kind, "stats")
        self.assertIn("in game day matches", reply.text)
        self.assertEqual(answer_anything("how do I add my matches?", self.db).kind, "guide")

    def test_wins_vs_losses_side_by_side(self):  # was: only the wins
        answer = ask("what's my k/d in wins vs losses?", self.db, vocab=self.vocab)
        self.assertEqual(answer.query.group, "result")
        self.assertRegex(answer.headline, r"^Your K/D: \d\.\d\d in wins and \d\.\d\d in losses\.$")
        team = ask("how do we play in wins compared to losses?", self.db, vocab=self.vocab)  # was: a crash
        self.assertIsNone(team.query.stage)
        self.assertTrue(team.headline.startswith("Your team's K/D: "), team.headline)
        self.assertIn("in losses", ask("our kost when we win vs when we lose", self.db, vocab=self.vocab).headline)
        self.assertIsNone(ask("how many wins and losses do I have?", self.db, vocab=self.vocab).query.group)
        self.assertEqual(ask("my kd in wins", self.db, vocab=self.vocab).query.won, 1)

    def test_a_play_in_is_named_as_one(self):  # was: "how do we play in wins" read as the play-ins
        for question in ("how did we do in the play-in?", "our kd in the play ins", "play-in stage kd"):
            self.assertEqual(interpret(question, self.vocab).stage, "Play-ins", question)
        self.assertIsNone(interpret("how do we play in scrims?", self.vocab).stage)

    def test_best_defense_site(self):  # was: a summary of defense
        answer = ask("what's our best defense site?", self.db, vocab=self.vocab)
        self.assertEqual((answer.query.group, answer.query.side), ("site", "defense"))

    def test_whos_on_my_team(self):  # was: who has the best EPS
        players = len(self.vocab.players)
        for question in ("how many players are tracked?", "who's on my team?", "who are my teammates?"):
            reply = answer_anything(question, self.db)
            self.assertTrue(reply.text.startswith(f"Your stats have {players} players: you and "), question)
            self.assertEqual(reply.columns, ["Teammate", "Matches together"], question)
        for question in ("how many players have an ace?", "how many players have played Ash?"):  # a stat counted
            self.assertNotIn("Your stats have", self.answer(question), question)

    def test_whos_on_my_team_before_its_known_which_one_is_you(self):  # was: a page and a setting the app hasn't
        from sample_data import SAMPLE_MATCH
        db = StatsDB(":memory:")
        db.import_match("m1", dict(SAMPLE_MATCH, recording_player=None))
        reply = answer_anything("who's on my team?", db)
        db.close()
        self.assertIn("Add a match you recorded", reply.text)
        self.assertNotIn("Player Analytics", reply.text)
        self.assertEqual([page for page, _ in reply.links], ["dashboard"])

    def test_maps_not_played_says_why(self):  # was: your best map
        reply = answer_anything("which maps haven't we played?", self.db)
        self.assertIn("map pool", reply.text)
        self.assertIn(f"You've played {len(self.vocab.maps)} maps", reply.text)
        self.assertEqual(len(reply.rows), len(self.vocab.maps))

    def test_killed_is_a_kill_and_got_killed_a_death(self):  # was: EPS, and the opponents' kills
        for question, metric, theirs in (("who killed the most?", "kills", False),
                                         ("how many times did I get killed?", "deaths", False),
                                         ("how many times was I killed on Bank?", "deaths", False),
                                         ("how many enemies did I kill?", "kills", False),
                                         ("how many kills do the enemies have?", "kills", True)):
            query = interpret(question, self.vocab)
            self.assertEqual((query.metrics, query.who == "opponents"), ([metric], theirs), question)

    def test_when_is_our_next_match(self):  # was: how Match day works
        from matchday_data import demo_workspace

        today = datetime(2026, 3, 2, 12)
        fixtures = demo_workspace(today.date()).fixtures
        reply = Conversation({}).reply("when's our next match?", self.db, now=today, fixtures=lambda: fixtures)
        self.assertTrue(reply.text.startswith("Your next match: **Metro Tech**, Wed, Mar 04 · 19:00"), reply.text)
        self.assertIn("After that: Northgate Esports", reply.text)
        self.assertEqual([r["Opponent"] for r in reply.rows], ["Metro Tech", "Northgate Esports", "Harbor State"])
        later = answer_anything("who do we play next?", self.db, now=today + timedelta(days=5), fixtures=lambda: fixtures)
        self.assertTrue(later.text.startswith("Your next match: **Harbor State**"), later.text)  # the others are past
        self.assertIn("no match coming up", answer_anything("what's our schedule?", self.db, fixtures=lambda: []).text)

        def unreadable():
            raise OSError("no team server")

        for reader in (None, unreadable):  # Ask's Match day guide where the schedule can't be read
            self.assertTrue(answer_anything("when do we play next?", self.db, fixtures=reader).text
                            .startswith("**Match day**"))
        read = mock.Mock(return_value=fixtures)
        answer_anything("what's my K/D?", self.db, fixtures=read)
        read.assert_not_called()  # only read for the schedule

    def test_who_do_we_play_best_against_is_an_opponent(self):  # was: your team's best player
        for question in ("who do we play best against?", "who do I play worst against?"):
            self.assertEqual(ask(question, self.db, vocab=self.vocab).query.group, "opponent", question)
        self.assertIn("win most with", self.answer("who do we play best with?"))

    def test_who_killed_whom_isnt_kept(self):  # was: a K/D comparison
        for question in ("how many times has Kanto killed me?", "who kills me the most?"):
            reply = answer_anything(question, self.db)
            self.assertFalse(reply.answered, question)
            self.assertIn("**Matchups**", reply.text, question)
            self.assertEqual(reply.links[0][0], "dashboard", question)
        for question in ("who killed the most?", "how many times have I killed 3 in a round?"):  # the kills counted
            self.assertNotIn("**Matchups**", self.answer(question), question)

    def test_a_4v5_is_the_round_after_the_opening_duel(self):  # was: the matches won
        players = self.vocab.rosters[my_team(self.vocab, self.db)]
        s = team_summary(self.db, players, 3)
        down, up = f"({s['first_death_won']} of {s['first_death']})", f"({s['first_blood_won']} of {s['first_blood']})"
        for question in ("how many times did we win a 4v5?", "how often do we win 4v5s", "our 4 v 5 win rate"):
            headline = ask(question, self.db, vocab=self.vocab).headline
            self.assertTrue(headline.startswith("Down 4v5 after losing the opening duel, "), (question, headline))
            self.assertLess(headline.index(down), headline.index(up), question)  # every match, not just those won
        self.assertTrue(ask("how do we do in 5v4s?", self.db, vocab=self.vocab).headline.startswith("Up 5v4"))

    def test_by_the_hour(self):  # was: your stats, every hour together
        def hour(h):
            return f"{h % 12 or 12} {'AM' if h < 12 else 'PM'}"

        played = sorted({int(m["played_at"][11:13]) for m in self.mine}, key=lambda h: (h - 5) % 24)
        for question in ("my K/D by hour", "what hour do I play best?", "how do we do by hour"):
            reply = answer_anything(question, self.db)
            self.assertEqual([r["When"] for r in reply.rows], [hour(h) for h in played], question)
            self.assertEqual(sum(r["Matches"] for r in reply.rows), len(self.mine), question)
            self.assertIn(" best at **", reply.text, question)
        self.assertIn(" best in the **", self.answer("what time of day do I play best?"))  # a part of the day

    def test_how_to_set_a_lineup_is_the_guide(self):  # was: your stats
        for question in ("how do I set a lineup?", "how do i set our lineup", "how do I set up a roster?"):
            self.assertTrue(self.answer(question).startswith("**Team Analytics**"), question)
        self.assertIn("strongest five", self.answer("what should our lineup be?"))  # the lineup itself

    def test_a_ranking_in_wins_beside_losses(self):  # was: everyone over every match, and a note
        answer = ask("who has the best K/D in wins vs losses?", self.db, vocab=self.vocab)
        self.assertTrue(answer.query.by_result)
        self.assertIsNone(answer.query.won)
        self.assertEqual(answer.columns[:4], ["Player", "K/D", "K/D in wins", "K/D in losses"])
        self.assertIn(". In wins: ", answer.headline)
        mine = next(r for r in answer.rows if r["Player"] == self.vocab.players[self.vocab.me])
        alone = ask("my K/D in wins vs losses", self.db, vocab=self.vocab).headline  # the same numbers, as yours
        self.assertIn(f"{mine['K/D in wins']:.2f} in wins and {mine['K/D in losses']:.2f} in losses", alone)
        best = max(answer.rows, key=lambda r: r["K/D in wins"])
        self.assertIn(f"{best['K/D in wins']:.2f})", answer.headline.split("In wins: ")[1].split(";")[0])
        # a win rate in wins is always 100%: by K/D; and a trend keeps its own grouping
        rate = ask("who has the best win rate in wins vs losses?", self.db, vocab=self.vocab)
        self.assertEqual(rate.query.metrics, ["kd"])
        self.assertTrue(any("always 100%" in n for n in rate.notes))
        self.assertEqual(ask("my best map in wins vs losses", self.db, vocab=self.vocab).query.metrics, ["kd"])
        # ...but a round win rate in wins isn't: an operator's rounds won in the matches won, and in those lost
        operators = ask("my best operator in wins vs losses", self.db, vocab=self.vocab)
        self.assertEqual(operators.query.metrics[0], "win_rate")
        self.assertEqual(operators.columns[1:4], ["Round win %", "Round win % in wins", "Round win % in losses"])
        self.assertFalse(any("always 100%" in n for n in operators.notes))
        trend = ask("my K/D over time in wins vs losses", self.db, vocab=self.vocab)
        self.assertFalse(trend.query.by_result)
        self.assertTrue(any("question of its own" in n for n in trend.notes))

    def test_a_time_with_no_matches_says_when_the_nearest_were(self):  # was: none found, and nothing more
        newest, oldest = self.mine[0]["played_at"], self.mine[-1]["played_at"]
        later = datetime.strptime(newest[:10], "%Y-%m-%d") + timedelta(days=60)
        for question in ("how did I do last week?", "how many kills did I get yesterday?", "top players last week"):
            headline = ask(question, self.db, now=later, vocab=self.vocab).headline
            self.assertTrue(headline.endswith(f"last match before then was {nice_day(newest)}."), (question, headline))
        month_before = datetime.strptime(oldest[:10], "%Y-%m-%d") - timedelta(days=31)
        headline = ask(f"how did I do in {month_before:%B}?", self.db, now=later, vocab=self.vocab).headline
        self.assertTrue(headline.endswith(f"Your next match after then was {nice_day(oldest)}."), headline)

    def test_overtime(self):  # was: your stats, every round together
        ours = "CASE WHEN score0 > score1 THEN 1 ELSE 0 END"
        maps = self.db.query(f"SELECT COUNT(*) AS n, SUM({ours}) AS won, SUM(score0 + score1 - regulation) AS rounds "
                             "FROM matches WHERE score0 + score1 > regulation")[0]
        won = self.db.query("SELECT COUNT(*) AS n FROM team_rounds r JOIN matches m USING (match_id) "
                            "WHERE r.team = 0 AND r.won = 1 AND r.round > m.regulation")[0]["n"]
        self.assertGreater(maps["n"], 0)
        for question in ("how do we do in overtime?", "our OT record", "how many overtime rounds have we won?"):
            headline = ask(question, self.db, vocab=self.vocab).headline
            self.assertIn(f"overtime on {round(100 * maps['n'] / len(self.mine))}% ({maps['n']} of {len(self.mine)}) "
                          f"of maps", headline, question)
            self.assertIn(f"({maps['won']} of {maps['n']}) of them", headline, question)
            self.assertIn(f"({won} of {maps['rounds']}) of the overtime rounds", headline, question)
        self.assertEqual(ask("my K/D over time", self.db, vocab=self.vocab).query.kind, "trend")  # not overtime
        with StatsDB(":memory:") as db:  # a match added before overtime was counted
            demo_season.load(db)
            with db._conn:
                db._conn.execute("UPDATE matches SET regulation = NULL WHERE match_id = 'demo-season-01'")
            notes = ask("how do we do in overtime?", db).notes
            self.assertIn("1 match here was added before overtime was counted: count it in one click on Match "
                          "History.", notes)


class TestFollowUps(unittest.TestCase):
    """Follow-ups that lost the thread when asked about real replays."""

    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)
        cls.vocab = Vocab.from_db(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def chat(self, *questions):
        chat = Conversation()
        return [chat.reply(q, self.db) for q in questions]

    def test_the_other_end_of_a_ranking(self):  # was: "my map my worst", a summary
        _, worst = self.chat("my best map", "and my worst?")
        self.assertEqual(worst.resolved, "my worst map")
        self.assertIn("worst map", worst.text)

    def test_it_is_the_map_or_operator_just_named(self):  # was: "it" ignored
        best, on_it = self.chat("what's my best map?", "how do I do on it?")
        top = best.answer.rows[0]["Map"]
        self.assertEqual(on_it.resolved, f"how do I do on {top}?")
        played, as_it = self.chat("my most played operator", "my K/D as it")
        self.assertEqual(as_it.resolved, f"my K/D as {played.answer.rows[0]['Operator']}")

    def test_a_question_about_the_app_isnt_a_follow_up(self):  # was: glued onto the last stat question
        _, safe = self.chat("my K/D on Bank", "is it safe?")
        self.assertFalse(safe.resolved)
        self.assertNotIn("K/D", safe.text)


class TestOpponents(unittest.TestCase):
    """Questions about the teams you've played that got the wrong answer on real replays."""

    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)
        cls.vocab = Vocab.from_db(cls.db)
        cls.against = player_profile.against(cls.db, cls.vocab.me)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def answer(self, question):
        return answer_anything(question, self.db).text

    def test_which_teams_have_we_played(self):  # was: the easiest opponent
        reply = self.answer("which teams have we played?")
        self.assertTrue(reply.startswith(f"You've played {len(self.against)} teams"), reply)
        for row in self.against:
            self.assertIn(f"**{row['Opponent']}** {row['Record']}", reply)
        self.assertEqual(self.answer("how many teams have we played?"), reply)

    def test_who_beat_us_and_who_we_beat(self):  # were: a player ranking
        lost_to = [r["Opponent"] for r in self.against if not r["Record"].endswith("–0")]
        beat = [r["Opponent"] for r in self.against if not r["Record"].startswith("0–")]
        beaten_us = self.answer("who beat us?")
        self.assertEqual([t for t in (r["Opponent"] for r in self.against) if f"**{t}**" in beaten_us], lost_to)
        we_beat = self.answer("who have we beaten?")
        self.assertEqual([t for t in (r["Opponent"] for r in self.against) if f"**{t}**" in we_beat], beat)

    def test_the_toughest_team_weve_faced(self):  # was: a player ranking
        self.assertEqual(ask("who's the toughest team we've faced?", self.db, vocab=self.vocab).query.group,
                         "opponent")

    def test_team_stats_are_your_teams(self):  # was: yours
        self.assertEqual(ask("team stats", self.db, vocab=self.vocab).query.who, "my_team")

    def test_an_opponents_numbers_are_theirs(self):  # was: yours against them
        team = self.against[0]["Opponent"]
        for question in (f"{team}'s K/D", f"who is {team}'s best player?"):
            query = ask(question, self.db, vocab=self.vocab).query
            self.assertEqual((query.who, query.opponents), ("opponents", [team]), question)
        theirs = ask(f"who is {team}'s best player?", self.db, vocab=self.vocab)
        mine = {self.vocab.players[k] for k in self.db.players() if k == self.vocab.me}
        self.assertNotIn(theirs.rows[0]["Player"] if theirs.ok else None, mine)

    def test_an_opponent_on_top_is_named_as_one(self):  # was: "FullyHectic. has the best K/D", no word of whose
        mine = {r["player_key"] for r in self.db.query(
            "SELECT DISTINCT t.player_key FROM match_players t JOIN match_players s ON s.match_id = t.match_id "
            "AND s.player_key = ? AND s.team = t.team", [self.vocab.me])}
        for question, metric in (("who has the best K/D?", "K/D"), ("who has the most kills?", "Kills"),
                                 ("who has the best EPS?", "EPS")):
            answer = ask(question, self.db, vocab=self.vocab)
            top = next(k for k, n in self.vocab.players.items() if n == answer.rows[0]["Player"])
            if top in mine:
                self.assertNotIn("(an opponent)", answer.headline, question)
            else:
                self.assertIn("(an opponent)", answer.headline, question)
                ours = next(r for r in answer.rows if r["Player"] in {self.vocab.players[k] for k in mine})
                self.assertIn("On your side:", answer.headline, question)
                self.assertIn(f"({ours[metric]}", answer.headline.split("On your side:")[1], question)

    def test_an_opponent_on_top_says_whos_best_on_your_side(self):
        from sample_data import SAMPLE_MATCH

        def season(me: str | None) -> StatsDB:  # three matches: a ranking needs players with a few
            db = StatsDB(":memory:")
            for n in range(3):
                db.import_match(f"m{n}", dict(SAMPLE_MATCH, match_id=f"m{n}", **({"recording_player": me} if me else {})))
            return db

        db = season(None)
        top = ask("who has the best K/D?", db).rows[0]["Player"]
        db.close()
        team = next(p["team"] for p in SAMPLE_MATCH["players"] if p["name"] == top)
        me = next(p["name"] for p in SAMPLE_MATCH["players"] if p["team"] != team)  # you, on the other side
        db = season(me)
        answer = ask("who has the best K/D?", db)
        self.assertTrue(answer.headline.startswith(f"{top} (an opponent) has the best K/D"), answer.headline)
        ours = next(r for r in answer.rows
                    if any(p["name"] == r["Player"] and p["team"] != team for p in SAMPLE_MATCH["players"]))
        side = "you" if ours["Player"] == me else ours["Player"]
        self.assertIn(f"On your side: {side} ({ours['K/D']:.2f})", answer.headline)
        db.close()

    def test_who_carries_is_one_of_yours(self):  # was: anyone, opponents too
        self.assertEqual(ask("who carries?", self.db, vocab=self.vocab).query.who, "my_team")

    def test_an_opponent_by_a_word_of_its_name(self):  # was: the opponent left out, every match counted
        self.assertEqual(interpret("how many deaths did I have against northgate", self.vocab).opponents,
                         ["Northgate Esports"])
        self.assertIn("northgate", self.vocab.aliases)
        self.assertNotIn("esports", self.vocab.aliases)  # many teams' names have it

    def test_a_word_of_an_opponents_name_means_them_written_as_a_name(self):  # was: "at night" -> Night Owls
        vocab = Vocab(players={"me": "Me"}, me="me", rosters={}, maps=[], operators=[], match_types=[],
                      opponents=["Night Owls", "Rising Phoenix", "Northgate Esports", "Trade Union"])
        vocab.build_aliases()
        for question in ("what's my K/D at night", "is my K/D rising?", "how often am I traded", "my night kd"):
            self.assertEqual(interpret(question, vocab).opponents, [], question)
        for question, team in (("my K/D vs night", "Night Owls"), ("how did we do against rising?", "Rising Phoenix"),
                               ("our record when we played northgate", "Northgate Esports"),
                               ("Northgate tendencies", "Northgate Esports"),
                               ("northgate's best map", "Northgate Esports"),
                               ("what did we lose to night on", "Night Owls"), ("my K/D vs night owls", "Night Owls"),
                               ("did we beat Northgat", "Northgate Esports")):  # a typo of it, written as a name
            self.assertEqual(interpret(question, vocab).opponents, [team], question)

    def test_who_did_we_play_last(self):  # was: every opponent
        newest = next(m for m in self.db.match_list(self.vocab.me) if m.get("player"))
        them = newest[f"team{1 - newest['team']}"]
        self.assertIn(f"against **{them}**", self.answer("who did we play last?"))


class TestTheHelpsExamples(unittest.TestCase):
    """Every question the assistant's "what can you do?" quotes as an example is one it answers."""

    def setUp(self):
        # importing the Charts page opens the stats database: a throwaway one, never this PC's real one
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        for patch in (mock.patch("season_stats.DEFAULT_DB_PATH", folder / "stats.db"),
                      mock.patch("branding.DEFAULT_DB_PATH", folder / "stats.db"),
                      mock.patch.dict(os.environ, {"LOCALAPPDATA": str(folder)})):
            patch.start()
            self.addCleanup(patch.stop)

    def test_each_example_is_answered(self):
        db = StatsDB(":memory:")
        demo_season.load(db)
        standalone = kb.topic("assistant").text.split("I remember the conversation")[0]  # not the follow-ups
        examples = re.findall(r"“([^”]+)”", standalone)
        self.assertGreaterEqual(len(examples), 10)
        for example in examples:
            reply = answer_anything(example, db)
            self.assertTrue(reply.answered, example)
            self.assertNotIn("couldn't work that one out", reply.text, example)
            self.assertNotIn("No matches found", reply.text, example)
        db.close()

    def test_each_pages_starters_are_answered(self):
        """The questions the chat offers on each page, and Charts' example buttons, all work."""
        import chart_engine
        import charts
        from assistant import PAGE_STARTERS, starters

        db = StatsDB(":memory:")
        demo_season.load(db)
        vocab = Vocab.from_db(db)
        for question in {q for qs in PAGE_STARTERS.values() for q in qs} | set(starters(None)):
            reply = answer_anything(question, db)
            self.assertTrue(reply.answered, question)
            self.assertNotIn("couldn't work that one out", reply.text, question)
        # a "how does X work?" starter explains X: it isn't X's stats
        self.assertTrue(answer_anything("How does the team hub work?", db).text.startswith("**Team hub**"))
        self.assertTrue(answer_anything("how does EPS work?", db).text.startswith("**EPS**"))
        for example in charts.EXAMPLES:
            self.assertTrue(chart_engine.build(chart_engine.parse(example, vocab), db, vocab).ok, example)
        db.close()


if __name__ == "__main__":
    unittest.main()
