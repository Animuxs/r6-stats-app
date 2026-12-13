"""One library of matches on every PC (library_sync.py, StatsDB.library and merge_library): merging keeps the newest
of everything, counts nothing twice, never brings back what was removed, and ends the same on every PC in any order;
a library file that's damaged or made up is turned down whole; a sync folder merges only what changed."""

from __future__ import annotations

import copy
import gzip
import json
import os
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from library_sync import (FOLDER_NAME, SUFFIX, BadLibrary, LibrarySync, Synced, read, suggested_folders,
                          sync_on_open, write)
from sample_data import SAMPLE_MATCH
from stats_db import StatsDB
from test_stats_db import small_match


def mine(db: StatsDB) -> dict:
    """What a library holds, without the stamps (which differ by when each PC made them)."""
    return {kind: {key: {k: v for k, v in value.items() if k != "stamp"} for key, value in records.items()}
            for kind, records in db.library().items() if kind != "columns"}


class PCs(unittest.TestCase):
    """Two PCs' stats, empty to start with."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.desk, self.laptop = (StatsDB(Path(self.temp.name) / f"{n}.db") for n in ("desk", "laptop"))
        self.addCleanup(self.desk.close)
        self.addCleanup(self.laptop.close)

    def both_ways(self) -> None:
        """Each PC merges the other's library, as a sync folder has them do."""
        desk = read(write(self.desk.library()))  # through a file, as it goes between PCs
        laptop = read(write(self.laptop.library()))
        self.desk.merge_library(laptop)
        self.laptop.merge_library(desk)

    def ids(self, db: StatsDB) -> set[str]:
        return {r["match_id"] for r in db.query("SELECT match_id FROM matches")}


