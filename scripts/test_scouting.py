"""Tests for scouting.py: the report on a team you've played, and its section on Match day."""

from __future__ import annotations

import copy
import unittest

import demo_season
import scouting
from sample_data import SAMPLE_MATCH
from stats_db import StatsDB


class TestDemoSeason(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)
        cls.games = cls.db.query("SELECT m.map, mp.won FROM match_players mp JOIN matches m ON m.match_id = mp.match_id "
                                 "WHERE mp.player_key = ? AND m.team1 = 'Metro Tech' ORDER BY m.played_at DESC",
                                 [cls.db.me().casefold()])

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def test_the_report(self):
        report = scouting.scout(self.db, "  metro TECH ")  # however a fixture spells it
        self.assertEqual(report.opponent, "Metro Tech")  # as the replays do
        wins = sum(g["won"] == 1 for g in self.games)
        self.assertEqual(report.record, (wins, len(self.games) - wins, 0))
        self.assertEqual(len(report.meetings), len(self.games))
        self.assertEqual(report.meetings[0]["Map"], self.games[0]["map"])  # newest first
        self.assertEqual(sum(m["Matches"] for m in report.maps), len(self.games))
        self.assertTrue(report.headline.startswith(f"{len(self.games)} meetings with Metro Tech: "))
        eps = [p["EPS"] for p in report.ours]
        self.assertEqual(eps, sorted(eps, reverse=True))
        self.assertIn(self.db.me(), [p["Player"] for p in report.ours])
        self.assertEqual(report.theirs, [])  # the demo season keeps only Lakeside Varsity's players

    def test_the_report_to_send(self):
        report = scouting.scout(self.db, "Metro Tech")
        sheets = report.sheets()
        # no players of theirs, so neither they nor their operators: left out
        self.assertEqual(list(sheets), ["Maps", "Their sites", "Your players", "Meetings"])
        self.assertIs(sheets["Meetings"], report.meetings)

    def test_their_tendencies(self):
        """Their sides, opening duels and plants are their team's rounds; their sites, your attack rounds."""
        report = scouting.scout(self.db, "Metro Tech")
        me = self.db.me().casefold()
        theirs = self.db.query("""SELECT r.side, r.won, r.planted, r.opening FROM team_rounds r
                                  JOIN match_players t ON t.match_id = r.match_id AND t.player_key = ?
                                  JOIN matches m ON m.match_id = r.match_id
                                  WHERE m.team1 = 'Metro Tech' AND r.team != t.team AND r.won IS NOT NULL""", [me])
        attack = [r for r in theirs if r["side"] == "attack"]
        defense = [r for r in theirs if r["side"] == "defense"]
        won = sum(r["won"] for r in attack)
        self.assertTrue(report.tendencies[0].startswith(
            f"They won {round(100 * won / len(attack))}% of their attack rounds ({won} of {len(attack)}) and "
            f"{round(100 * sum(r['won'] for r in defense) / len(defense))}% of defense rounds"))
        duels = [r for r in theirs if r["opening"] is not None]
        self.assertIn(f"({sum(r['opening'] for r in duels)} of {len(duels)})", report.tendencies[1])
        self.assertIn(f"({sum(r['planted'] for r in attack)} of {len(attack)})", report.tendencies[2])
        # the sites they defended are the ones of your attack rounds, every one counted once
        self.assertEqual(sum(s["Rounds"] for s in report.sites), len(defense))
        for line in report.tendencies[3:]:
            self.assertRegex(line, r"^On .+ they defended .+ most: \d+ of \d+ rounds, holding \d+%\.$")
        self.assertEqual(report.operators, [])  # the demo keeps only Lakeside Varsity's players

    def test_the_map_veto(self):
        team = self.db.rosters()[demo_season.TEAM]
        report = scouting.scout(self.db, "Metro Tech", team=team)
        self.assertEqual(list(report.sheets())[:2], ["Map veto", "Maps"])  # the plan first
        won = [m["Rounds won %"] for m in report.veto]
        self.assertEqual(won, sorted(won, reverse=True))  # your best map first
        best, worst = report.pick_ban
        self.assertEqual((report.veto[0]["Map"], report.veto[-1]["Map"]), (best["map"], worst["map"]))
        self.assertTrue(report.veto_advice.startswith(f"Pick {best['map']}: "))
        self.assertIn(f"Ban {worst['map']}: ", report.veto_advice)
        against = {m["Map"]: f"{m['Won']}–{m['Lost']}" for m in report.maps}
        for row in report.veto:  # your record against them, on the maps you've met them on
            self.assertEqual(row["Vs them"], against.get(row["Map"], "—"))
        self.assertEqual(scouting.scout(self.db, "Metro Tech").veto, [])  # only when it's asked for
        never = scouting.scout(self.db, "Nobody FC", team=team)  # no meetings needed
        self.assertEqual(never.meetings, [])
        self.assertEqual([r["Map"] for r in never.veto], [r["Map"] for r in report.veto])
        self.assertTrue(all(r["Vs them"] == "—" for r in never.veto))
        self.assertEqual(list(never.sheets()), ["Map veto"])

    def test_a_team_never_played(self):
        report = scouting.scout(self.db, "Nobody FC")
        self.assertEqual((report.meetings, report.maps, report.ours, report.theirs), ([], [], [], []))
        self.assertEqual(report.headline, "You haven't played Nobody FC in the matches in your stats.")
        self.assertEqual(scouting.scout(self.db, " ").meetings, [])

    def test_the_assistant_scouts(self):
        from assistant import answer_anything

        reply = answer_anything("scout Metro Tech", self.db)
        report = scouting.scout(self.db, "Metro Tech")
        self.assertEqual(reply.text.split("\n\n"), [report.headline, "**Their tendencies**\n"
                                                    + "\n".join(f"- {line}" for line in report.tendencies)])
        self.assertEqual(reply.links, [("matchday", "Their full scouting report on Match day")])
        self.assertEqual(answer_anything("how do I scout a team", self.db).kind, "guide")


class TestBothSides(unittest.TestCase):
    def test_their_players_and_an_undated_meeting(self):
        db = StatsDB(":memory:")
        match = copy.deepcopy(SAMPLE_MATCH)
        match.update(recording_player="Fabian", played_at=None)
        db.import_match("x", match)  # every player of both teams
        report = scouting.scout(db, "spacestation gaming")
        theirs = {p["name"] for p in SAMPLE_MATCH["players"] if p["team"] == 1}
        self.assertEqual({p["Player"] for p in report.theirs}, theirs)
        self.assertNotIn("Fabian", {p["Player"] for p in report.theirs})
        self.assertIn("Last: ", report.headline)  # no date to give
        picks = {(o["Side"], o["Operator"]): o["Rounds"] for o in report.operators}  # theirs only, every round
        self.assertEqual(sum(picks.values()), sum(p["rounds"] for p in db.query(
            "SELECT COUNT(*) AS rounds FROM round_players WHERE team = 1 AND operator IS NOT NULL")))
        self.assertTrue(any(line.startswith("Their most picked on attack: ") for line in report.tendencies))
        db.close()

    def test_ranked_enemy_team_isnt_a_team(self):
        db = StatsDB(":memory:")
        db.import_match("r", {**SAMPLE_MATCH, "team_names": ["YOUR TEAM", "ENEMY TEAM"], "recording_player": "Fabian"})
        self.assertEqual(scouting.scout(db, "ENEMY TEAM").meetings, [])
        db.close()


if __name__ == "__main__":
    unittest.main()
