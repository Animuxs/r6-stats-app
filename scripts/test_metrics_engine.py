"""Tests for metrics_engine.py and parser.py's normalizer / replay file handling.
Run from scripts/:  python -m unittest"""

from __future__ import annotations

import csv
import io
from collections import Counter
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import file_guard
import parser as replay_parser
from metrics_engine import (
    ATTACK, DEFENSE, PRO_LEAGUE_COLUMNS, RoundBreakdown, compute_match_metrics, kills_between, leaderboard_rows,
    opening_duel_label, opening_duels, pro_league_rows, eps_from_rating, round_eps, round_player_rows, round_rows,
    rounds_text, rows_csv, running_scores, sheet_safe, side_label, side_split, win_condition_label,
)
from parser import (
    ReplayParseError, _stage_match_folder, collect_rec_files, group_by_match, normalize_from_r6_dissect, save_uploads,
)
from file_guard import ReplayScanner
from sample_data import SAMPLE_MATCH

A = ["a1", "a2", "a3", "a4", "a5"]  # team 0
B = ["b1", "b2", "b3", "b4", "b5"]  # team 1


def kill(clock, killer, target, headshot=False):
    return {"type": {"name": "Kill", "id": 0}, "username": killer, "target": target,
            "headshot": headshot, "timeInSeconds": clock}


def plant(clock, username=None):
    fb = {"type": {"name": "DefuserPlantComplete", "id": 3}, "timeInSeconds": clock}
    if username:
        fb["username"] = username
    return fb


def rnd(n, feed, winner=0, attack=0, stats=None):
    teams = [{"name": "Alpha", "score": 0, "won": winner == 0, "role": "Attack" if attack == 0 else "Defense"},
             {"name": "Bravo", "score": 0, "won": winner == 1, "role": "Attack" if attack == 1 else "Defense"}]
    players = [{"username": u, "teamIndex": 0} for u in A] + [{"username": u, "teamIndex": 1} for u in B]
    return {"roundNumber": n, "teams": teams, "players": players, "matchFeedback": feed,
            "map": {"name": "BorderY10", "id": 1}, "matchID": "m1", "stats": stats}


def metrics(*rounds):
    return compute_match_metrics(normalize_from_r6_dissect({"rounds": list(rounds)}))


