"""Tests for stats_db.py. Run from the repo root:  python -m unittest discover -s scripts"""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from metrics_engine import compute_match_metrics
from parser import normalize_from_r6_dissect
from sample_data import SAMPLE_MATCH, TEAM0, TEAM1
import stats_db
from stats_db import (MAX_NOTE, MAX_TYPE, BadLink, BadNote, NotAdded, StatsDB, clean_vod, nice_day, nice_time,
                      played_at_from_folder, team_rounds)

SUMMED = {  # match_players column -> PlayerStats attribute
    "rounds": "rounds_played", "kills": "kills", "deaths": "deaths", "assists": "assists", "headshots": "headshots",
    "entry_kills": "entry_kills", "entry_deaths": "entry_deaths", "kost_rounds": "kost_rounds",
    "rounds_survived": "rounds_survived", "clutches": "total_clutches", "multikills": "multikill_rounds",
    "trade_kills": "trade_kills", "traded": "trades", "plants": "plants", "defuses": "defuses",
}


def raw_round(n, winner, attack, feed, operators, recorder="p-a1"):
    """One round of r6-dissect JSON: a1-a5 (team 0) vs b1-b5 (team 1)."""
    players = [{"username": u, "teamIndex": 0 if u[0] == "a" else 1, "profileID": f"p-{u}",
                "operator": {"name": operators.get(u, "Ash" if u[0] == "a" else "Jager"), "id": 1}}
               for u in ("a1", "a2", "a3", "a4", "a5", "b1", "b2", "b3", "b4", "b5")]
    teams = [{"name": "YOUR TEAM", "won": winner == 0, "role": "Attack" if attack == 0 else "Defense"},
             {"name": "ENEMY TEAM", "won": winner == 1, "role": "Attack" if attack == 1 else "Defense"}]
    return {"roundNumber": n, "teams": teams, "players": players, "matchFeedback": feed, "site": "2F Office",
            "map": {"name": "BankY9", "id": 1}, "matchID": "match-1", "timestamp": "2026-09-20T19:00:00Z",
            "matchType": {"name": "Ranked", "id": 2}, "recordingProfileID": recorder}


def kill(clock, killer, target, headshot=False):
    return {"type": {"name": "Kill", "id": 0}, "username": killer, "target": target,
            "headshot": headshot, "timeInSeconds": clock}


def small_match():
    """Two rounds; the replay was recorded by a1."""
    return normalize_from_r6_dissect({"rounds": [
        raw_round(0, 0, 0, [kill(170, "a1", "b1", True), kill(160, "a1", "b2")], {"a1": "Sledge"}),
        raw_round(1, 1, 1, [kill(170, "b3", "a1")], {"a1": "Thermite"}),
    ]})


def renamed(match, **names):
    """A copy of a match (MatchData) with players under other names (old name=new name), each keeping their account."""
    text = json.dumps(match)
    for old, new in names.items():
        text = text.replace(json.dumps(old), json.dumps(new))
    return json.loads(text)