class TestMerging(PCs):
    def test_matches_from_either_pc_end_up_on_both_once(self):
        self.desk.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH, players=["Kanto", "Sens"])
        self.laptop.import_match("Match-2026-09-21_19-00-00-1", small_match(), players=["a1"])
        self.both_ways()
        self.assertEqual(self.ids(self.desk), {"demo-match-0001", "match-1"})
        self.assertEqual(mine(self.desk), mine(self.laptop))
        # the numbers are the same as where the match was added: every row came across
        for table in ("match_players", "round_players", "team_rounds"):
            self.assertEqual(self.desk.query(f"SELECT * FROM {table} ORDER BY 1, 2, 3"),
                             self.laptop.query(f"SELECT * FROM {table} ORDER BY 1, 2, 3"))
        self.assertEqual(self.desk.merge_library(self.laptop.library()),  # again: nothing to do
                         {"match": 0, "note": 0, "type": 0, "team": 0, "goals": 0, "removed": 0})

    def test_the_copy_with_more_rounds_wins_in_either_order(self):
        shorter = copy.deepcopy(SAMPLE_MATCH)
        shorter["rounds"] = shorter["rounds"][:3]
        self.laptop.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH)  # the whole match, added first
        self.desk.import_match("Match-2026-09-20_19-00-00-1", shorter)        # part of it, added later
        self.both_ways()
        full = len(SAMPLE_MATCH["rounds"])
        for db in (self.desk, self.laptop):
            self.assertEqual(db.query("SELECT rounds FROM matches")[0]["rounds"], full)

    def test_a_match_added_again_with_other_players_follows_the_later_one(self):
        self.desk.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH, players=["Kanto"])
        self.both_ways()
        self.laptop.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH, players=["Kanto", "Sens"])
        self.both_ways()
        for db in (self.desk, self.laptop):
            self.assertEqual(db.players_by_match()["demo-match-0001"], ["Kanto", "Sens"])

    def test_a_removed_match_stays_removed_until_added_again_after(self):
        self.desk.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH)
        self.desk.save_note("demo-match-0001", "Too passive on B")
        self.both_ways()
        self.laptop.remove_match("demo-match-0001")
        self.both_ways()
        self.assertEqual(self.ids(self.desk), set())
        self.assertEqual(self.desk.notes(), {})
        self.both_ways()  # the desk's old copy never comes back from anywhere
        self.assertEqual(self.ids(self.laptop), set())
        self.desk.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH)  # added again, after
        self.both_ways()
        self.assertEqual(self.ids(self.laptop), {"demo-match-0001"})

    def test_notes_types_teams_and_goals_keep_the_latest(self):
        for db in (self.desk, self.laptop):
            db.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH)
        self.desk.save_note("demo-match-0001", "first thought", "youtu.be/abc")
        self.desk.set_type(["demo-match-0001"], kind="Scrim")
        self.desk.save_roster("Varsity", ["Kanto", "Sens"])
        self.desk.save_goal("Kanto", "kd", 1.2)
        self.laptop.save_note("demo-match-0001", "second thought")  # later than the desk's: it wins
        self.laptop.save_roster("JV", ["Rook"])
        self.both_ways()
        for db in (self.desk, self.laptop):
            self.assertEqual(db.notes(), {"demo-match-0001": {"note": "second thought", "vod": ""}})
            self.assertEqual(db.kind("demo-match-0001"), ["Scrim"])
            self.assertEqual(db.rosters(), {"JV": ["Rook"], "Varsity": ["Kanto", "Sens"]})
            self.assertEqual(db.goals("kanto"), {"kd": 1.2})
        self.laptop.delete_roster("JV")
        self.laptop.save_goal("Kanto", "kd", None)
        self.desk.save_note("demo-match-0001")  # cleared: stays cleared
        self.both_ways()
        for db in (self.desk, self.laptop):
            self.assertEqual(db.rosters(), {"Varsity": ["Kanto", "Sens"]})
            self.assertEqual(db.goals("kanto"), {})
            self.assertEqual(db.notes(), {})

    def test_what_was_there_before_syncing_merges_the_same_on_both(self):
        # neither has stamps (added by a version before syncing): both still end with the same library
        for db, players in ((self.desk, ["Kanto"]), (self.laptop, ["Kanto", "Sens"])):
            db.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH, players=players)
            db.save_roster("Varsity", players)
            db._conn.execute("DELETE FROM sync_stamps")
            db._conn.commit()
        self.both_ways()
        self.assertEqual(mine(self.desk), mine(self.laptop))
        self.assertEqual(self.desk.players_by_match()["demo-match-0001"], ["Kanto", "Sens"])  # the fuller pick

    def test_a_match_waiting_to_be_checked_here_is_taken_by_the_one_confirmed_elsewhere(self):
        self.desk.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH)
        self.laptop.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH)
        self.laptop._move("demo-match-0001", to_review=True)
        self.laptop._conn.commit()
        self.both_ways()
        self.assertEqual(self.laptop.to_check(), [])
        self.assertEqual(self.ids(self.laptop), {"demo-match-0001"})