class TestRoundStats(unittest.TestCase):
    def test_entry_trade_and_clock(self):
        # clock counts down: b1 opens on a1 at 2:50, a2 trades 4 s later
        s = metrics(rnd(0, [kill(170, "b1", "a1"), kill(166, "a2", "b1", headshot=True)]))
        self.assertEqual((s["b1"].entry_kills, s["a1"].entry_deaths), (1, 1))
        self.assertEqual(s["a2"].entry_kills, 0)
        self.assertEqual((s["a1"].trades, s["a2"].trade_kills), (1, 1))
        self.assertEqual((s["a2"].headshots, s["a2"].hs_pct), (1, 100.0))

    def test_no_trade_outside_window(self):
        s = metrics(rnd(0, [kill(170, "b1", "a1"), kill(150, "a2", "b1")]))
        self.assertEqual((s["a1"].trades, s["a2"].trade_kills), (0, 0))

    def test_team_kill_is_death_not_kill(self):
        s = metrics(rnd(0, [kill(170, "a1", "a2")]))
        self.assertEqual((s["a1"].kills, s["a2"].deaths), (0, 1))
        self.assertEqual((s["a2"].entry_deaths, s["a1"].entry_kills), (1, 0))

    def test_kills_between(self):
        """Who killed whom over the match: each kill once, from its killer to its victim, and never a team kill."""
        s = metrics(rnd(1, [kill(170, "b1", "a1"), kill(166, "a2", "b1"), kill(160, "a3", "a4")]),
                    rnd(2, [kill(170, "b1", "a2"), kill(150, "b1", "a1")]))
        self.assertEqual(kills_between(s), Counter({("b1", "a1"): 2, ("a2", "b1"): 1, ("b1", "a2"): 1}))
        self.assertEqual([rb.victims for rb in s["b1"].round_breakdown], [["a1"], ["a2", "a1"]])  # in order
        demo = compute_match_metrics(SAMPLE_MATCH)  # every kill in the K column, and no other
        between = kills_between(demo)
        self.assertEqual({name: sum(n for (killer, _), n in between.items() if killer == name) for name in demo},
                         {name: player.kills for name, player in demo.items()})

    def test_opening_duels(self):
        """Each round's first death: who killed whom, a victim alone for a team kill, nothing when no one died. The
        round list, its plain text and the JSON export all show it."""
        match = normalize_from_r6_dissect({"rounds": [
            rnd(1, [kill(170, "b1", "a1"), kill(166, "a2", "b1")], winner=1),  # b1 opens, a2 trades: still b1's
            rnd(2, [kill(160, "a3", "a4"), kill(150, "b2", "a5")], winner=1),  # a team kill opens it
            rnd(3, [], winner=0)]})
        stats = compute_match_metrics(match)
        duels = opening_duels(stats)
        self.assertEqual(duels, {1: ("b1", "a1"), 2: (None, "a4")})
        self.assertEqual([opening_duel_label(duels.get(n)) for n in (1, 2, 3)], ["b1 killed a1", "a4 died", ""])
        self.assertEqual(opening_duel_label(duels[1], str.upper), "B1 killed A1")  # names written the caller's way
        self.assertEqual([r["opening_duel"] for r in round_rows(match, stats)],
                         [{"killer": "b1", "victim": "a1"}, {"killer": None, "victim": "a4"}, None])
        text = rounds_text(match, stats).splitlines()
        start = text[1].index("Opening duel")
        self.assertEqual([line[start:].split("  ")[0] for line in text[2:]], ["b1 killed a1", "a4 died", "-"])

    def test_clutch_won_and_lost(self):
        feed = [kill(170 - i, "b1", a) for i, a in enumerate(A[1:])]  # a1 alone vs 5
        feed += [kill(100 - i, "a1", b) for i, b in enumerate(B)]     # ...and wins
        s = metrics(rnd(0, feed, winner=0))
        self.assertEqual(s["a1"].clutches[5], 1)
        self.assertEqual(s["a1"].multikill_rounds, 1)
        lost = metrics(rnd(0, feed[:4] + [kill(90, "b2", "a1")], winner=1))
        self.assertEqual(lost["a1"].total_clutches, 0)
        self.assertEqual(lost["a1"].round_breakdown[0].clutch_attempt, "1v5")

    def test_unattributed_plant_goes_to_last_attacker(self):
        feed = [kill(170 - i, "b1", a) for i, a in enumerate(A[1:])] + [plant(60)]
        s = metrics(rnd(0, feed, winner=0, attack=0))
        self.assertEqual((s["a1"].plants, s["a1"].objectives), (1, 1))
        # several attackers alive: nobody is credited
        s = metrics(rnd(0, [plant(60)], winner=0, attack=0))
        self.assertEqual(sum(p.plants for p in s.values()), 0)

    def test_named_plant_and_kost_srv(self):
        s = metrics(rnd(0, [plant(60, "a3"), kill(50, "b1", "a3")]),
                    rnd(1, [kill(170, "a1", "b1")], winner=0))
        a3 = s["a3"]
        self.assertEqual((a3.plants, a3.rounds_played, a3.kost_pct, a3.srv_pct), (1, 2, 100.0, 50.0))

    def test_parser_plant_and_defuse_events_reach_player_stats(self):
        disable = {"type": {"name": "DefuserDisableComplete", "id": 5},
                   "username": "a2", "timeInSeconds": 10}
        match = normalize_from_r6_dissect({"rounds": [
            rnd(0, [plant(60, "a1")], attack=0),
            rnd(1, [disable], attack=1),
        ]})
        stats = compute_match_metrics(match)

        self.assertEqual((stats["a1"].plants, stats["a1"].defuses), (1, 0))
        self.assertEqual((stats["a2"].plants, stats["a2"].defuses), (0, 1))
        self.assertEqual((stats["a1"].objectives, stats["a2"].objectives), (1, 1))

    def test_assists_from_r6_dissect_stats(self):
        s = metrics(rnd(0, [kill(170, "a1", "b1")], stats=[{"username": "a2", "assists": 1}]))
        self.assertEqual(s["a2"].assists, 1)

    def test_pro_league_row_format(self):
        s = metrics(rnd(0, [kill(170, "b1", "a1"), kill(166, "a2", "b1")]),
                    rnd(1, [kill(170, "a2", "b2")]))
        row = next(r for r in pro_league_rows(s) if r["Player"] == "a2")
        self.assertEqual(list(row)[2:], list(PRO_LEAGUE_COLUMNS))
        self.assertEqual((row["KD (+/-)"], row["Entry"], row["KPR"], row["SRV"]), ("2-0 (+2)", "1-0 (+1)", "1", "100%"))
        b1 = next(r for r in pro_league_rows(s) if r["Player"] == "b1")
        self.assertEqual((b1["KD (+/-)"], b1["KOST"]), ("1-1 (0)", "100%"))

    def test_demo_match_eps_centered(self):
        stats = compute_match_metrics(SAMPLE_MATCH)
        mean = sum(p.eps for p in stats.values()) / len(stats)
        self.assertAlmostEqual(mean, 100, delta=1)
        self.assertEqual(sum(p.kills for p in stats.values()), sum(p.deaths for p in stats.values()))

    def test_rows_csv(self):
        rows = leaderboard_rows(compute_match_metrics(SAMPLE_MATCH))
        parsed = list(csv.DictReader(io.StringIO(rows_csv(rows))))
        self.assertEqual(list(parsed[0]), list(rows[0]))  # same columns, same order
        self.assertEqual(parsed, [{k: str(v) for k, v in r.items()} for r in rows])
        self.assertEqual(rows_csv([]), "\r\n")

    def test_csv_names_never_run_as_formulas(self):
        """A gamertag or note starting with = + - @ would run as a formula when a teammate opens the CSV in Excel or
        Google Sheets: it's kept as text. Numbers, and text that's only a number, stay as they are."""
        for name in ("=HYPERLINK(\"http://x\",\"hi\")", "+cmd|' /C calc'!A0", "-Ace-", "@SUM(A1)", "\tTab"):
            self.assertEqual(sheet_safe(name), "'" + name)
        for value in ("Ace", "-3", "+6", "-0.5", "+/-", "12%", "8-2 (+6)", -3, 1.5, None, ""):
            self.assertEqual(sheet_safe(value), value)
        parsed = list(csv.DictReader(io.StringIO(rows_csv([{"Player": "=EVIL()", "K/D": -0.5, "Note": None}]))))
        self.assertEqual(parsed, [{"Player": "'=EVIL()", "K/D": "-0.5", "Note": ""}])


