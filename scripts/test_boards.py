"""Team boards: what a saved or shared board may hold (boards.py), where they're saved, and the Team board page,
with the Pin buttons on Ask and Charts."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest import mock

import boards
import demo_season
from ask_engine import Vocab
from assistant import answer_anything
from chart_engine import ChartSpec, build, parse
from session import Session
from stats_db import StatsDB
from team_accounts import TeamStore
from test_pages import SITUATIONS, problems


class TestWhatABoardHolds(unittest.TestCase):
    def test_every_template_is_kept_as_it_is(self):
        for name in boards.TEMPLATES:
            with self.subTest(name):
                board = boards.from_template(name)
                self.assertEqual(boards.clean({"boards": [board]}), [board])

    def test_a_shared_board_opens_as_a_new_one(self):
        board = boards.from_template("Team review")
        board["panels"].append(boards.panel("chart", "EPS", asdict(ChartSpec(metric="eps", maps=["Bank"]))))
        opened, = boards.from_file(boards.shared_file(board))
        strip = lambda b: (b["name"], [{k: v for k, v in p.items() if k != "id"} for p in b["panels"]])
        self.assertEqual(strip(opened), strip(board))
        ids = {t["id"] for b in (board, opened) for t in [b, *b["panels"]]}
        self.assertEqual(len(ids), 2 * (1 + len(board["panels"])))  # none of them the same

    def test_a_file_that_is_not_a_board_says_so(self):
        for data in (b"", b"\xff\xfe", b"[]", b"{}", b'{"boards": 3}', b'{"boards": [3]}', b"[" * 100_000):
            with self.subTest(data[:12]), self.assertRaisesRegex(ValueError, "isn't a team board"):
                boards.from_file(data)
        with self.assertRaisesRegex(ValueError, "too large"):
            boards.from_file(b" " * 1_000_001)

    def test_panels_this_version_cannot_show_are_left_out(self):
        good = boards.panel("note", "Hold B")
        spec = asdict(ChartSpec())
        bad = [None, {}, {**good, "id": "x/y"}, {**good, "id": "a1", "kind": "hologram"}, {**good, "id": "a2", "kind": []},
               {**good, "id": "a3", "about": 3}, good,  # the same panel twice
               *({**good, "id": f"s{i}", "kind": "chart", "spec": s} for i, s in enumerate(
                   (3, {"nope": 1}, {**spec, "metric": "nope"}, {**spec, "kind": []}, {**spec, "players": "me"},
                    {**spec, "maps": [3]}, {**spec, "last_matches": "9"}, {**spec, "since": {}}, {**spec, "limit": -1})))]
        board = {"id": "b1", "name": " ", "panels": [good, *bad]}
        self.assertEqual(boards.clean({"boards": [board, "x", {"id": "b2"}]}),
                         [{"id": "b1", "name": "Board", "panels": [good]}])

    def test_every_template_question_and_chart_is_answered(self):
        with tempfile.TemporaryDirectory() as folder, StatsDB(Path(folder) / "stats.db") as db:
            demo_season.load(db)
            vocab = Vocab.from_db(db)
            for name, (_, panels) in boards.TEMPLATES.items():
                for kind, *about in panels:
                    with self.subTest(board=name, panel=about):
                        if kind == "ask":
                            self.assertTrue(answer_anything(about[0], db, vocab=vocab).answered)
                        elif kind == "chart":
                            self.assertTrue(build(parse(about[0], vocab), db, vocab).ok)


class TestATeamSharesItsBoards(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = TeamStore(folder.name)
        self.store.create("coach@school.edu", "correct horse battery staple", "School Varsity")
        self.session = Session({})
        self.session.team_token = self.store.login("coach@school.edu", "correct horse battery staple")
        for patch in (mock.patch("boards.shared_active", return_value=True),
                      mock.patch("boards.store", return_value=self.store)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_two_people_changing_boards_at_once_keep_both_changes(self):
        boards.change(self.session, lambda saved: saved.append(boards.from_template("Match prep")))
        raced = []

        def edit(saved):
            if not raced:  # a teammate saves while this change is being made
                raced.append(True)
                boards.change(self.session, lambda theirs: theirs.append(boards.from_template("Team review")))
            saved[0]["name"] = "Finals"

        boards.change(self.session, edit)
        self.assertEqual([b["name"] for b in boards.load(self.session)], ["Finals", "Team review"])


class TestTheTeamBoardPage(unittest.TestCase):
    def open(self, situation=SITUATIONS[3], page="team_board.py"):  # a season with replays and teams
        return situation.start(self).switch_page(page).run()

    def saved(self) -> list[dict]:
        path = Path(os.environ["LOCALAPPDATA"]) / "boards.json"  # beside the stats database
        return json.loads(path.read_text(encoding="utf-8"))["boards"]

    def test_a_board_is_made_arranged_and_deleted(self):
        at = self.open().button(key="board_start_Match prep").click().run()
        at = at.toggle(key="board_edit").set_value(True).run()
        first, second, *_ = [p["id"] for p in self.saved()[0]["panels"]]
        at = at.button(key=f"board_down_{first}").click().run()
        at = at.button(key=f"board_size_{first}").click().run()
        at = at.button(key=f"board_remove_{second}").click().run()
        self.assertFalse(problems(at))
        board, = self.saved()
        self.assertEqual((board["panels"][0]["id"], board["panels"][0]["wide"], len(board["panels"])), (first, False, 3))
        at = at.text_input(key=f"board_name_{board['id']}").set_value("Finals").run()
        self.assertEqual(at.selectbox(key="board_open").options, ["Finals"])
        at = at.button(key=f"board_delete_{board['id']}").click().run()
        self.assertFalse(problems(at))
        self.assertEqual(self.saved(), [])

    def test_every_kind_of_panel_can_be_added(self):
        at = self.open().button(key="board_start_Empty board").click().run()  # opens ready to edit
        typed = {"ask": "Who should I bench?", "chart": "My K/D over time", "note": "Hold *B* <b>first</b>"}
        for kind in boards.KINDS:
            at = at.selectbox(key="board_kind").set_value(kind).run()
            if kind in typed:
                at = at.button(key="board_add").click().run()
                self.assertTrue(at.warning, "nothing typed yet")
                box = at.text_area if kind == "note" else at.text_input
                at = box(key=f"board_about_{kind}").set_value(typed[kind]).run()
            at = at.button(key="board_add").click().run()
            self.assertFalse(problems(at), kind)
        self.assertEqual([p["kind"] for p in self.saved()[0]["panels"]], list(boards.KINDS))
        self.assertIn(r"Hold \*B\* \<b\>first\</b\>", [m.value for m in at.markdown])  # shown as typed

    def test_the_demo_match_prep_board_plans_the_veto(self):
        at = self.open(SITUATIONS[2])  # the demo season: Match prep opens first, on its next opponent
        self.assertFalse(problems(at))
        veto = [m.value for m in at.markdown if m.value.startswith("**Map veto:** Pick ")]
        self.assertEqual(len(veto), 1)
        self.assertIn(" Ban ", veto[0])

    def test_panels_about_what_this_season_does_not_have(self):
        """A teammate's board names their team, players and opponents: each panel says so."""
        theirs = boards.from_template("Empty board")
        theirs["panels"] = [boards.panel(k, "Nobody's") for k in ("player", "maps", "roster", "opponent")]
        theirs["panels"] += [boards.panel("chart", "", asdict(ChartSpec(who=w, players=["gone"], teams=["Gone"])))
                             for w in ("players", "team")]
        at = self.open()
        path = Path(os.environ["LOCALAPPDATA"]) / "boards.json"
        path.write_bytes(boards.shared_file(theirs))
        at = at.run()
        self.assertFalse(problems(at))
        self.assertTrue(any("isn't a team you've saved" in c.value for c in at.caption))

    def test_an_unreadable_file_is_kept(self):
        at = self.open()
        path = Path(os.environ["LOCALAPPDATA"]) / "boards.json"
        path.write_text("{half a fi", encoding="utf-8")
        at = at.run().button(key="board_start_My progress").click().run()
        self.assertFalse(problems(at))
        self.assertEqual(path.with_name("boards-unreadable.json").read_text(encoding="utf-8"), "{half a fi")
        self.assertEqual(len(self.saved()), 1)

    def test_the_website_and_the_demo_keep_them_in_the_session_only(self):
        with mock.patch("boards.shared_active", return_value=False),                 mock.patch("boards.local_preferences", return_value=False), mock.patch("boards.write_json") as write:
            session = Session({})
            for demo, boards_now in ((False, 1), (True, 3), (False, 1)):  # the demo starts with two of its own
                with mock.patch("sources.demo_active", return_value=demo):
                    if not boards.load(session) or demo:
                        boards.change(session, lambda saved: saved.append(boards.from_template("My progress")))
                    self.assertEqual(len(boards.load(session)), boards_now)
        write.assert_not_called()

    def test_pin_an_answer_and_a_chart(self):
        at = self.open(page="ask.py")
        at.session_state["ask_last"] = "my best map"
        at = at.run().button(key="ask_pin_new").click().run()
        at = at.switch_page("charts.py").run()
        board, = self.saved()
        at = at.button(key=f"chart_pin_{board['id']}").click().run()  # as set in the menus
        at.text_input(key="chart_prompt").set_value("pie of the operators I play")
        at = next(b for b in at.button if b.label == "Draw").click().run()
        at = at.button(key=f"chart_pin_{board['id']}").click().run()  # as asked
        self.assertFalse(problems(at))
        panels = self.saved()[0]["panels"]
        self.assertEqual([(p["kind"], bool(p["spec"])) for p in panels], [("ask", False), ("chart", True), ("chart", False)])
        self.assertEqual(panels[2]["about"], "pie of the operators I play")
        self.assertFalse(problems(at.switch_page("team_board.py").run()))


if __name__ == "__main__":
    unittest.main()