class TestLibraryFiles(PCs):
    def file(self, body: dict) -> bytes:
        return gzip.compress(json.dumps(body).encode())

    def test_a_file_that_is_not_a_library_is_turned_down(self):
        for data in (b"", b"not gzip", gzip.compress(b"not json"), self.file([1]), self.file({"format": "other"}),
                     self.file({"format": "r6-match-library", "version": "1"})):
            with self.subTest(data=data[:20]), self.assertRaises(BadLibrary):
                read(data)

    def test_a_newer_version_asks_for_an_update(self):
        with self.assertRaisesRegex(BadLibrary, "newer version"):
            read(self.file({"format": "r6-match-library", "version": 99}))

    def test_a_damaged_or_made_up_library_merges_nothing(self):
        self.desk.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH)
        self.desk.save_note("demo-match-0001", "a note")
        good = json.loads(gzip.decompress(write(self.desk.library())))
        breakages = {
            "a row the wrong length": lambda b: b["match"]["demo-match-0001"]["match_players"][0].pop(),
            "a value that's a list": lambda b: b["match"]["demo-match-0001"]["matches"][0].__setitem__(1, [1]),
            "no rows of the match": lambda b: b["match"]["demo-match-0001"].__setitem__("matches", []),
            "no stamp": lambda b: b["note"]["demo-match-0001"].pop("stamp"),
            "a javascript link": lambda b: b["note"]["demo-match-0001"].__setitem__("vod", "javascript:alert(1)"),
            "no columns": lambda b: b.pop("columns"),
            "a goal that isn't a number": lambda b: b.__setitem__(
                "goals", {"kanto": {"stamp": "x", "removed": False, "goals": {"kd": "1"}}}),
        }
        for what, breakage in breakages.items():
            body = copy.deepcopy(good)
            breakage(body)
            with self.subTest(what), self.assertRaises(BadLibrary):
                read(self.file(body))

    def test_only_this_versions_own_columns_reach_the_database(self):
        self.desk.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH)
        body = json.loads(gzip.decompress(write(self.desk.library())))
        # a column this version doesn't have (from a newer one, or made up to reach the SQL) is left out
        evil = "rating) VALUES (1); DROP TABLE matches; --"
        body["columns"]["match_players"].append(evil)
        for row in body["match"]["demo-match-0001"]["match_players"]:
            row.append(1)
        # and the rows' own match id never decides where they go
        at = body["columns"]["round_players"].index("match_id")
        body["match"]["demo-match-0001"]["round_players"][0][at] = "someone-else"
        self.laptop.merge_library(read(self.file(body)))
        self.assertEqual(self.ids(self.laptop), {"demo-match-0001"})
        self.assertEqual({r["match_id"] for r in self.laptop.query("SELECT match_id FROM round_players")},
                         {"demo-match-0001"})

    def test_an_older_library_without_a_column_still_merges(self):
        self.desk.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH)
        body = json.loads(gzip.decompress(write(self.desk.library())))
        at = body["columns"]["round_players"].index("clutch_attempt")
        body["columns"]["round_players"].pop(at)
        for row in body["match"]["demo-match-0001"]["round_players"]:
            row.pop(at)
        self.laptop.merge_library(read(self.file(body)))
        self.assertEqual(self.laptop.query("SELECT COUNT(*) AS n FROM round_players WHERE clutch_attempt IS NULL")[0]["n"],
                         self.desk.query("SELECT COUNT(*) AS n FROM round_players")[0]["n"])

    def test_a_huge_unpacked_file_is_turned_down_without_unpacking_it_all(self):
        import library_sync
        with unittest.mock.patch.object(library_sync, "MAX_BYTES", 1000):
            with self.assertRaisesRegex(BadLibrary, "too big"):
                read(gzip.compress(b" " * 5000))