class TestSidesAndOperators(unittest.TestCase):
    @staticmethod
    def with_operators(round_obj, ops):
        for p in round_obj["players"]:
            p["operator"] = {"name": ops[p["username"]], "id": 0}
        return round_obj

    def test_each_round_records_side_operator_and_result(self):
        # r6-dissect numbers rounds from 0; teams swap sides in the second round
        r0 = self.with_operators(rnd(0, [kill(170, "a1", "b1")], winner=0, attack=0),
                                 {**{a: "Ash" for a in A}, **{b: "Jager" for b in B}})
        r1 = self.with_operators(rnd(1, [kill(170, "b2", "a1")], winner=1, attack=1),
                                 {**{a: "Mute" for a in A}, **{b: "Thermite" for b in B}})
        r1["teams"][0]["winCondition"] = "Time"
        stats = compute_match_metrics(normalize_from_r6_dissect({"rounds": [r0, r1]}))
        a1, b1 = stats["a1"].round_breakdown, stats["b1"].round_breakdown
        self.assertEqual([(rb.side, rb.operator, rb.won) for rb in a1],
                         [(ATTACK, "Ash", True), (DEFENSE, "Mute", False)])
        self.assertEqual([(rb.side, rb.operator, rb.won) for rb in b1],
                         [(DEFENSE, "Jäger", False), (ATTACK, "Thermite", True)])
        self.assertEqual(side_split(a1), {
            "attack": {"rounds": 1, "won": 1, "kills": 1, "deaths": 0, "operators": {"Ash": 1}},
            "defense": {"rounds": 1, "won": 0, "kills": 0, "deaths": 1, "operators": {"Mute": 1}},
        })

    def test_unknown_side_and_winner(self):
        r = rnd(0, [])
        for t in r["teams"]:
            t.pop("role")
            t["won"] = False
        rb = metrics(r)["a1"].round_breakdown[0]
        self.assertEqual((rb.side, rb.operator, rb.won), (None, None, None))
        self.assertEqual(side_split([rb]), {})
        self.assertEqual(side_label(rb.side), "")

    def test_round_rows_for_the_json_export(self):
        match = normalize_from_r6_dissect({"rounds": [rnd(0, [], winner=1, attack=0), rnd(1, [], winner=0, attack=1)]})
        rows = round_rows(match, compute_match_metrics(match))
        self.assertEqual([(r["round"], r["attack"], r["defense"], r["winner"]) for r in rows],
                         [(1, "Alpha", "Bravo", "Bravo"), (2, "Bravo", "Alpha", "Alpha")])
        a1 = next(p for p in rows[0]["players"] if p["player"] == "a1")
        self.assertEqual((a1["team"], a1["side"], a1["won"]), ("Alpha", "attack", False))
        self.assertEqual(len(rows[0]["players"]), 10)
        json.dumps(rows)  # plain data, ready to export

    def test_demo_match_has_sides_and_operators(self):
        stats = compute_match_metrics(SAMPLE_MATCH)
        fabian = stats["Fabian"].round_breakdown
        self.assertEqual((fabian[0].side, fabian[0].operator), (ATTACK, "Ash"))
        self.assertEqual((fabian[1].side, fabian[1].operator), (DEFENSE, "Jäger"))
        for s in stats.values():
            for rb in s.round_breakdown:
                self.assertIn(rb.side, (ATTACK, DEFENSE))
                self.assertTrue(rb.operator)

    def test_highlights(self):
        rb = RoundBreakdown(round_num=0, kills=3, entry_kill=True, trade_kills=2, planted=True, clutch="1v2",
                            clutch_attempt="1v2")
        self.assertEqual(rb.highlights(), [("3K", "pos"), ("Entry kill", "pos"), ("Trade kill ×2", "pos"),
                                           ("Planted", "pos"), ("Clutch 1v2", "pos")])
        rb = RoundBreakdown(round_num=0, kills=5, entry_death=True, traded=True, clutch_attempt="1v3")
        self.assertEqual(rb.highlights(), [("ACE", "pos"), ("Entry death", "neg"), ("Traded", ""), ("Lost 1v3", "")])
        self.assertEqual(RoundBreakdown(round_num=0, kills=1).highlights(), [])  # one kill isn't a highlight

    def test_running_score_and_round_exports(self):
        match = normalize_from_r6_dissect({"rounds": [rnd(0, [], winner=1, attack=0), rnd(1, [], winner=0, attack=1),
                                                      rnd(2, [], winner=0, attack=1)]})
        self.assertEqual(running_scores(match), [(0, 1), (1, 1), (2, 1)])
        rows = round_rows(match, compute_match_metrics(match))
        self.assertEqual([r["score"] for r in rows], [[0, 1], [1, 1], [2, 1]])
        flat = round_player_rows(rows)
        self.assertEqual(len(flat), 3 * 10)
        self.assertEqual({k: flat[0][k] for k in ("Round", "Player", "Team", "Side", "Result", "Survived")},
                         {"Round": 1, "Player": "a1", "Team": "Alpha", "Side": "Attack", "Result": "Lost",
                          "Survived": "Yes"})
        text = rounds_text(match, compute_match_metrics(match)).splitlines()
        self.assertEqual(text[0], "Rounds")
        self.assertEqual(text[1].split(),
                         ["Round", "Alpha", "Bravo", "Score", "Opening", "duel", "How", "it", "was", "won", "Site"])
        self.assertEqual(text[2].split()[:5], ["1", "ATK", "DEF", "WIN", "0-1"])
        self.assertEqual(text[4].split()[:5], ["3", "DEF", "WIN", "ATK", "2-1"])

    def test_demo_final_score_matches_its_rounds(self):
        self.assertEqual(list(running_scores(SAMPLE_MATCH)[-1]), SAMPLE_MATCH["final_score"])

    def test_labels(self):
        self.assertEqual(side_label(ATTACK), "⚔\ufe0e Attack")
        self.assertEqual(side_label(DEFENSE), "♜ Defense")
        self.assertEqual(win_condition_label("KilledOpponents"), "Elimination")
        self.assertEqual(win_condition_label("DefusedBomb"), "Defuser detonated")
        self.assertEqual(win_condition_label("unknown"), "")
        self.assertEqual(win_condition_label("SomethingNew"), "SomethingNew")