class TestImport(unittest.TestCase):
    def setUp(self):
        self.db = StatsDB(":memory:")
        self.addCleanup(self.db.close)

    def test_numbers_match_the_scoreboard(self):
        self.db.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH, files=9)
        stats = compute_match_metrics(SAMPLE_MATCH)
        rows = {r["player"]: r for r in self.db.query("SELECT * FROM match_players")}
        self.assertEqual(set(rows), {n for n, s in stats.items() if s.rounds_played})
        for name, s in stats.items():
            for column, attribute in SUMMED.items():
                self.assertEqual(rows[name][column], getattr(s, attribute), (name, column))
            self.assertAlmostEqual(rows[name]["rating"], s.rating)
            won = SAMPLE_MATCH["final_score"][s.team] > SAMPLE_MATCH["final_score"][1 - s.team]
            self.assertEqual(rows[name]["won"], int(won))

    def test_rounds_add_up_to_the_match(self):
        self.db.import_match("demo", SAMPLE_MATCH)
        per_round = self.db.query(
            "SELECT player, COUNT(*) AS rounds, SUM(kills) AS kills, SUM(died) AS deaths, SUM(headshots) AS hs, "
            "SUM(planted) AS plants, SUM(defused) AS defuses, SUM(kost) AS kost, SUM(trade_kills) AS tk, "
            "SUM(traded) AS traded, SUM(entry_kill) AS ek, SUM(clutch IS NOT NULL) AS clutches "
            "FROM round_players GROUP BY player")
        totals = {r["player"]: r for r in self.db.query("SELECT * FROM match_players")}
        for r in per_round:
            t = totals[r["player"]]
            self.assertEqual((r["rounds"], r["kills"], r["deaths"], r["hs"], r["plants"], r["defuses"], r["kost"],
                              r["tk"], r["traded"], r["ek"], r["clutches"]),
                             (t["rounds"], t["kills"], t["deaths"], t["headshots"], t["plants"], t["defuses"],
                              t["kost_rounds"], t["trade_kills"], t["traded"], t["entry_kills"], t["clutches"]))

    def test_sides_operators_and_who_recorded_it(self):
        match = small_match()
        self.assertEqual((match["recording_player"], match["played_at"], match["match_type"]),
                         ("a1", "2026-09-20 19:00:00", "Ranked"))
        self.db.import_match("Match-2026-09-20_19-00-00-1", match, files=2)
        a1 = self.db.query("SELECT round, side, operator, won, kills, died FROM round_players "
                           "WHERE player_key = 'a1' ORDER BY round")
        self.assertEqual([(r["side"], r["operator"], r["won"], r["kills"], r["died"]) for r in a1],
                         [("attack", "Sledge", 1, 2, 0), ("defense", "Thermite", 0, 0, 1)])
        self.assertEqual(self.db.me(), "a1")
        self.assertEqual(self.db.summary()["matches"], 1)
        self.assertEqual(self.db.distinct("map"), ["Bank"])

    def test_a_replay_without_round_picks_uses_the_one_operator_played(self):
        match = copy.deepcopy(SAMPLE_MATCH)
        for rnd in match["rounds"]:
            del rnd["operators"]  # no per-round picks...
        for player in match["players"]:  # ...and everyone played one operator
            player["operator_history"] = ["Ash" if player["team"] == 0 else "Jager"]
        match["players"][1]["operator_history"] = ["Ash", "Thermite"]  # this one switched: unknown
        self.db.import_match("demo", match)
        rows = self.db.query("SELECT player, operator, COUNT(*) AS n FROM round_players "
                             "WHERE player IN (?, ?, ?) GROUP BY player, operator",
                             (TEAM0[0], TEAM0[1], TEAM1[0]))
        self.assertEqual({(r["player"], r["operator"]) for r in rows},
                         {(TEAM0[0], "Ash"), (TEAM0[1], None), (TEAM1[0], "Jager")})

    def test_match_types_as_the_game_names_them(self):
        for raw, shown in (("Ranked", "Ranked"), ("Unranked", "Unranked"), ("Standard", "Unranked"),
                           ("QuickMatch", "Quick Match"), ("CustomGameOnline", "Custom game"),
                           ("CustomGameLocal", "Custom game"), ("MatchType(7)", None)):
            rnd = raw_round(0, 0, 0, [], {})
            rnd["matchType"] = {"name": raw, "id": 0}
            self.assertEqual(normalize_from_r6_dissect({"rounds": [rnd]})["match_type"], shown, raw)

    def test_a_database_from_an_earlier_version_still_takes_matches(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "stats.db"
            with StatsDB(path) as db:
                db._conn.executescript(  # an earlier schema: a matches column since dropped, and none added since
                    "DROP TABLE matches; CREATE TABLE matches (match_id TEXT PRIMARY KEY, source TEXT NOT NULL, "
                    "files INTEGER NOT NULL, played_at TEXT, map TEXT, mode TEXT, match_type TEXT, team0 TEXT, "
                    "team1 TEXT, score0 INTEGER, score1 INTEGER, rounds INTEGER NOT NULL, recorder TEXT, "
                    "imported_at TEXT NOT NULL); UPDATE stats_meta SET value = '6' WHERE key = 'data';")
            with StatsDB(path) as db:
                self.assertEqual(db.import_match("demo", SAMPLE_MATCH), SAMPLE_MATCH["match_id"])
                self.assertEqual(db.summary()["matches"], 1)

    def test_regulation_rounds_from_the_replay(self):
        """How many rounds come before overtime, as the replay says (roundsPerMatch), or None when it doesn't."""
        for said, kept in ((12, 12), (6, 6), (None, None), (0, None), (-1, None), (True, None), ("12", None)):
            rnd = raw_round(0, 0, 0, [], {})
            if said is not None:
                rnd["roundsPerMatch"] = said
            self.assertEqual(normalize_from_r6_dissect({"rounds": [rnd]})["regulation"], kept, said)
        self.db.import_match("Match-0", dict(copy.deepcopy(SAMPLE_MATCH), match_id="m0", regulation=12))
        self.db.import_match("Match-1", dict(copy.deepcopy(SAMPLE_MATCH), match_id="m1"))  # the replay doesn't say
        self.assertEqual({r["match_id"]: r["regulation"] for r in self.db.query("SELECT * FROM matches")},
                         {"m0": 12, "m1": 0})
        self.assertEqual(self.db.to_fill(), [])  # known, or known not to be said

    def test_a_database_from_before_overtime_was_counted(self):
        """Its matches have no regulation rounds (NULL), and to_fill lists them until fill_in counts each from its
        replay read again, touching nothing else."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "stats.db"
            with StatsDB(path) as db:
                db.import_match("Match-0", dict(copy.deepcopy(SAMPLE_MATCH), match_id="m0"), files=1)
                db._conn.executescript(  # as data version 6 left it
                    "ALTER TABLE matches DROP COLUMN regulation; UPDATE stats_meta SET value = '6' WHERE key = 'data';")
            for _ in range(2):  # the column is added once
                with StatsDB(path) as db:
                    self.assertEqual(db.query("SELECT regulation FROM matches"), [{"regulation": None}])
                    self.assertEqual([(r["match_id"], r["openings"], r["clutch_attempts"], r["overtime"])
                                      for r in db.to_fill()], [("m0", 0, 0, 1)])
            with StatsDB(path) as db:
                before = {t: db.query(f"SELECT * FROM {t} ORDER BY 1, 2, 3") for t in ("match_players", "round_players",
                                                                                       "team_rounds")}
                replay = dict(copy.deepcopy(SAMPLE_MATCH), match_id="m0", regulation=12)
                self.assertEqual(db.fill_in("m0", dict(replay, match_id="m1")), 0)  # not it
                self.assertEqual(db.fill_in("m0", replay), 1)  # only the match had something to count
                self.assertEqual((db.to_fill(), db.fill_in("m0", replay)), ([], 0))  # once
                self.assertEqual(db.query("SELECT regulation FROM matches"), [{"regulation": 12}])
                self.assertEqual({t: db.query(f"SELECT * FROM {t} ORDER BY 1, 2, 3") for t in before}, before)

    def test_team_rounds(self):
        a, b = ["a1", "a2", "a3", "a4", "a5"], ["b1", "b2", "b3", "b4", "b5"]
        players = [{"name": n, "team": 0 if n[0] == "a" else 1, "operator_history": []} for n in a + b]

        def rnd(deaths, winner=0, attack=0, win_condition="KilledOpponents", present=None, plant=False):
            events = [{"type": "death", "actor": n, "time": 100 - i} for i, n in enumerate(deaths)]
            if plant:
                events.append({"type": "plant", "actor": None, "time": 50})
            return {"round_num": 0, "players": present or a + b, "winner_team": winner, "attack_team": attack,
                    "win_condition": win_condition, "events": events}

        match = {"players": players, "rounds": [
            rnd(["a1", "a2", "b1"], winner=1),                     # team 0 was 3v5: man down, and lost
            rnd(["a1", "a2", "b1", "b2", "b3", "b4", "b5"]),       # 3v5, then came back and won
            rnd(["b1", "a1", "b2", "a2", "a3", "b3", "b4", "b5"], winner=0),  # never 2 down while both alive
            rnd([], winner=1, win_condition="DisabledDefuser"),   # planted: no plant event, but the ending says so
            rnd(["a2"], winner=0, plant=True, present=a[1:] + b),  # a1 disconnected, a2 died: 3v5, still a round
            rnd([], winner=None, attack=None),                     # a round the replay can't place
        ]}
        rows = {(r, t): tuple(rest) for r, t, *rest in team_rounds(match)}
        self.assertEqual(len(rows), 12)  # both teams, every round
        self.assertEqual([rows[r, 0][3] for r in range(1, 7)], [1, 1, 0, 0, 1, 0])  # team 0 man down
        self.assertEqual([rows[r, 1][3] for r in range(1, 7)], [0, 1, 0, 0, 0, 0])  # 1v3 during the comeback
        self.assertEqual([rows[r, 0][2] for r in range(1, 7)], [0, 0, 0, 1, 1, 0])  # planted
        # back to even after being man down: 3v5 back to 3v3 in the comeback; team 1 went 1v3 and was wiped out
        self.assertEqual([rows[r, 0][4] for r in range(1, 7)], [0, 1, 0, 0, 0, 0])
        self.assertEqual([rows[r, 1][4] for r in range(1, 7)], [0, 0, 0, 0, 0, 0])
        self.assertEqual(rows[1, 0][:2], ("attack", 0))
        self.assertEqual(rows[1, 1][:2], ("defense", 1))
        self.assertEqual(rows[6, 0][:2], (None, None))
        # the opening duel: lost by the team of the round's first death (a1 left round 5, so a2's was its first)
        self.assertEqual([rows[r, 0][5] for r in range(1, 7)], [0, 0, 1, None, 0, None])
        self.assertEqual([rows[r, 1][5] for r in range(1, 7)], [1, 1, 0, None, 1, None])

    def test_the_opening_duel_is_the_players_entries(self):
        """A team lost a round's opening duel exactly when one of its players has that round's entry death."""
        team_of = {p["name"]: p["team"] for p in SAMPLE_MATCH["players"]}
        entry_deaths = {(b.round_num, team_of[name]) for name, stats in compute_match_metrics(SAMPLE_MATCH).items()
                        for b in stats.round_breakdown if b.entry_death}
        numbers = [rnd["round_num"] for rnd in SAMPLE_MATCH["rounds"]]
        openings = {(numbers[r - 1], team): opening for r, team, *_, opening in team_rounds(SAMPLE_MATCH)}
        self.assertTrue(entry_deaths)
        self.assertEqual({k for k, won in openings.items() if won == 0}, entry_deaths)
        self.assertEqual({k for k, won in openings.items() if won == 1}, {(n, 1 - team) for n, team in entry_deaths})

    def test_a_database_from_before_opening_duels(self):
        """Its rounds stay, with no opening duel (NULL) until each match is added again."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "stats.db"
            with StatsDB(path) as db:
                db.import_match("Match-0", dict(copy.deepcopy(SAMPLE_MATCH), match_id="m0"), files=1)
                db._conn.executescript(  # as data version 4 left it
                    "CREATE TABLE old AS SELECT match_id, round, team, side, won, planted, man_down, back_to_even "
                    "FROM team_rounds; DROP TABLE team_rounds; ALTER TABLE old RENAME TO team_rounds; "
                    "UPDATE stats_meta SET value = '4' WHERE key = 'data';")
            for _ in range(2):  # the column is added once
                with StatsDB(path) as db:
                    self.assertEqual(db.query("SELECT COUNT(*) AS n, COUNT(opening) AS known FROM team_rounds"),
                                     [{"n": 2 * len(SAMPLE_MATCH["rounds"]), "known": 0}])
            with StatsDB(path) as db:
                db.import_match("Match-1", dict(copy.deepcopy(SAMPLE_MATCH), match_id="m1"), files=1)
                db.import_match("Match-0", dict(copy.deepcopy(SAMPLE_MATCH), match_id="m0"), files=1)  # again
                known = db.query("SELECT match_id, COUNT(opening) AS n FROM team_rounds GROUP BY match_id")
                every = sum(opening is not None for *_, opening in team_rounds(SAMPLE_MATCH))
                self.assertGreater(every, 0)
                self.assertEqual({r["match_id"]: r["n"] for r in known}, {"m0": every, "m1": every})

    def test_older_matches_count_their_opening_duels_from_their_replays(self):
        """fill_in counts a match's opening duels from its replay read again, and touches nothing else."""
        picked = [TEAM0[0], TEAM1[0]]
        self.db.import_match("Match-0", dict(copy.deepcopy(SAMPLE_MATCH), match_id="m0"), files=1, players=picked)
        self.db.import_match("Match-1", dict(copy.deepcopy(SAMPLE_MATCH), match_id="m1"), files=1, players=picked)
        self.assertEqual(self.db.to_fill(), [])
        with self.db._conn:  # as a match added before data version 5 has it
            self.db._conn.execute("UPDATE team_rounds SET opening = NULL WHERE match_id = 'm0'")
        self.assertEqual([(r["match_id"], r["source"], r["openings"], r["clutch_attempts"]) for r in self.db.to_fill()],
                         [("m0", "Match-0", 1, 0)])
        before = {t: self.db.query(f"SELECT * FROM {t} ORDER BY 1, 2, 3") for t in ("match_players", "round_players")}
        rounds = {r for r, _team, *_, opening in team_rounds(SAMPLE_MATCH) if opening is not None}
        self.assertEqual(self.db.fill_in("m0", dict(copy.deepcopy(SAMPLE_MATCH), match_id="m1")), 0)  # not it
        grown = dict(copy.deepcopy(SAMPLE_MATCH), match_id="m0")
        grown["rounds"] = [*grown["rounds"], copy.deepcopy(grown["rounds"][-1])]  # its replay has a round more now
        self.assertEqual(self.db.fill_in("m0", grown), 0)  # its rounds wouldn't line up: Update reads it whole
        self.assertEqual(self.db.fill_in("m0", dict(copy.deepcopy(SAMPLE_MATCH), match_id="m0")), len(rounds))
        self.assertEqual(self.db.to_fill(), [])
        self.assertEqual(self.db.fill_in("m0", dict(copy.deepcopy(SAMPLE_MATCH), match_id="m0")), 0)  # once
        filled = self.db.query("SELECT round, team, opening FROM team_rounds WHERE match_id = 'm0' ORDER BY 1, 2")
        other = self.db.query("SELECT round, team, opening FROM team_rounds WHERE match_id = 'm1' ORDER BY 1, 2")
        self.assertEqual(filled, other)  # the same as a match added now
        self.assertEqual({t: self.db.query(f"SELECT * FROM {t} ORDER BY 1, 2, 3") for t in before}, before)

    def test_a_database_from_before_clutch_attempts(self):
        """Its rounds stay, with no clutches played (NULL), and to_fill lists their matches until each is counted."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "stats.db"
            with StatsDB(path) as db:
                db.import_match("Match-0", dict(copy.deepcopy(SAMPLE_MATCH), match_id="m0"), files=1)
                db._conn.executescript(  # as data version 5 left it
                    "ALTER TABLE round_players DROP COLUMN clutch_attempt; "
                    "UPDATE stats_meta SET value = '5' WHERE key = 'data';")
            for _ in range(2):  # the column is added once
                with StatsDB(path) as db:
                    self.assertEqual(db.query("SELECT COUNT(*) > 0 AS rows, COUNT(clutch_attempt) AS known "
                                              "FROM round_players"), [{"rows": 1, "known": 0}])
                    self.assertEqual([(r["match_id"], r["openings"], r["clutch_attempts"]) for r in db.to_fill()],
                                     [("m0", 0, 1)])
            with StatsDB(path) as db:
                db.import_match("Match-1", dict(copy.deepcopy(SAMPLE_MATCH), match_id="m1"), files=1)
                self.assertEqual([r["match_id"] for r in db.to_fill()], ["m0"])
                self.assertGreater(db.fill_in("m0", dict(copy.deepcopy(SAMPLE_MATCH), match_id="m0")), 0)
                self.assertEqual(db.to_fill(), [])

    def test_older_matches_count_their_clutch_attempts_from_their_replays(self):
        """Each player's clutch played in a round, won or lost (its size), as compute_match_metrics counts it: saved
        when a match is added, and counted by fill_in from the replay read again for a match added before (data
        version 6), touching nothing else."""
        index_of = {rnd["round_num"]: i for i, rnd in enumerate(SAMPLE_MATCH["rounds"], 1)}
        expected = {(index_of[b.round_num], name.casefold()): int((b.clutch_attempt or b.clutch)[-1])
                    for name, s in compute_match_metrics(SAMPLE_MATCH).items() for b in s.round_breakdown
                    if b.clutch_attempt or b.clutch}
        self.assertTrue(expected)
        for n in (0, 1):
            self.db.import_match(f"Match-{n}", dict(copy.deepcopy(SAMPLE_MATCH), match_id=f"m{n}"), files=1)
        played = "SELECT round, player_key, clutch, clutch_attempt FROM round_players WHERE match_id = ? ORDER BY 1, 2"
        saved = self.db.query(played, ["m1"])
        self.assertEqual({(r["round"], r["player_key"]): r["clutch_attempt"] for r in saved if r["clutch_attempt"]},
                         expected)
        self.assertTrue(all(r["clutch_attempt"] == 0 for r in saved if (r["round"], r["player_key"]) not in expected))
        self.assertTrue(all(r["clutch_attempt"] == r["clutch"] for r in saved if r["clutch"]))  # a clutch won: played
        with self.db._conn:  # as a match added before data version 6 has it
            self.db._conn.execute("UPDATE round_players SET clutch_attempt = NULL WHERE match_id = 'm0'")
        self.assertEqual([(r["match_id"], r["openings"], r["clutch_attempts"]) for r in self.db.to_fill()],
                         [("m0", 0, 1)])
        before = {t: self.db.query(f"SELECT * FROM {t} ORDER BY 1, 2, 3") for t in ("match_players", "team_rounds")}
        self.assertEqual(self.db.fill_in("m0", dict(copy.deepcopy(SAMPLE_MATCH), match_id="m1")), 0)  # not it
        self.assertEqual(self.db.fill_in("m0", dict(copy.deepcopy(SAMPLE_MATCH), match_id="m0")),
                         len(SAMPLE_MATCH["rounds"]))  # every round: none played is counted too, as 0
        self.assertEqual((self.db.to_fill(), self.db.fill_in("m0", dict(copy.deepcopy(SAMPLE_MATCH), match_id="m0"))),
                         ([], 0))  # once
        self.assertEqual(self.db.query(played, ["m0"]), saved)  # the same as a match added now
        self.assertEqual({t: self.db.query(f"SELECT * FROM {t} ORDER BY 1, 2, 3") for t in before}, before)

    def test_only_the_picked_players_are_kept(self):
        picked = [TEAM0[0], TEAM0[1].upper(), TEAM1[0]]  # any case
        self.db.import_match("demo", SAMPLE_MATCH, files=9, players=picked)
        rows = {r["player"]: r for r in self.db.query("SELECT * FROM match_players")}
        self.assertEqual(set(rows), {TEAM0[0], TEAM0[1], TEAM1[0]})
        self.assertEqual({r["player"] for r in self.db.query("SELECT DISTINCT player FROM round_players")}, set(rows))
        stats = compute_match_metrics(SAMPLE_MATCH)  # EPS is still against everyone in the match
        for name, row in rows.items():
            self.assertAlmostEqual(row["rating"], stats[name].rating)
        # the match's rounds still count for both teams
        self.assertEqual(self.db.query("SELECT COUNT(*) AS n FROM team_rounds")[0]["n"], 2 * len(SAMPLE_MATCH["rounds"]))
        self.assertEqual(self.db.added("demo")["players"], [TEAM0[0], TEAM0[1], TEAM1[0]])
        self.assertIsNone(self.db.added("another folder"))

    def test_a_teams_matches(self):
        self.db.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH)
        mixed = copy.deepcopy(SAMPLE_MATCH)  # two of the team swapped to the other side
        mixed["match_id"] = "mixed"
        for p in mixed["players"]:
            if p["name"] in TEAM0[3:]:
                p["team"] = 1
        self.db.import_match("Match-2026-09-21_19-00-00-1", mixed)
        rows = self.db.team_matches([n.upper() for n in TEAM0])  # any case
        self.assertEqual([(r["match_id"], r["team"], r["n"]) for r in rows],
                         [("mixed", 0, 3), (SAMPLE_MATCH["match_id"], 0, 5)])  # newest first
        score = SAMPLE_MATCH["final_score"]
        self.assertEqual(rows[1]["won"], int(score[0] > score[1]))
        self.assertEqual([r["match_id"] for r in self.db.team_matches(TEAM0, min_players=4)], [SAMPLE_MATCH["match_id"]])
        self.assertEqual(self.db.team_matches([]), [])

    def test_nobody_picked_who_played_adds_nothing(self):
        for players in ([], ["Nobody"], [" "]):
            with self.subTest(players=players), self.assertRaises(NotAdded):
                self.db.import_match("demo", SAMPLE_MATCH, players=players)
        self.assertEqual(self.db.summary()["matches"], 0)

    def test_adding_again_replaces_never_doubles(self):
        self.db.import_match("demo", SAMPLE_MATCH, files=5, players=TEAM0)
        self.db.import_match("demo", SAMPLE_MATCH, files=9, players=TEAM0[:2])  # picked again: just these two
        self.assertEqual(self.db.summary()["matches"], 1)
        self.assertEqual(self.db.players_by_match(), {SAMPLE_MATCH["match_id"]: sorted(TEAM0[:2], key=str.casefold)})
        self.assertEqual(self.db.added("demo")["files"], 9)

    def test_remove_a_match(self):
        self.db.import_match("demo", SAMPLE_MATCH)
        self.db.import_match("other", dict(SAMPLE_MATCH, match_id="other"))
        self.db.remove_match(SAMPLE_MATCH["match_id"])
        self.assertEqual([r["match_id"] for r in self.db.match_list()], ["other"])
        for table in ("match_players", "round_players", "team_rounds"):
            self.assertEqual(self.db.query(f"SELECT DISTINCT match_id FROM {table}"), [{"match_id": "other"}])
        self.db.import_match("third", dict(SAMPLE_MATCH, match_id="third"))
        self.db.remove_match("other", "third")  # several at once
        self.assertEqual(self.db.match_list(), [])

    def test_the_same_match_in_two_folders_keeps_the_fuller_one_in_any_order(self):
        # seen in real replays: an aborted recording shares its match id with the real match after it
        stub = copy.deepcopy(SAMPLE_MATCH)
        stub["rounds"] = stub["rounds"][:1]
        with StatsDB(":memory:") as db:  # the stub first: the full match replaces it
            db.import_match("stub", stub, files=1)
            db.import_match("full", SAMPLE_MATCH, files=9)
            self.assertEqual([r["source"] for r in db.query("SELECT source FROM matches")], ["full"])
            self.assertEqual(db.query("SELECT SUM(rounds) AS r FROM match_players")[0]["r"],
                             sum(s.rounds_played for s in compute_match_metrics(SAMPLE_MATCH).values()))
            with self.assertRaisesRegex(NotAdded, "already in your stats from full"):  # and never the other way
                db.import_match("stub", stub, files=1)
            self.assertEqual([r["source"] for r in db.query("SELECT source FROM matches")], ["full"])

    def test_a_recording_with_no_players_is_not_added(self):
        empty = dict(copy.deepcopy(SAMPLE_MATCH), players=[])
        with self.assertRaisesRegex(NotAdded, "no players"):
            self.db.import_match("aborted", empty, files=1)
        self.assertEqual(self.db.summary()["matches"], 0)

    def test_a_match_without_an_id_uses_its_folder(self):
        match = copy.deepcopy(SAMPLE_MATCH)
        match["match_id"] = "unknown"
        self.assertEqual(self.db.import_match("Match-X", match), "folder:Match-X")

    def test_rosters(self):
        self.db.save_roster("Varsity", ["Fabian", " Kanto ", ""])
        self.db.save_roster("varsity", ["Bosco"])  # same team, any case: replaced
        self.db.save_roster("JV", ["Paluh"])
        self.assertEqual(self.db.rosters(), {"JV": ["Paluh"], "varsity": ["Bosco"]})
        self.db.delete_roster("JV")
        self.assertEqual(list(self.db.rosters()), ["varsity"])

    def test_teammates_and_match_list(self):
        self.db.import_match("demo", SAMPLE_MATCH)
        mates = self.db.teammates(TEAM0[0])
        self.assertEqual(len(mates), 4)
        self.assertTrue(all(name in TEAM0 and n == 1 for name, n in mates))
        rows = self.db.match_list(TEAM0[0])
        self.assertEqual((rows[0]["player"], rows[0]["won"]), (TEAM0[0], 1))

    def test_named_reads_give_what_the_pages_used_to_ask_for(self):
        match_id = self.db.import_match("demo", SAMPLE_MATCH)
        me = TEAM0[0]
        rounds = self.db.round_results(match_id, me.upper())
        self.assertEqual(rounds, self.db.query("SELECT round, side, won FROM round_players WHERE match_id = ? "
                                               "AND player_key = ? ORDER BY round", (match_id, me.casefold())))
        self.assertEqual(len(rounds), len(SAMPLE_MATCH["rounds"]))
        self.assertEqual(self.db.round_results(match_id),
                         self.db.query("SELECT round, side, won FROM team_rounds WHERE match_id = ? AND team = 0 "
                                       "ORDER BY round", (match_id,)))
        line = self.db.player_line(match_id, me)
        self.assertEqual(line["rounds"], len(SAMPLE_MATCH["rounds"]))
        self.assertIsNone(self.db.player_line(match_id, "Nobody"))
        picks = self.db.operator_picks(me, match_id)
        self.assertEqual(sum(p["n"] for p in picks), len(rounds))
        self.assertEqual(self.db.operator_picks(me), picks)  # one match: the same over all of them
        self.assertEqual(self.db.operator_picks(me, "other match"), [])
        self.assertEqual(self.db.count_in_stats([match_id, "other match"]), 1)
        self.assertEqual(self.db.count_in_stats([]), 0)
        self.assertEqual(self.db.most_played("map"), [SAMPLE_MATCH["map"]])
        operators = self.db.most_played("operator", limit=3)
        self.assertEqual(len(operators), 3)
        self.assertLessEqual(set(operators), set(self.db.distinct("operator")))

    def test_folder_times(self):
        self.assertEqual(played_at_from_folder("Match-2026-09-25_22-55-04-8956"), "2026-09-25 22:55:04")
        self.assertIsNone(played_at_from_folder("my upload"))

    def test_a_match_is_dated_by_its_folder_like_the_dashboard_picker(self):
        match = copy.deepcopy(SAMPLE_MATCH)
        match["played_at"] = "2026-09-20 19:01:30"  # when its first round started
        self.db.import_match("Match-2026-09-20_19-00-02-1", match)
        self.db.import_match("an upload", dict(match, match_id="another"))  # no time in the name
        self.assertEqual({r["source"]: r["played_at"] for r in self.db.query("SELECT source, played_at FROM matches")},
                         {"Match-2026-09-20_19-00-02-1": "2026-09-20 19:00:02", "an upload": "2026-09-20 19:01:30"})

    def test_times_as_people_read_them(self):
        year = datetime.now().year
        self.assertEqual(nice_time(f"{year}-09-25 22:55:04"), "Sep 25, 10:55 PM")
        self.assertEqual(nice_time(f"{year}-09-25 00:05:00"), "Sep 25, 12:05 AM")
        self.assertEqual(nice_time(f"{year - 1}-12-31 12:00:00"), f"Dec 31, {year - 1}, 12:00 PM")
        self.assertEqual(nice_day(f"{year}-09-21 18:00:00"), "Sep 21")
        self.assertEqual(nice_day("2026-09"), "Sep 2026")
        self.assertEqual((nice_time(None), nice_day("not a date")), ("", "not a date"))


class TestRenamedPlayers(unittest.TestCase):
    """A player who changes their name is one player: the same Ubisoft account under each name, or names linked by
    hand. They're shown by the name they played their latest match under, and each match names them as it did."""

    def setUp(self):
        self.db = StatsDB(":memory:")
        self.addCleanup(self.db.close)

    def add(self, day, **names):
        """small_match() played on September `day`, its players under these names (a1="Ana": a1 is Ana)."""
        match = dict(renamed(small_match(), **names), match_id=f"m{day}")
        return self.db.import_match(f"Match-2026-09-{day}_19-00-00-1", match, players=["Ana", "Ana2", "a1", "a2"])

    def test_the_replay_says_whose_account_each_player_is(self):
        self.assertEqual({p["name"]: p["profile_id"] for p in small_match()["players"]}["a1"], "p-a1")
        self.add(20, a1="Ana")
        self.assertEqual(self.db.query("SELECT player, profile_id FROM match_players ORDER BY 1"),
                         [{"player": "Ana", "profile_id": "p-a1"}, {"player": "a2", "profile_id": "p-a2"}])

    def test_a_new_name_is_the_same_player(self):
        for day, name in ((21, "Ana2"), (20, "Ana")):  # in either order
            self.add(day, a1=name)
        db = self.db
        self.assertEqual(db.players(), {"ana2": "Ana2", "a2": "a2"})
        self.assertEqual(db.summary()["players"], 2)
        self.assertEqual((db.me(), db.key_of("ANA"), db.key_of("Nobody")), ("Ana2", "ana2", "nobody"))
        self.assertEqual((db.names_of("ana"), db.other_names(), db.shown_name("ana")),
                         (["Ana2", "Ana"], {"Ana": "ana2"}, "Ana2"))
        self.assertEqual(db.query("SELECT match_id, player, player_key FROM round_players WHERE round = 1 AND "
                                  "player_key = 'ana2' ORDER BY 1"),  # each match names them as it did
                         [{"match_id": "m20", "player": "Ana", "player_key": "ana2"},
                          {"match_id": "m21", "player": "Ana2", "player_key": "ana2"}])
        self.assertEqual([(r["operator"], r["n"]) for r in db.operator_picks("Ana")], [("Sledge", 2), ("Thermite", 2)])
        self.assertEqual([r["player"] for r in db.match_list("Ana")], ["Ana2", "Ana"])
        self.assertEqual(len(db.round_results("m20", "Ana2")), 2)
        self.assertEqual(db.teammates("Ana"), [("a2", 2)])
        self.assertEqual([r["n"] for r in db.team_matches(["Ana", "a2"], 2)], [2, 2])
        db.remove_match("m21")  # the newest name with it
        self.assertEqual((db.players(), db.other_names(), db.me()), ({"ana": "Ana", "a2": "a2"}, {}, "Ana"))

    def test_who_you_are_is_worked_out_again_only_when_the_stats_change(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "stats.db"
            with StatsDB(path) as db, StatsDB(path) as other:
                db.import_match("Match-2026-09-20_19-00-00-1", dict(small_match(), match_id="m20"))
                asked = []
                db._conn.set_trace_callback(lambda sql: asked.append(sql) if "GROUP BY recorder" in sql else None)
                self.assertEqual([db.me() for _ in range(3)], ["a1"] * 3)
                self.assertEqual(len(asked), 1)  # every page asks, some once for each upcoming opponent
                # a newer match recorded by a2 (another PC's, say), added on another connection: as many, but newer
                other.import_match("Match-2026-09-21_19-00-00-1", dict(small_match(), match_id="m21",
                                                                       recording_player="a2"))
                self.assertEqual(db.me(), "a2")
                db.remove_match("m21")  # and a change made here
                self.assertEqual(db.me(), "a1")
                db.viewer = "a2"  # a team profile picked: whose view, not whose replays
                self.assertEqual(db.me(), "a2")
                self.assertEqual(len(asked), 3)

    def test_nothing_read_in_a_change_that_is_undone_is_kept(self):
        """A change undone (an error partway, say) leaves the database's change counts as they were, so who you are
        and whose names are whose, read while it was under way, are read again after."""
        db = self.db
        self.add(20)
        self.assertEqual((db.me(), db.key_of("a2")), ("a1", "a2"))
        with self.assertRaises(RuntimeError), db._conn:
            db._conn.execute("UPDATE matches SET recorder = 'a2'")
            db._conn.execute("UPDATE match_players SET player_key = 'other' WHERE player = 'a2'")
            self.assertEqual((db.me(), db.key_of("a2")), ("a2", "other"))
            raise RuntimeError("undone")
        self.assertEqual((db.me(), db.key_of("a2")), ("a1", "a2"))

    def test_names_linked_by_hand(self):
        """Two accounts (a second one, or a name changed before replays said whose account it was) are one player
        once they're linked, and two again once they're unlinked."""
        self.add(20, a1="Ana")
        self.add(21, a1="Ana2", **{"p-a1": "p-other"})  # another account
        db = self.db
        self.assertEqual(db.summary()["players"], 3)
        for name, same_as, why in (("Ana", "Nobody", "Pick two players"), ("Ana", "a2", "played in the same match")):
            with self.subTest(why), self.assertRaisesRegex(BadLink, why):
                db.link_players(name, same_as)
        db.link_players("ANA2", "ana")
        self.assertEqual((db.players(), db.links(), db.other_names()),
                         ({"ana2": "Ana2", "a2": "a2"}, [("ana", "ana2")], {"Ana": "ana2"}))
        with self.assertRaisesRegex(BadLink, "already counted as one player"):
            db.link_players("Ana", "Ana2")
        self.assertEqual((db.as_seen("ANA"), db.shown_name("ANA"), db.as_seen("Nobody ")), ("Ana", "Ana2", "Nobody"))
        self.assertEqual(db.query("SELECT kind, key, removed FROM sync_stamps WHERE kind = 'link'"),
                         [{"kind": "link", "key": "ana\nana2", "removed": 0}])
        db.unlink_players("Ana2", "Ana")
        self.assertEqual((db.players(), db.links(), db.key_of("Ana")), ({"ana": "Ana", "ana2": "Ana2", "a2": "a2"},
                                                                         [], "ana"))
        self.assertEqual(db.query("SELECT removed FROM sync_stamps WHERE kind = 'link'"), [{"removed": 1}])

    def test_unlinking_doesnt_part_one_account(self):
        self.add(20, a1="Ana")
        self.add(21, a1="Ana2")
        self.db.unlink_players("Ana", "Ana2")  # nothing linked them by hand
        self.assertEqual((self.db.key_of("Ana"), self.db.links()), ("ana2", []))

    def test_their_goals_and_teams_follow_them(self):
        self.add(20, a1="Ana")
        self.db.save_goal("Ana", "kd", 1.2)
        self.db.save_roster("Duo", ["ana", "a2"])
        self.add(21, a1="Ana2")
        db = self.db
        self.assertEqual((db.goals("Ana2"), db.goals("ana")), ({"kd": 1.2}, {"kd": 1.2}))
        self.assertEqual(db.rosters(), {"Duo": ["Ana2", "a2"]})
        self.assertEqual(db.library()["team"]["duo"]["players"], ["ana", "a2"])  # as saved: each PC shows it so
        db.save_goal("Ana2", "hs", 0.5)  # under their key now, the old one's goals with them
        self.assertEqual(db._every_goal(), {"ana2": {"kd": 1.2, "hs": 0.5}})
        self.assertEqual(db.query("SELECT key, removed FROM sync_stamps WHERE kind = 'goals' ORDER BY key"),
                         [{"key": "ana", "removed": 1}, {"key": "ana2", "removed": 0}])

    def test_goals_set_under_each_name_before_a_link_are_all_kept(self):
        """Two accounts with goals of their own, linked: every goal shows, and saving one keeps the rest (the ones
        under their key winning where both names had one)."""
        self.add(20, a1="Ana")
        self.add(21, a1="Ana2", **{"p-a1": "p-other"})  # another account: two players until linked
        db = self.db
        db.save_goal("Ana", "kd", 1.2)
        db.save_goal("Ana", "adr", 70)
        db.save_goal("Ana2", "hs", 0.5)
        db.save_goal("Ana2", "adr", 80)
        db.link_players("Ana2", "Ana")
        self.assertEqual(db.goals("Ana"), {"kd": 1.2, "hs": 0.5, "adr": 80.0})  # their key: ana2
        db.save_goal("Ana", "kost", 0.7)
        self.assertEqual(db._every_goal(), {"ana2": {"kd": 1.2, "hs": 0.5, "adr": 80.0, "kost": 0.7}})

    def test_adding_many_works_out_who_is_who_once(self):
        with self.db.adding_many():
            self.add(20, a1="Ana")
            self.add(21, a1="Ana2")
            self.assertEqual(self.db.key_of("Ana"), "ana")  # not yet
        self.assertEqual(self.db.key_of("Ana"), "ana2")

    def test_a_database_from_before_accounts_were_counted(self):
        """Its players have no accounts (NULL), so a new name is a new player until fill_in counts them from each
        match's replay read again, touching nothing else."""
        replays = {day: dict(renamed(small_match(), a1=name), match_id=f"m{day}") for day, name in ((20, "Ana"),
                                                                                                    (21, "Ana2"))}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "stats.db"
            with StatsDB(path) as db:
                for day, match in replays.items():
                    db.import_match(f"Match-2026-09-{day}_19-00-00-1", match, players=["Ana", "Ana2"])
                db._conn.executescript(  # as data version 7 left it, with the two names two players
                    "ALTER TABLE match_players DROP COLUMN profile_id; DROP TABLE player_links;"
                    " UPDATE match_players SET player_key = lower(player); UPDATE round_players SET player_key ="
                    " lower(player); UPDATE stats_meta SET value = '7' WHERE key = 'data';")
            for _ in range(2):  # the column is added once
                with StatsDB(path) as db:
                    self.assertEqual(db.query("SELECT DISTINCT profile_id FROM match_players"), [{"profile_id": None}])
                    self.assertEqual([(r["match_id"], r["accounts"]) for r in db.to_fill()], [("m21", 1), ("m20", 1)])
                    self.assertEqual(db.players(), {"ana": "Ana", "ana2": "Ana2"})
            with StatsDB(path) as db:
                before = db.query("SELECT * FROM round_players ORDER BY 1, 2")
                self.assertEqual([db.fill_in(f"m{day}", match) for day, match in replays.items()], [1, 1])
                self.assertEqual((db.to_fill(), db.players()), ([], {"ana2": "Ana2"}))
                self.assertEqual([dict(r, player_key=r["player"].lower()) for r in
                                  db.query("SELECT * FROM round_players ORDER BY 1, 2")], before)


class TestAddedByAnEarlierVersion(unittest.TestCase):
    """An earlier version added every replay on its own, with every player in it. Those matches wait
    to be checked, apart from the ones saved to a season, which were confirmed there."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "stats.db"
        with StatsDB(self.path) as db:
            db.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH, files=9)
            db.import_match("Match-2026-09-21_19-00-00-1", dict(SAMPLE_MATCH, match_id="ranked"), files=9)
            db._conn.execute("DELETE FROM stats_meta WHERE key = 'data'")  # as 1.3.2 left it
            db._conn.commit()

    def test_they_wait_to_be_checked(self):
        with StatsDB(self.path) as db:
            self.assertEqual(db.summary()["matches"], 0)
            self.assertEqual(db.players(), {})
            waiting = db.to_check()
            self.assertEqual([r["match_id"] for r in waiting], ["ranked", SAMPLE_MATCH["match_id"]])  # newest first
            self.assertEqual(len(waiting[0]["players"]), len(TEAM0 + TEAM1))
            self.assertIn((TEAM1[0], 1), waiting[0]["players"])
        with StatsDB(self.path) as db:  # only once: what's confirmed later stays
            db.confirm_checked("ranked", [TEAM0[0]])
        with StatsDB(self.path) as db:
            self.assertEqual(db.players_by_match(), {"ranked": [TEAM0[0]]})
            self.assertEqual([r["match_id"] for r in db.to_check()], [SAMPLE_MATCH["match_id"]])

    def test_confirming_keeps_just_the_picked_players(self):
        with StatsDB(self.path) as db:
            with self.assertRaises(NotAdded):
                db.confirm_checked("ranked", [])
            with self.assertRaises(NotAdded):
                db.confirm_checked("ranked", ["Nobody"])
            db.confirm_checked("ranked", [TEAM0[0].upper(), TEAM0[1]])
            self.assertEqual(db.players_by_match(), {"ranked": sorted(TEAM0[:2], key=str.casefold)})
            self.assertEqual(db.query("SELECT COUNT(*) AS n FROM team_rounds")[0]["n"], 2 * len(SAMPLE_MATCH["rounds"]))
            self.assertEqual(db.query("SELECT COUNT(*) AS n FROM review_match_players WHERE match_id = 'ranked'"),
                             [{"n": 0}])
            db.remove_match(SAMPLE_MATCH["match_id"])
            self.assertEqual(db.to_check(), [])

    def test_adding_it_again_from_its_replay_replaces_the_one_waiting(self):
        with StatsDB(self.path) as db:
            db.import_match("Match-2026-09-21_19-00-00-1", dict(SAMPLE_MATCH, match_id="ranked"), players=TEAM0[:1])
            self.assertEqual([r["match_id"] for r in db.to_check()], [SAMPLE_MATCH["match_id"]])
            self.assertEqual(db.players_by_match(), {"ranked": TEAM0[:1]})

    def test_keep_just_the_recorder_in_all_of_them(self):
        with StatsDB(self.path) as db:
            db._conn.execute("UPDATE review_matches SET recorder = ?", (TEAM0[0].upper(),))
            db._conn.execute("UPDATE review_matches SET recorder = 'Nobody' WHERE match_id = 'ranked'")
            db._conn.commit()
            self.assertEqual(db.keep_recorders(), (1, 1))  # not in "ranked", so it still waits
            self.assertEqual(db.players_by_match(), {SAMPLE_MATCH["match_id"]: [TEAM0[0]]})
            self.assertEqual([r["match_id"] for r in db.to_check()], ["ranked"])

    def test_a_match_saved_to_a_season_stays_with_the_players_saved(self):
        from season_stats import StatsManager

        with StatsManager(self.path, season="S1") as tracker:  # the season tracker shares the file
            tracker.add_players(TEAM0[:2] + ["Nobody"])
            tracker.log_match(SAMPLE_MATCH)
        with StatsDB(self.path) as db:
            self.assertEqual(db.players_by_match(), {SAMPLE_MATCH["match_id"]: sorted(TEAM0[:2], key=str.casefold)})
            self.assertEqual([r["match_id"] for r in db.to_check()], ["ranked"])

    def test_matches_waiting_are_found_by_index(self):
        with StatsDB(self.path) as db:
            for table in ("matches", "match_players", "round_players", "team_rounds"):
                plan = " ".join(r[3] for r in db._conn.execute(
                    f"EXPLAIN QUERY PLAN DELETE FROM review_{table} WHERE match_id = ?", ("ranked",)))
                self.assertIn(f"review_{table}_match", plan)

    def test_opening_an_up_to_date_database_writes_nothing(self):
        StatsDB(self.path).close()  # the one-time move into review_*
        with StatsDB(self.path) as db:
            self.assertEqual(db._conn.total_changes, 0)


class TestMatchNotes(unittest.TestCase):
    """A match's type and stage, and its note and video link."""

    def setUp(self):
        self.db = StatsDB(":memory:")
        self.addCleanup(self.db.close)
        for i in range(2):
            match = copy.deepcopy(SAMPLE_MATCH)
            match.update(match_id=f"m{i}", played_at=f"2026-09-2{i} 20:00:00")
            self.db.import_match(f"Match-{i}", match, files=1)

    def test_save_change_and_clear(self):
        self.db.save_note("m0", "  good retakes  ", "youtu.be/abc")
        self.assertEqual(self.db.notes(), {"m0": {"note": "good retakes", "vod": "https://youtu.be/abc"}})
        self.db.save_note("m1", "ours")
        self.db.save_note("m0")
        self.assertEqual(set(self.db.notes()), {"m1"})

    def types(self):
        return {r["match_id"]: (r["type"], r["stage"]) for r in self.db.match_list()}

    def test_types_and_stages(self):
        said = self.db.match_list()[0]["match_type"]  # what the replays say
        self.assertEqual(self.types(), {"m0": (said, None), "m1": (said, None)})
        self.db.set_type(["m1", "m0"], "Scrim")
        self.db.set_type(["m0"], " game  DAY ", "playoffs: finals")  # typed, and the same as one of the app's
        self.assertEqual(self.types(), {"m0": ("Game day", "Playoffs: Finals"), "m1": ("Scrim", None)})
        self.assertEqual((self.db.types(), self.db.stages()), (["Game day", "Scrim"], ["Playoffs: Finals"]))
        self.db.set_type(["m1"], "Tryout", "Week 2")  # a team's own
        self.db.set_type(["m0"], "tryout", "Swiss stage")
        self.assertEqual((self.db.types(), self.db.stages()), (["Tryout"], ["Swiss stage", "Week 2"]))
        self.assertEqual({r["type"] for r in self.db.team_matches(TEAM0)}, {"Tryout"})
        self.db.set_type(["m0", "m1"], "Practice")  # each keeps its stage
        self.assertEqual(self.types(), {"m0": ("Practice", "Swiss stage"), "m1": ("Practice", "Week 2")})
        self.db.set_type(["m0"], event="Winter Cup")
        self.assertEqual((self.db.events(), self.types()["m0"]), (["Winter Cup"], ("Practice", "Swiss stage")))
        self.db.set_type(["m0", "m1"], "", "", "")
        self.assertEqual(self.types(), {"m0": (said, None), "m1": (said, None)})
        self.assertEqual(self.db.events(), [])
        with self.assertRaises(BadNote):
            self.db.set_type(["m0"], "x" * (MAX_TYPE + 1))

    def test_tags_from_an_earlier_version_become_types(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "stats.db"
            with StatsDB(path) as db:
                db.import_match("Match-0", dict(copy.deepcopy(SAMPLE_MATCH), match_id="m0"), files=1)
                db.import_match("Match-1", dict(copy.deepcopy(SAMPLE_MATCH), match_id="m1"), files=1)
                with db._conn:
                    db._conn.executemany("INSERT INTO match_notes VALUES (?, ?, '', '', '')",
                                         [("m0", "Official"), ("m1", "Scrim")])
                    db._conn.execute("UPDATE stats_meta SET value = '3' WHERE key = 'data'")
            for _ in range(2):  # once: what's changed since stays changed
                with StatsDB(path) as db:
                    self.assertEqual({r["match_id"]: r["type"] for r in db.match_list()}, {"m0": "Game day", "m1": "Scrim"})

    def test_what_cant_be_saved(self):
        for args in (("m0", "x" * (MAX_NOTE + 1)), ("m0", "", "javascript:alert(1)"), ("m0", "", "file:///C:/Windows"),
                     ("m0", "", "not a link"), ("m0", "", "localhost"), ("m0", "", "https://" + "a" * 600 + ".com"),
                     ("gone", "a note")):
            with self.subTest(args=args), self.assertRaises(BadNote):
                self.db.save_note(*args)
        self.assertEqual(self.db.notes(), {})

    def test_links(self):
        self.assertEqual(clean_vod(""), "")
        self.assertEqual(clean_vod(" https://www.twitch.tv/videos/1 "), "https://www.twitch.tv/videos/1")
        self.assertEqual(clean_vod("HTTP://example.com/v"), "HTTP://example.com/v")
        self.assertEqual(clean_vod("youtube.com/watch?v=x"), "https://youtube.com/watch?v=x")
        for bad in ("https://", "https://exa mple.com", "ftp://example.com", "https://[::1"):
            with self.subTest(link=bad), self.assertRaises(BadNote):
                clean_vod(bad)

    def test_a_note_and_type_stay_when_the_match_is_added_again_and_go_with_it(self):
        self.db.set_type(["m0"], "Scrim")
        self.db.save_note("m0", "keep me")
        match = copy.deepcopy(SAMPLE_MATCH)
        match.update(match_id="m0", played_at="2026-09-20 20:00:00")
        self.db.import_match("Match-0", match, files=1, players=TEAM0[:1])  # confirmed again, other players
        self.assertEqual((self.db.notes()["m0"]["note"], self.types()["m0"][0]), ("keep me", "Scrim"))
        self.db.remove_match("m0")
        self.assertEqual(self.db.notes(), {})
        self.db.import_match("Match-0", match, files=1)
        self.assertEqual((self.db.notes(), self.db.types()), ({}, []))  # removing it took them too


class TestQueryHelpers(unittest.TestCase):
    def test_only_matches(self):
        db = StatsDB(":memory:")
        self.addCleanup(db.close)
        db.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH, files=9)
        ids = [r["match_id"] for r in db.query("SELECT match_id FROM matches")]

        def count(match_ids):
            only, params = stats_db.only_matches("m", match_ids)
            return db.query(f"SELECT COUNT(*) AS n FROM matches m WHERE 1{only}", params)[0]["n"]

        self.assertEqual(stats_db.only_matches("m", None), ("", []))  # every match: no filter at all
        self.assertEqual((count(None), count(ids), count([]), count(["no such match"])), (1, 1, 0, 0))

    def test_match_result(self):
        row = {"team": 1, "won": 1, "score0": 5, "score1": 7}
        self.assertEqual(stats_db.match_result(row), "Won 7–5")
        self.assertEqual(stats_db.match_result(row | {"team": 0, "won": 0}), "Lost 5–7")
        self.assertEqual(stats_db.match_result(row | {"score0": None}), "Won")
        self.assertEqual(stats_db.match_result(row | {"won": None, "score1": 5}), "Draw 5–5")


if __name__ == "__main__":
    unittest.main()