class TestSyncFolder(PCs):
    def setUp(self):
        super().setUp()
        self.cloud = Path(self.temp.name) / "OneDrive"
        self.cloud.mkdir()
        self.desk_sync = LibrarySync(Path(self.temp.name) / "desk.json")
        self.laptop_sync = LibrarySync(Path(self.temp.name) / "laptop.json")
        for sync in (self.desk_sync, self.laptop_sync):
            sync.use(self.cloud)

    def test_two_pcs_end_up_with_one_library(self):
        self.desk.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH)
        first = self.desk_sync.sync(self.desk)
        self.assertEqual(first.summary(), "Up to date, and this PC's library is in the folder for the others.")
        self.laptop.import_match("Match-2026-09-21_19-00-00-1", small_match())
        result = self.laptop_sync.sync(self.laptop)
        self.assertEqual(result.changed["match"], 1)
        self.assertTrue(result.wrote)  # with the desk's match in it now too
        self.assertIn("added or updated", result.summary())
        self.desk_sync.sync(self.desk)
        self.assertEqual(self.ids(self.desk), self.ids(self.laptop))
        self.assertEqual(len(list((self.cloud / FOLDER_NAME).glob(f"*{SUFFIX}"))), 2)
        self.assertEqual([d["this"] for d in self.desk_sync.devices()].count(True), 1)

    def test_each_pcs_file_holds_everything_it_has(self):
        self.laptop.import_match("Match-2026-09-21_19-00-00-1", small_match())  # added before the desk's match...
        self.desk.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH)
        self.desk_sync.sync(self.desk)
        self.laptop_sync.sync(self.laptop)  # ...but synced after it
        self.desk_sync.sync(self.desk)  # the laptop's match is in the desk's file now too
        self.laptop_sync.own_file().unlink()  # the laptop stops syncing, and takes its file
        third = StatsDB(Path(self.temp.name) / "third.db")
        self.addCleanup(third.close)
        LibrarySync(Path(self.temp.name) / "third.json").sync(third)  # not set up: nothing
        sync = LibrarySync(Path(self.temp.name) / "third.json")
        sync.use(self.cloud)
        sync.sync(third)
        self.assertEqual(self.ids(third), {"demo-match-0001", "match-1"})

    def test_nothing_is_read_or_written_twice(self):
        self.desk.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH)
        self.desk_sync.sync(self.desk)
        self.laptop_sync.sync(self.laptop)
        self.desk_sync.sync(self.desk)  # takes in the laptop's file (it holds the same, so nothing changes)
        again = self.desk_sync.sync(self.desk)
        self.assertEqual((again.merged, again.wrote, again.summary()), ([], False, "Already up to date."))

    def test_a_copy_a_cloud_drive_made_in_a_conflict_is_merged_too(self):
        self.desk.import_match("Match-2026-09-20_19-00-00-1", SAMPLE_MATCH)
        self.desk_sync.sync(self.desk)
        own = self.desk_sync.own_file()
        os.replace(own, own.with_name(own.stem + " (1)" + SUFFIX))
        self.laptop_sync.sync(self.laptop)
        self.assertEqual(self.ids(self.laptop), {"demo-match-0001"})

    def test_a_damaged_file_is_named_and_tried_again_next_time(self):
        broken = self.cloud / FOLDER_NAME / f"half-copied{SUFFIX}"
        broken.write_bytes(b"\x1f\x8b partly")
        result = self.desk_sync.sync(self.desk)
        self.assertEqual(len(result.problems), 1)
        self.assertIn("half-copied", result.problems[0])
        self.assertEqual(len(self.desk_sync.sync(self.desk).problems), 1)

    def test_a_missing_folder_or_none_does_no_harm(self):
        self.assertEqual(LibrarySync(Path(self.temp.name) / "none.json").sync(self.desk).summary(),
                         "Already up to date.")
        with self.assertRaisesRegex(BadLibrary, "no folder"):
            self.desk_sync.use(Path(self.temp.name) / "missing")
        self.desk_sync.use(self.cloud / FOLDER_NAME)  # the library's own folder picked: the one it's in
        self.assertEqual(self.desk_sync.folder, self.cloud.resolve())
        (self.cloud / FOLDER_NAME).rename(self.cloud / "moved")
        self.assertIn("isn't there", self.desk_sync.sync(self.desk).problems[0])
        self.desk_sync.use(None)
        self.assertIsNone(LibrarySync(Path(self.temp.name) / "desk.json").folder)

    def test_suggested_folders_are_only_ones_that_are_there(self):
        home = Path(self.temp.name) / "home"
        (home / "Dropbox").mkdir(parents=True)
        with unittest.mock.patch.object(Path, "home", return_value=home), \
                unittest.mock.patch.dict(os.environ, {"OneDrive": str(home / "missing")}):
            self.assertEqual(suggested_folders(), [home / "Dropbox"])

    def test_the_app_syncs_once_a_session_and_never_breaks_a_page(self):
        class Session(dict):
            set = dict.__setitem__

            def stats(self):
                raise OSError("disk gone")

        session = Session()
        with unittest.mock.patch("library_sync.LibrarySync", return_value=self.desk_sync):
            sync_on_open(session)
            self.assertEqual(session["library_sync_result"].problems, ["disk gone"])
            session.pop("library_sync_result")
            sync_on_open(session)  # once a session
        self.assertNotIn("library_sync_result", session)


class TestSummary(unittest.TestCase):
    def test_counts_read_as_words(self):
        done = Synced()
        done.changed.update({"match": 2, "note": 1, "removed": 1, "goals": 0})
        self.assertEqual(done.summary(), "2 matches added or updated, 1 note, 1 match removed.")


if __name__ == "__main__":
    unittest.main()