# what real replays start with: the current format, and the older zstd-compressed one
REC = b"dissect\x00" + bytes(2000)
OLD_REC = b"\x28\xb5\x2f\xfd" + bytes(2000)


class TestReplayFiles(unittest.TestCase):
    def test_zip_with_two_matches_and_grouping(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            zp = td / "m.zip"
            with zipfile.ZipFile(zp, "w") as zf:
                for m in ("Match-A", "Match-B"):
                    for r in ("R01", "R02"):
                        zf.writestr(f"{m}/{m}-{r}.rec", REC)
                zf.writestr("Match-A/._Match-A-R03.rec", REC)  # macOS resource fork
                zf.writestr("Match-A/notes.txt", b"x")
            scanner = ReplayScanner()
            recs = collect_rec_files(zp, td / "out", scanner)
            self.assertEqual(len(recs), 4)
            self.assertEqual(len(scanner.skipped), 2)
            groups = group_by_match(recs)
            self.assertEqual(list(groups), ["Match-A", "Match-B"])
            self.assertEqual([Path(p).name for p in groups["Match-B"]], ["Match-B-R01.rec", "Match-B-R02.rec"])

    def test_source_version_changes_when_a_round_is_added_to_a_match(self):
        import os

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            match = root / "Match-A"
            match.mkdir()
            (match / "Match-A-R01.rec").write_bytes(REC)
            os.utime(match, (1_000_000, 1_000_000))
            os.utime(root, (1_000_000, 1_000_000))
            before = replay_parser.replay_source_version(root)
            (match / "Match-A-R02.rec").write_bytes(REC)  # changes Match-A's time, not root's
            self.assertEqual(root.stat().st_mtime, 1_000_000)
            self.assertNotEqual(replay_parser.replay_source_version(root), before)
            self.assertEqual(replay_parser.replay_source_version(match / "Match-A-R01.rec")[1], 0.0)

    def test_a_round_found_twice_is_kept_once(self):
        # a copy of a match folder left inside another match's folder
        top = ["MatchReplay/Match-B/Match-B-R01.rec", "MatchReplay/Match-B/Match-B-R02.rec"]
        nested = ["MatchReplay/Match-A/Match-B/Match-B-R01.rec", "MatchReplay/Match-A/Match-B/Match-B-R02.rec"]
        self.assertEqual(group_by_match(nested + top + ["MatchReplay/Match-A/Match-A-R01.rec"]),
                         {"Match-A": ["MatchReplay/Match-A/Match-A-R01.rec"], "Match-B": top})

    def test_staging_rounds_never_writes_to_a_replay(self):
        with tempfile.TemporaryDirectory() as td:
            a, b, stage = Path(td, "a"), Path(td, "b"), Path(td, "stage")
            for folder, data in ((a, REC), (b, OLD_REC)):
                folder.mkdir()
                (folder / "M-R01.rec").write_bytes(data)
            stage.mkdir()
            self.assertEqual(_stage_match_folder([a / "M-R01.rec", b / "M-R01.rec"], stage), stage)
            # stage/M-R01.rec is a hard link to a's file: copying b's over it would overwrite a's
            self.assertEqual((a / "M-R01.rec").read_bytes(), REC)
            self.assertEqual((b / "M-R01.rec").read_bytes(), OLD_REC)

    @staticmethod
    def upload(name: str, data: bytes) -> io.BytesIO:
        f = io.BytesIO(data)  # what Streamlit's UploadedFile is
        f.name = name
        return f

    @staticmethod
    def zip_bytes(files: dict[str, bytes]) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for name, data in files.items():
                zf.writestr(name, data)
        return buf.getvalue()

    def test_uploads(self):
        zipped = self.zip_bytes({"Match-A/Match-A-R01.rec": REC, "Match-B/Match-B-R01.rec": OLD_REC})
        uploads = [self.upload("matches.zip", zipped), self.upload("Match-C-R01.rec", REC),
                   self.upload("notes.txt", b"ignored")]
        with tempfile.TemporaryDirectory() as td:
            groups = group_by_match(save_uploads(uploads, Path(td)))
            self.assertEqual(list(groups), ["Match-A", "Match-B", "Match-C"])
            self.assertEqual(Path(groups["Match-C"][0]).read_bytes(), REC)

    def test_unwanted_files_are_never_extracted(self):
        zipped = self.zip_bytes({
            "Match-A/Match-A-R01.rec": REC,
            "Match-A/Match-A-R02.rec": b"MZ\x90\x00" + bytes(4000),  # a Windows program renamed to .rec
            "Match-A/run.exe": b"MZ\x90\x00" + bytes(4000),
            "../../evil/Match-A-R03.rec": REC,  # path traversal: lands safely inside the workdir
        })
        with tempfile.TemporaryDirectory() as td:
            scanner = ReplayScanner()
            paths = save_uploads([self.upload("m.zip", zipped)], Path(td), scanner)
            names = sorted(Path(p).name for p in paths)
            self.assertEqual(names, ["Match-A-R01.rec", "Match-A-R03.rec"])
            self.assertTrue(all(Path(p).resolve().is_relative_to(Path(td).resolve()) for p in paths))
            written = sorted(f.name for f in Path(td).rglob("*") if f.is_file())
            self.assertEqual(written, names)  # the program was never written to disk
            self.assertEqual({reason for _, reason in scanner.skipped},
                             {"not a Siege replay (unrecognized contents)", "not a .rec replay file"})

    def test_bad_and_oversized_zip_uploads(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ReplayParseError):
                save_uploads([self.upload("broken.zip", b"not a zip")], Path(td))
            big = self.zip_bytes({"Match-A/Match-A-R01.rec": REC})
            with mock.patch.object(file_guard, "MAX_BATCH_BYTES", 50):
                with self.assertRaisesRegex(ReplayParseError, "too much data"):
                    save_uploads([self.upload("big.zip", big)], Path(td))

    def test_a_zips_names_cant_put_a_replay_anywhere_else(self):
        """Only the folder and file names are used, made plain: no "..", and no drive, which on Windows puts "C:x.rec"
        in drive C's current folder."""
        names = ("../x.rec", "C:/y.rec", "C:z.rec", "a/../../w.rec", "con/aux.rec", "x.rec:stream.rec",
                 "Match-A/Match-A-R01.rec")
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "out"
            zp = Path(td) / "m.zip"
            zp.write_bytes(self.zip_bytes({name: REC for name in names}))
            recs = collect_rec_files(zp, out, ReplayScanner())
            self.assertEqual(sorted(str(Path(p).relative_to(out).as_posix()) for p in recs),
                             ["C_/y.rec", "Match-A/Match-A-R01.rec", "_con/_aux.rec", "match/C_z.rec", "match/w.rec",
                              "match/x.rec", "match/x.rec_stream.rec"])
            self.assertEqual({p for p in Path(td).rglob("*") if p.is_file()}, {zp, *map(Path, recs)})

    def test_a_replay_that_cant_be_unpacked_is_skipped_and_said(self):
        """Damaged, or packed with a password or a method Python lacks: the rest of the zip is still read."""
        good = self.zip_bytes({"Match-A/Match-A-R01.rec": REC, "Match-A/Match-A-R02.rec": REC})
        second = good.index(b"PK\x03\x04", 1)  # the second replay's header, then its central directory entry
        central = good.index(b"PK\x01\x02", good.index(b"PK\x01\x02") + 1)
        flagged = bytearray(good)
        flagged[second + 6] |= 1  # "encrypted"
        flagged[central + 8] |= 1
        unpackable = bytearray(good)
        unpackable[second + 8] = unpackable[central + 10] = 9  # Deflate64, which Python can't unpack
        damaged = bytearray(good)
        damaged[second + 30 + len("Match-A/Match-A-R02.rec") + 100] ^= 0xFF  # its data, after the replay signature
        for why, data in (("password", flagged), ("method", unpackable), ("damaged", damaged)):
            with self.subTest(why=why), tempfile.TemporaryDirectory() as td:
                scanner = ReplayScanner()
                recs = save_uploads([self.upload("m.zip", bytes(data))], Path(td), scanner)
                self.assertEqual([Path(p).name for p in recs], ["Match-A-R01.rec"])
                self.assertEqual(scanner.skipped, [("Match-A-R02.rec", "couldn't be unpacked: the zip is damaged or "
                                                                       "has a password")])
                self.assertFalse((Path(td) / "m" / "Match-A" / "Match-A-R02.rec").exists())
                self.assertEqual(scanner.summary(), "Skipped 1 file(s): Match-A-R02.rec (couldn't be unpacked: the zip "
                                                    "is damaged or has a password).")

    def test_a_damaged_copy_of_a_round_already_unpacked_leaves_that_round_be(self):
        """A copy of the match folder inside another one gives the round's name twice: the copy unpacked first is kept,
        so a damaged second copy can't overwrite or remove it."""
        good = self.zip_bytes({"Copy/Match-A/Match-A-R01.rec": REC, "Match-A/Match-A-R01.rec": REC})
        second = good.index(b"PK\x03\x04", 1)
        damaged = bytearray(good)
        damaged[second + 30 + len("Match-A/Match-A-R01.rec") + 100] ^= 0xFF  # its data, after the replay signature
        with tempfile.TemporaryDirectory() as td:
            scanner = ReplayScanner()
            recs = save_uploads([self.upload("m.zip", bytes(damaged))], Path(td), scanner)
            self.assertEqual(recs, [str(Path(td) / "m" / "Match-A" / "Match-A-R01.rec")])
            self.assertEqual(Path(recs[0]).read_bytes(), REC)
            self.assertEqual(scanner.skipped, [])

    def test_a_zip_of_a_version_python_cant_read_is_said_to_be_invalid(self):
        data = bytearray(self.zip_bytes({"Match-A/Match-A-R01.rec": REC}))
        data[data.index(b"PK\x01\x02") + 6] = 99  # "needs zip 9.9 to unpack"
        with tempfile.TemporaryDirectory() as td, self.assertRaisesRegex(ReplayParseError, "not a valid zip"):
            save_uploads([self.upload("m.zip", bytes(data))], Path(td))

    def test_a_single_file_that_is_not_a_replay(self):
        with tempfile.TemporaryDirectory() as td:
            fake = Path(td) / "Match-A-R01.rec"
            fake.write_bytes(b"#!/bin/sh" + bytes(2000))  # a script renamed to .rec
            with self.assertRaisesRegex(ReplayParseError, "isn't a Siege replay"):
                collect_rec_files(fake, Path(td) / "out")


class TestEPSRounding(unittest.TestCase):
    def test_every_page_rounds_eps_the_same_way(self):
        # a 1.035 rating is an EPS of 103.5: the scoreboard's 100 × 1.035 (103.49999999999999) and the
        # stats database's average of it over 9 rounds (103.5) both show 104
        self.assertEqual(100 * 1.035, 103.49999999999999)
        self.assertEqual(eps_from_rating(1.035), 104)
        self.assertEqual(round_eps(100.0 * (1.035 * 9) / 9), 104)
        self.assertEqual(round_eps(112.5), 112)  # halves to even, as it always was
        self.assertEqual(round_eps(103.4999), 103)
        self.assertEqual(eps_from_rating(1.0), 100)


class TestOperatorNames(unittest.TestCase):
    def test_display_names(self):
        self.assertEqual(replay_parser._operator_name({"operator": {"name": "SolidSnake"}}), "Solid Snake")
        self.assertEqual(replay_parser._operator_name({"operator": {"name": "Jager"}}), "Jäger")
        self.assertEqual(replay_parser._operator_name({"operator": {"name": "Ash"}}), "Ash")

    def test_unknown_operator_uses_the_replays_role_name(self):
        name = replay_parser._operator_name({"operator": {"name": "Operator(456757346397)"}, "roleName": "NOOR"})
        self.assertEqual(name, "Noor")
        self.assertEqual(replay_parser._operator_name({"operator": {"name": "Operator(1)"}}), "Operator(1)")


# stands in for r6-dissect: Python runs this ".rec" file as a script, with r6-dissect's arguments
PROBE = """import ctypes, json, sys
out = sys.argv[sys.argv.index("-o") + 1]
BODY
"""


class TestRunningR6Dissect(unittest.TestCase):
    def run_probe(self, body: str):
        with tempfile.TemporaryDirectory() as td:
            probe = Path(td, "probe.rec")
            probe.write_text(PROBE.replace("BODY", body), encoding="utf-8")
            with mock.patch.object(replay_parser, "R6_DISSECT_BIN", sys.executable):
                return replay_parser._run_r6_dissect(probe)

    @unittest.skipUnless(sys.platform == "win32", "console windows are a Windows thing")
    def test_runs_without_a_console_window(self):
        # The Windows app has no console, and a console program started from it gets a console
        # window of its own unless told not to: one flashed up for every parse. pythonw.exe has
        # no console either, so it runs the parser here, the way the app does.
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        if not pythonw.is_file():
            self.skipTest("no pythonw.exe next to this Python")
        with tempfile.TemporaryDirectory() as td:
            probe = Path(td, "probe.rec")
            probe.write_text(PROBE.replace("BODY", "json.dump({'window': bool(ctypes.windll.kernel32.GetConsoleWindow())}, open(out, 'w'))"), encoding="utf-8")
            result, runner = Path(td, "result.json"), Path(td, "runner.py")
            runner.write_text("\n".join([
                "import json, pathlib, sys",
                f"sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})",
                "import parser",
                f"parser.R6_DISSECT_BIN = {sys.executable!r}",
                f"json.dump(parser._run_r6_dissect(pathlib.Path({str(probe)!r})), open({str(result)!r}, 'w'))",
            ]), encoding="utf-8")
            subprocess.run([str(pythonw), str(runner)], timeout=60, check=True)
            self.assertEqual(json.loads(result.read_text(encoding="utf-8")), {"window": False})

    def test_unreadable_output_is_a_parse_error(self):
        with self.assertRaises(ReplayParseError):
            self.run_probe("open(out, 'w').write('not json')")

    def test_a_missing_or_blocked_exe_is_a_parse_error(self):
        with mock.patch.object(replay_parser, "R6_DISSECT_BIN", str(Path(tempfile.gettempdir(), "no-such-r6-dissect.exe"))):
            with self.assertRaises(ReplayParseError):
                replay_parser._run_r6_dissect(Path("x.rec"))


class TestReplayScanner(unittest.TestCase):
    def check(self, name, data):
        return ReplayScanner().check(name, len(data), lambda: io.BytesIO(data))

    def test_accepts_both_replay_formats(self):
        self.assertTrue(self.check("Match-R01.rec", REC))
        self.assertTrue(self.check("MATCH-R01.REC", OLD_REC))

    def test_rejects(self):
        for name, data in [("Match-R01.rec", b"MZ" + bytes(4000)),  # renamed program
                           ("Match-R01.exe", REC),  # wrong extension
                           ("._Match-R01.rec", REC),  # macOS metadata
                           ("Match-R01.rec", b"dissect\x00"),  # too small
                           ]:
            self.assertFalse(self.check(name, data), name)

    def test_too_large_is_rejected_without_reading_it(self):
        opened = mock.MagicMock()
        self.assertFalse(ReplayScanner().check("Match-R01.rec", file_guard.MAX_REPLAY_BYTES + 1, opened))
        opened.assert_not_called()

    def test_batch_limits(self):
        with self.assertRaises(file_guard.ReplayRejected):
            ReplayScanner.check_batch(file_guard.MAX_BATCH_FILES + 1, 0)
        ReplayScanner.check_batch(10, 10 * 1024**2)


class TestJsonValue(unittest.TestCase):
    """JSON from outside the app (an upload, a download, another PC's file): anything that isn't is a ValueError."""

    def test_json_is_read(self):
        self.assertEqual(file_guard.json_value(b'{"a": [1, "\xc3\xa9"]}'), {"a": [1, "\u00e9"]})

    def test_anything_else_is_a_value_error(self):
        for data in (b"", b"{", b"\xff\xfe", "[" * 100_000, b"[" * 100_000 + b"]" * 100_000):
            with self.subTest(data=data[:8]), self.assertRaises(ValueError):
                file_guard.json_value(data)


if __name__ == "__main__":
    unittest.main()
