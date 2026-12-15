"""The Replays pages (Round replay, Heat maps): reading where every player was from a match's
replays (parser.parse_positions), keeping it (parse_cache, sources), and putting it in the replay
viewer's page (replay_view) so that nothing in a replay can break out of it. And the browser
edition's Replays section (browser/build.py bundling the same viewer and maps)."""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from streamlit.testing.v1 import AppTest

import app_info
import parse_cache
import parser as replay_parser
import replay_header
import replay_view
import season_stats
import sources
from parser import ReplayParseError
from sample_data import SAMPLE_MATCH
from stats_db import StatsDB
from test_replay_header import round_file

SCRIPTS = Path(__file__).parent
SNEAKY = "</script><img src=x onerror=alert(1)> &amp;"


def positions_round(n: int = 0, map_name: str = "BankY10", names=("Ace", "Bolt", SNEAKY, "Dash")) -> dict:
    """One round as r6-dissect --positions writes it, cut down: four players, a kill and a plant."""
    players = [{"username": u, "teamIndex": i // 2, "samples": [[t / 5, i + t / 10, -i, 0.5, 90.0 + t] for t in range(60)]}
               for i, u in enumerate(names)]
    return {"roundNumber": n, "map": {"name": map_name, "id": 18446744073709551615}, "site": "2F Executive",
            "teams": [{"name": "FBRD", "role": "Defense", "won": True}, {"name": "Them", "role": "Attack", "won": False}],
            "recordingPlayerID": 7, "players": [{"username": u, "teamIndex": i // 2, "id": 7 if u == "Bolt" else i,
                                                 "operator": {"name": "Mira"}} for i, u in enumerate(names)],
            "positions": {"hz": 5, "clock": [[0, 45], [45, 180], [50, 175]], "players": players,
                          "events": [{"t": 6, "type": "Kill", "username": "Ace", "target": "Dash"},
                                     {"t": 9, "type": "DefuserPlantComplete", "username": "Dash"}]}}


def viewer_data(rounds: int = 2, map_name: str = "BankY10") -> dict:
    return replay_parser.viewer_rounds({"rounds": [positions_round(n, map_name) for n in range(rounds)]})


class TestViewerData(unittest.TestCase):
    """What the parser hands the viewer: only what it draws, and which team is yours."""

    def test_only_what_the_viewer_draws_and_the_recorders_team(self):
        data = viewer_data()
        self.assertEqual(data["ours"], 0, "Bolt recorded it, on team 0")
        r = data["rounds"][0]
        self.assertEqual(set(r), {"map", "site", "roundNumber", "place", "teams", "positions", "players"})
        self.assertEqual(r["map"], {"name": "BankY10"}, "the map's 64-bit id is left out: JavaScript can't hold it")
        self.assertEqual(r["players"][0], {"username": "Ace", "teamIndex": 0, "operator": {"name": "Mira"}})

    def test_rounds_without_positions_are_left_out_and_a_single_round_is_read(self):
        old = positions_round()
        del old["positions"]
        self.assertEqual(replay_parser.viewer_rounds({"rounds": [old]})["rounds"], [])
        one = replay_parser.viewer_rounds(positions_round())
        self.assertEqual(len(one["rounds"]), 1)
        nobody = positions_round()
        nobody["recordingPlayerID"] = 99
        self.assertIsNone(replay_parser.viewer_rounds(nobody)["ours"])

    def test_each_round_has_its_place_in_the_match_as_the_stats_count_them(self):  # was: only the game's number
        late = [positions_round(n) for n in (2, 3, 4)]  # recording began in round 3
        del late[1]["positions"]  # one the viewer can't draw: still a round of the match
        data = replay_parser.viewer_rounds({"rounds": late})
        self.assertEqual([(r["roundNumber"], r["place"]) for r in data["rounds"]], [(2, 1), (4, 3)])
        self.assertEqual(replay_parser.viewer_rounds(positions_round(5))["rounds"][0]["place"], 1)


class TestParsePositions(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)
        match = self.folder / "Match-2026-10-01_20-00-00-1"
        match.mkdir()
        self.paths = []
        for i in (1, 2, 3):
            (match / f"Match-2026-10-01_20-00-00-1-R{i:02d}.rec").write_bytes(b"round")
            self.paths.append(str(match / f"Match-2026-10-01_20-00-00-1-R{i:02d}.rec"))

    def test_the_whole_match_at_once_with_positions(self):
        calls = []

        def dissect(path, num_rounds=1, positions=False):
            calls.append((num_rounds, positions))
            return {"rounds": [positions_round(n) for n in range(num_rounds)]}
        with mock.patch.object(replay_parser, "_run_r6_dissect", side_effect=dissect):
            data, warnings = replay_parser.parse_positions(self.paths)
        self.assertEqual((calls, len(data["rounds"]), warnings), ([(3, True)], 3, []))

    def test_round_by_round_when_the_match_wont_read_skipping_bad_rounds(self):
        def dissect(path, num_rounds=1, positions=False):
            self.assertTrue(positions)
            if num_rounds > 1 or path.name.endswith("R02.rec"):
                raise ReplayParseError("corrupt")
            return positions_round(int(path.stem[-2:]))
        with mock.patch.object(replay_parser, "_run_r6_dissect", side_effect=dissect):
            data, warnings = replay_parser.parse_positions(self.paths)
        self.assertEqual([r["roundNumber"] for r in data["rounds"]], [1, 3])
        self.assertIn("Whole-match parse failed", warnings[0])
        self.assertTrue(any("R02" in w for w in warnings))

    def test_nothing_to_read(self):
        with mock.patch.object(replay_parser, "_run_r6_dissect", side_effect=ReplayParseError("corrupt")):
            with self.assertRaisesRegex(ReplayParseError, "Every round failed"):
                replay_parser.parse_positions(self.paths)
        for paths in ([], [str(self.folder / "gone-R01.rec")]):
            with self.assertRaises(ReplayParseError):
                replay_parser.parse_positions(paths)

    def test_an_r6_dissect_too_old_for_positions_says_so_once(self):
        old = mock.Mock(returncode=2, stderr="unknown flag: --positions\nUsage of r6-dissect: ...")
        with mock.patch.object(replay_parser, "r6_dissect_available", return_value=True), \
                mock.patch.object(replay_parser.subprocess, "run", return_value=old) as run:
            with self.assertRaisesRegex(replay_parser.PositionsUnsupported, "older than the replay viewer"):
                replay_parser.parse_positions(self.paths)
        self.assertEqual(run.call_count, 1, "not tried again round by round")
        self.assertIn("--positions", run.call_args.args[0])

    def test_the_match_and_its_positions_from_one_run(self):
        calls = []

        def dissect(path, num_rounds=1, positions=False):
            calls.append((num_rounds, positions))
            return {"rounds": [positions_round(n) for n in range(num_rounds)], "stats": []}
        with mock.patch.object(replay_parser, "_run_r6_dissect", side_effect=dissect):
            (match, raw, warnings), (data, also) = replay_parser.parse_match_and_positions(self.paths)
            alone = replay_parser.parse_match(self.paths)
        self.assertEqual(calls, [(3, True), (3, False)])
        self.assertTrue(all("positions" not in r for r in raw["rounds"]), "the match keeps no positions")
        self.assertEqual(raw["stats"], [])
        self.assertEqual(len(data["rounds"]), 3)
        self.assertEqual((match, warnings, also), (alone[0], [], []), "the same match as read on its own")
        self.assertEqual(replay_parser.without_positions(positions_round()).keys() & {"positions"}, set())

    def test_an_r6_dissect_too_old_for_positions_still_reads_the_match(self):
        def dissect(path, num_rounds=1, positions=False):
            if positions:
                raise replay_parser.PositionsUnsupported("too old")
            return {"rounds": [positions_round(n) for n in range(num_rounds)]}
        with mock.patch.object(replay_parser, "_run_r6_dissect", side_effect=dissect):
            (match, _raw, _warnings), found = replay_parser.parse_match_and_positions(self.paths)
        self.assertEqual(len(match["rounds"]), 3)
        self.assertIsInstance(found, replay_parser.PositionsUnsupported)

    def test_both_kept_on_disk_from_one_run(self):
        stats, places = self.folder / "parsed", self.folder / "positions"
        matched = ({"rounds": []}, {"rounds": []}, ["w"])

        def read(paths):
            return matched, (viewer_data(), ["w"])
        self.assertFalse(parse_cache.kept(self.paths, stats))
        parse_cache.parse_and_positions(self.paths, read, where=stats, positions_where=places)
        self.assertTrue(parse_cache.kept(self.paths, stats) and parse_cache.kept(self.paths, places))
        self.assertEqual(parse_cache.load(self.paths, stats), matched)
        self.assertEqual(parse_cache.positions(self.paths, None, where=places), (viewer_data(), ["w"]))
        self.assertFalse(parse_cache.kept(["not-there.rec"], stats))

        def old(paths):
            return matched, replay_parser.PositionsUnsupported("too old")
        shutil.rmtree(places)
        parse_cache.parse_and_positions(self.paths, old, where=stats, positions_where=places)
        self.assertFalse(parse_cache.kept(self.paths, places), "an error isn't kept: it's tried again next time")

    def test_kept_on_disk_apart_from_the_parsed_matches(self):
        cache = self.folder / "positions"
        reads = []

        def parse(paths):
            reads.append(paths)
            return viewer_data(), ["a warning"]
        first = parse_cache.positions(self.paths, parse, where=cache)
        again = parse_cache.positions(list(reversed(self.paths)), parse, where=cache)
        self.assertEqual((len(reads), first, again), (1, (viewer_data(), ["a warning"]), first))
        self.assertEqual(parse_cache.positions_folder().name, parse_cache.POSITIONS_FOLDER)


class TestSources(unittest.TestCase):
    """A session keeps the positions it read, the last few matches' only; a folder on this PC
    keeps them on disk too; a replay that won't read is said, not raised; and a match is read from
    its replays once, whether the Dashboard or the Replays pages ask first."""

    def state(self, kind: str = "upload") -> dict:
        return {"sig": (kind, "x"), "groups": {f"m{i}": [f"m{i}-R01.rec"] for i in range(20)}, "parsed": {}}

    def reads(self):
        """r6-dissect runs, faked and counted: (what, match) for each."""
        runs = []
        match = ({"rounds": []}, {"rounds": []}, [])

        def both(paths):
            runs.append(("both", paths[0]))
            return match, (viewer_data(), [])

        def stats(paths):
            runs.append(("stats", paths[0]))
            return match

        def places(paths):
            runs.append(("positions", paths[0]))
            return viewer_data(), []
        patches = [mock.patch.object(sources.replay_parser, "parse_match_and_positions", side_effect=both),
                   mock.patch.object(sources, "parse_match", side_effect=stats),
                   mock.patch.object(sources.replay_parser, "parse_positions", side_effect=places)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        return runs

    def on_this_pc(self) -> dict:
        """A folder on this PC with one match, and parse_cache's folders in a temporary one."""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        rec = tmp / "m-R01.rec"
        rec.write_bytes(b"round")
        for patch in (mock.patch.object(parse_cache, "folder", return_value=tmp / "parsed"),
                      mock.patch.object(parse_cache, "positions_folder", return_value=tmp / "positions"),
                      mock.patch.object(sources.app_info, "is_public_host", return_value=False)):
            patch.start()
            self.addCleanup(patch.stop)
        return {"sig": ("path", str(tmp)), "groups": {"m": [str(rec)]}, "parsed": {}}

    def test_read_once_and_only_the_last_few_kept(self):
        state, runs = self.state(), self.reads()
        for i in range(sources.POSITIONS_KEPT + 2):
            sources.read_positions(state, f"m{i}")
        sources.read_positions(state, f"m{sources.POSITIONS_KEPT + 1}")
        self.assertEqual(len(runs), sources.POSITIONS_KEPT + 2)
        self.assertEqual(len(state["positions"]), sources.POSITIONS_KEPT)
        self.assertNotIn("m0", state["positions"])

    def test_the_matches_looked_at_lately_are_kept(self):
        state, runs = self.state(), self.reads()
        for i in range(sources.POSITIONS_KEPT):
            sources.read_positions(state, f"m{i}")
        sources.read_positions(state, "m0")  # still on the heat maps, say
        sources.read_positions(state, "m19")
        kept = list(state["positions"])
        self.assertIn("m0", kept)
        self.assertNotIn("m1", kept)
        self.assertEqual(len(runs), sources.POSITIONS_KEPT + 1)

    def test_the_heat_maps_read_a_few_matches_at_once_and_get_them_in_order(self):
        state, runs = self.state(), self.reads()
        sources.read_positions(state, "m3")  # looked at already: not read again
        both = sources.replay_parser.parse_match_and_positions.side_effect
        together = threading.Barrier(2, timeout=10)  # passed only by two reads at the same time

        def read(paths):
            if paths[0] in ("m1-R01.rec", "m2-R01.rec"):
                together.wait()
            if paths[0] == "m4-R01.rec":
                raise ReplayParseError("corrupt")
            return both(paths)
        names = ["m1", "m2", "m3", "m4", "m5"]
        with mock.patch.object(sources.replay_parser, "parse_match_and_positions", side_effect=read), \
                mock.patch.object(sources.os, "cpu_count", return_value=4):
            found = list(sources.LoadedSource(state).all_positions(names))
        self.assertEqual([type(f).__name__ for f in found], ["tuple", "tuple", "tuple", "ReplayParseError", "tuple"])
        self.assertEqual(sorted(match for _, match in runs), [f"m{i}-R01.rec" for i in (1, 2, 3, 5)])
        self.assertEqual(set(state["positions"]), set(names))

        with mock.patch.object(sources.os, "cpu_count", return_value=1):  # one processor: one at a time
            self.assertEqual(list(sources.LoadedSource(state).all_positions(["m1", "m2"])), found[:2])
        self.assertEqual(len(runs), 4, "all kept: none read again")
        self.assertEqual(list(sources.DemoSource.all_positions(object.__new__(sources.DemoSource), ["x"])), [None])

    def test_replays_first_the_dashboard_gets_the_match_from_the_same_read(self):
        state, runs = self.state(), self.reads()
        sources.read_positions(state, "m1")
        self.assertEqual(sources.LoadedSource.of(state).view("m1"), state["parsed"]["m1"])
        sources.read_positions(state, "m2")
        state["positions"].pop("m2")
        sources.read_positions(state, "m2")
        self.assertEqual([what for what, _ in runs], ["both", "both", "positions"],
                         "a match already read needs only its positions")

    def test_the_dashboard_on_this_pc_readies_the_replay_on_disk_not_in_the_session(self):
        state, runs = self.on_this_pc(), self.reads()
        source = sources.LoadedSource.of(state)
        source.view("m")
        self.assertNotIn("positions", state, "a few MB a match: only read back if it's played")
        found = source.positions("m")
        self.assertEqual(found, (viewer_data(), []))
        state["parsed"].clear()
        source.view("m")
        self.assertEqual([what for what, _ in runs], ["both"], "read once: everything after comes from disk")

    def test_on_this_pc_only_what_isnt_kept_is_read(self):
        state, runs = self.on_this_pc(), self.reads()
        source = sources.LoadedSource.of(state)
        source.open("m")  # Team Analytics and the like: the match only
        source.positions("m")
        self.assertEqual([what for what, _ in runs], ["stats", "positions"])
        state.pop("positions")
        source.positions("m")
        self.assertEqual(len(runs), 2, "loaded from disk")

        state, runs = self.on_this_pc(), self.reads()
        source = sources.LoadedSource.of(state)
        source.positions("m")
        state["parsed"].clear()
        source.view("m")
        self.assertEqual([what for what, _ in runs], ["both"])

    def test_errors_are_kept_as_errors(self):
        for error in (ReplayParseError("corrupt"), RuntimeError("boom")):
            with mock.patch.object(sources.replay_parser, "parse_match_and_positions", side_effect=error):
                found = sources.LoadedSource(self.state()).positions("m1")
            self.assertIsInstance(found, ReplayParseError)
        self.assertTrue(sources.LoadedSource(self.state()).has_positions)
        self.assertIsNone(sources.DemoSource.positions(object.__new__(sources.DemoSource), "x"))


class TestViewerPage(unittest.TestCase):
    """The viewer's page: everything it needs inside it, and nothing from a replay able to leave the
    data it's in."""

    def page(self, **kw) -> str:
        return replay_view.page([replay_view.viewer_match("Match-2026-10-01_20-00-00-1", viewer_data())], **kw)

    def test_names_from_a_replay_cant_end_the_script(self):
        html = self.page()
        self.assertEqual(len(re.findall(r"</script", html, re.IGNORECASE)), 2, "only the two script tags close")
        self.assertNotIn(" ", html)
        self.assertNotIn("&amp;", html.rsplit("R6Replay.mount(", 1)[1], "& is escaped too")
        self.assertEqual(json.loads(replay_view.script_json(SNEAKY)), SNEAKY, "escaped, not changed")

    def test_it_holds_the_viewer_and_the_images_of_its_maps_only(self):
        html = self.page(view="heat", accent="#52d5f2")
        self.assertIn("R6Replay.mount(", html)
        self.assertIn('"view":"heat"', html)
        self.assertIn("data:image/webp;base64,", html)
        self.assertIn("--accent:#52d5f2", html)
        self.assertIn('"round":null', html)
        self.assertIn('"round":3', self.page(round_number=3), "the round the Coach asked to watch")
        grid = replay_view.page([replay_view.viewer_match("m", viewer_data(map_name="ChaletY10"))], view="nonsense",
                                accent="red;}</style>")
        self.assertNotIn("data:image", grid, "a map that isn't lined up has no images to send")
        self.assertIn('"view":"replay"', grid)
        self.assertNotIn("red;}", grid)

    def test_your_team_comes_from_your_stats_first(self):
        data = viewer_data()
        self.assertEqual(replay_view.viewer_match("m", data)["ours"], 0)
        self.assertEqual(replay_view.viewer_match("m", data, {"team": 1, "played_at": "2026-10-01 20:00:00"})["ours"], 1)
        self.assertEqual(replay_view.viewer_match("m", {**data, "ours": None}, {"team": None})["ours"], None)

    def test_thinned_for_heat_maps(self):
        thin = replay_view.thin(viewer_data(), hz=2)
        track = thin["rounds"][0]["positions"]["players"][0]["samples"]
        full = viewer_data()["rounds"][0]["positions"]["players"][0]["samples"]
        self.assertEqual(thin["rounds"][0]["positions"]["hz"], 2)
        self.assertTrue(all(b[0] - a[0] >= 0.5 - 1e-6 for a, b in zip(track, track[1:-1])))
        self.assertEqual(track[-1][:4], full[-1][:4], "the track still ends where it ended")
        self.assertTrue(all(isinstance(s[4], int) for s in track))
        self.assertLess(len(json.dumps(thin)), len(json.dumps(viewer_data())) * 0.6)
        old = {"rounds": [{"roundNumber": 0}]}  # a replay from before Year 11: no positions to thin
        self.assertEqual(replay_view.thin(old), old)

    def test_notes_and_names(self):
        self.assertEqual(replay_view.map_key("BankY10"), replay_view.map_key("bank"))
        bank = replay_view.viewer_match("m", viewer_data())
        chalet = replay_view.viewer_match("m", viewer_data(map_name="ChaletY10"))
        self.assertIsNone(replay_view.map_note([bank]))
        self.assertEqual(replay_view.map_note([bank, chalet]), "Chalet has no floor plans here yet, so it is drawn on a 5 m grid.")
        lair = replay_view.viewer_match("m", viewer_data(map_name="EmeraldPlains"))
        self.assertEqual(replay_view.map_note([chalet, lair]), "Chalet and Emerald Plains have no floor plans here yet, so they are drawn on a 5 m grid.")
        self.assertIsNone(replay_view.warnings_note([]))
        self.assertTrue(replay_view.warnings_note(["x" * 400]).endswith("…"))
        names = ["Match-2026-10-02_20-00-00-1", "Match-2026-10-01_20-00-00-1"]
        self.assertEqual(replay_view.open_match_name(names, {"played_at": "2026-10-01 20:00:00"}), names[1])
        self.assertIsNone(replay_view.open_match_name(names, None))
        self.assertIsNone(replay_view.image_url("not-there.webp"))

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_the_viewers_own_checks(self):
        """viewer/test_replay_viewer.cjs: where players are, which team is yours, the round's timeline
        and what the heat maps count, run in Node without a page."""
        test = SCRIPTS.parent / "viewer" / "test_replay_viewer.cjs"
        done = subprocess.run([shutil.which("node"), str(test)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr or done.stdout)


class TestReplayPages(unittest.TestCase):
    """The two pages with a match's replays opened: the viewer is on them."""

    def start(self, page: str, parse=None, state: dict | None = None, run: bool = True) -> AppTest:
        """`page` with five matches' replays opened, or with `state` in the session instead; run, or not yet, for a
        test to write round files or add matches before the page first reads them."""
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        parse = parse or (lambda paths: (viewer_data(), ["odd"]))
        for patch in (mock.patch.object(season_stats, "DEFAULT_DB_PATH", folder / "stats.db"),
                      mock.patch("branding.DEFAULT_DB_PATH", folder / "stats.db"),
                      mock.patch.object(app_info, "is_loopback", return_value=True),
                      mock.patch.object(replay_parser, "find_replay_folders", return_value=[]),
                      mock.patch.object(replay_parser, "parse_positions", side_effect=parse),
                      mock.patch.object(replay_parser, "parse_match_and_positions",
                                        side_effect=lambda paths: (({"rounds": []}, {}, []), parse(paths))),
                      mock.patch.dict(os.environ, {"LOCALAPPDATA": str(folder)})):
            patch.start()
            self.addCleanup(patch.stop)
        at = AppTest.from_file(str(SCRIPTS / page), default_timeout=30)
        names = [f"Match-2026-10-0{i}_20-00-00-1" for i in range(1, 6)]
        source = {"sig": ("upload", "x"), "workdir": str(folder), "parsed": {}, "skipped": None,
                  "groups": {n: [str(folder / f"{n}-R01.rec")] for n in names}}
        for key, value in ({"source": source} if state is None else state).items():
            at.session_state[key] = value
        return at.run() if run else at

    def viewers(self, at: AppTest) -> list[str]:
        return [str(e.proto) for e in at.get("iframe")]

    def test_round_replay(self):
        at = self.start("replay.py")
        self.assertFalse(at.exception)
        self.assertEqual(len(self.viewers(at)), 1)
        self.assertIn('\\"view\\":\\"replay\\"', self.viewers(at)[0])
        self.assertIn("odd", " ".join(c.value for c in at.caption))

    def test_heat_maps_of_several_matches_leaving_out_those_that_wont_read(self):
        def parse(paths):
            if "10-04" in paths[0]:  # one of the newest three, picked to begin with
                raise ReplayParseError("corrupt")
            return viewer_data(), []
        at = self.start("heatmaps.py", parse)
        self.assertFalse(at.exception)
        self.assertEqual(len(self.viewers(at)), 1)
        self.assertIn("corrupt", at.warning[0].value)
        at.multiselect(key="heat_matches").set_value([]).run()
        self.assertEqual(self.viewers(at), [])

    def test_the_match_type_buttons_narrow_the_pickers(self):
        """A match in your stats is the type and tournament you said, and one not added yet the kind of match its
        replay says it is. On Heat maps each pick starts from its newest matches."""
        at = self.start("heatmaps.py")
        groups = at.session_state["source"]["groups"]
        names = sorted(groups, reverse=True)  # newest first, as the pickers list them
        self.assertEqual(at.multiselect(key="heat_matches").value, names[:3])
        self.assertEqual(len(at.get("button_group")), 0, "nothing to tell apart yet: no buttons")
        Path(groups[names[4]][0]).write_bytes(round_file(matchtype="2"))
        replay_header.read.cache_clear()  # read before there was a file
        with StatsDB() as db:
            for i, kind in ((0, "Scrim"), (2, "Game day"), (3, "Scrim")):
                db.import_match(names[i], {**copy.deepcopy(SAMPLE_MATCH), "match_id": f"m{i}"}, files=1)
                db.set_type([f"m{i}"], kind, event="Spring League" if i == 0 else None)
        at.run()
        self.assertEqual(at.pills(key="heat_types").options, ["Game day", "Scrim", "Ranked", "No type"])
        self.assertEqual(at.pills(key="heat_events").options, ["Spring League", "No league or tournament"])
        for kind, shown in (("Scrim", [names[0], names[3]]), ("Ranked", [names[4]]), (None, names[:3])):
            at.pills(key="heat_types").set_value(kind).run()
            self.assertFalse(at.exception)
            self.assertEqual(at.multiselect(key="heat_matches" + (f" · {kind}" if kind else "")).value, shown, kind)
            self.assertEqual(len(self.viewers(at)), 1)
        at.pills(key="heat_events").set_value("Spring League").run()
        self.assertEqual(at.multiselect(key="heat_matches · Spring League").value, [names[0]])

        at = self.start("replay.py")
        groups = at.session_state["source"]["groups"]
        names = sorted(groups, reverse=True)
        with StatsDB() as db:
            db.import_match(names[2], {**copy.deepcopy(SAMPLE_MATCH), "match_id": "game-day"}, files=1)
            db.set_type(["game-day"], "Game day")
        at.run()
        self.assertEqual(at.selectbox(key="replay_match").value, names[0])
        at.pills(key="replay_types").set_value("Game day").run()
        self.assertFalse(at.exception)
        self.assertEqual(at.selectbox(key="replay_match").value, names[2])
        self.assertEqual(len(self.viewers(at)), 1)

    def test_the_map_buttons(self):
        """A match in your stats is on the map it was played on, and one not added yet on the map its replay says."""
        bank, villa, chalet = "355496559878", "409325881472", "259816839773"
        for page, key in (("heatmaps.py", "heat"), ("replay.py", "replay")):
            with self.subTest(page=page):
                # all of it before the page first runs: a test can't pick a match whose name changed since
                at = self.start(page, run=False)
                groups = at.session_state["source"]["groups"]
                names = sorted(groups, reverse=True)
                for i, world in ((0, villa), (1, villa), (2, chalet), (3, bank)):
                    Path(groups[names[i]][0]).write_bytes(round_file(worldid=world))
                with StatsDB() as db:  # on Bank in your stats, whatever its replay's first round says
                    db.import_match(names[0], {**copy.deepcopy(SAMPLE_MATCH), "match_id": "m0"}, files=1)
                at.run()
                self.assertEqual(at.pills(key=f"{key}_maps").options, ["Bank", "Chalet", "Villa", "Map not known"])
                for where, shown in (("Villa", [names[1]]), ("Bank", [names[0], names[3]]),
                                     ("Map not known", [names[4]])):
                    at.pills(key=f"{key}_maps").set_value(where).run()
                    self.assertFalse(at.exception)
                    if key == "heat":  # each pick starts from its newest matches
                        self.assertEqual(at.multiselect(key=f"heat_matches · {where}").value, shown, where)
                    else:  # the newest of them, of these
                        picker = at.selectbox(key="replay_match")
                        self.assertEqual((picker.value, len(picker.options)), (shown[0], len(shown)), where)
                    self.assertEqual(len(self.viewers(at)), 1)

    def test_a_match_that_wont_read(self):
        at = self.start("replay.py", lambda paths: (_ for _ in ()).throw(ReplayParseError("corrupt")))
        self.assertFalse(at.exception)
        self.assertIn("corrupt", at.warning[0].value)
        self.assertEqual(self.viewers(at), [])

    def test_without_the_viewers_files(self):
        with mock.patch.object(replay_view, "VIEWER_DIR", Path(tempfile.gettempdir()) / "no-viewer-here"):
            self.assertFalse(replay_view.available())
            for page in ("replay.py", "heatmaps.py"):
                at = self.start(page)
                self.assertFalse(at.exception)
                self.assertIn("Reinstall", at.warning[0].value)
                self.assertEqual(self.viewers(at), [])

    def test_what_the_pages_say_with_nothing_to_play_back(self):
        """No replays opened, a source that couldn't be read, one with no matches, and the demo
        season (made-up matches, no positions): each says why, and neither page shows the viewer."""
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        empty = {"sig": ("upload", "x"), "workdir": str(folder), "parsed": {}, "skipped": None, "groups": {}}
        cases = [("Open your replays", {}, True),  # what it says, the session, and a link to the Dashboard
                 ("not a replay zip", {"source": {**empty, "error": "not a replay zip"}}, True),
                 ("No matches in your replays", {"source": empty}, False),
                 ("demo season", {sources.DEMO_KEY: str(folder / "demo")}, False)]
        for said, state, links in cases:
            for page in ("replay.py", "heatmaps.py"):
                # a page run on its own has no navigation to link to (test_structure checks the link)
                with self.subTest(said, page=page), mock.patch("streamlit.page_link") as link:
                    at = self.start(page, state=state)
                    self.assertFalse(at.exception)
                    shown = " ".join(e.value for e in [*at.info, *at.caption])
                    self.assertIn(said, shown)
                    self.assertEqual(self.viewers(at), [])
                    self.assertEqual(link.called, links)

    def test_the_viewer_keeps_its_own_colours_without_a_theme(self):
        with mock.patch("branding.current_theme", side_effect=RuntimeError("no theme")):
            self.assertIsNone(replay_view.accent())
        self.assertIn(":root{--accent:#12ab34;}", replay_view.page([], accent="#12ab34"))
        self.assertNotIn("display: none", replay_view.page([], accent="red; } body { display: none"))


class TestBrowserEdition(unittest.TestCase):
    """The browser edition's Replays section carries the same viewer and maps inside its one page."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("browser_build_replays", SCRIPTS.parent / "browser" / "build.py")
        cls.build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.build)

    def test_the_maps_and_floor_images_go_inside_the_page(self):
        viewer = self.build.replay_viewer()
        self.assertEqual(viewer["maps"], replay_view.maps())
        self.assertLessEqual({"bank_1f.webp", "bank_2f.webp", "bank_basement.webp"}, set(viewer["images"]))
        self.assertTrue(all(url.startswith("data:image/webp;base64,") for url in viewer["images"].values()))
        self.assertEqual(viewer["operatorNames"]["Jager"], "Jäger")

    def test_the_page_has_the_section_and_its_scripts(self):
        real = Path.read_text

        def read_text(path, *args, **kwargs):  # Go's wasm_exec.js is only there once the parser is built
            return "/* wasm_exec */" if path.name == "wasm_exec.js" else real(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", read_text):
            html = self.build.page(False, b"")
        self.assertIn('id="tab-replays"', html)
        self.assertIn('id="replays-content"', html)
        self.assertIn("window.R6Replay = {", html)                      # the viewer
        self.assertIn('document.addEventListener("r6replay"', html)     # the section (browser/replays.js)
        self.assertIn("parseMatch(rounds, { positions: true })", html)  # the Dashboard reads positions
        # every inline script ends where it should: nothing inside one closes it early
        self.assertEqual(html.count("<script"), html.count("</script>"))


if __name__ == "__main__":
    unittest.main()
