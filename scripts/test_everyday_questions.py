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
from ask_engine import Vocab, ask, interpret
from assistant import Conversation, answer_anything
from stats_db import StatsDB, nice_time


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
