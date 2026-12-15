"""Tests for what helps people along: the update banner and betas (updates.py, app_info's versions), the tour and
what's new (welcome.py), and the simple tasks the assistant does (assistant_tasks.py, assistant_actions.py, assistant_ui.py).
Run from the repo root:  python -m unittest discover -s scripts"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import streamlit as st
from streamlit.testing.v1 import AppTest

import app_info
import assistant_actions
import assistant_tasks
import demo_season
import desktop_settings
import parser as replay_parser
import season_stats
import updates
import welcome
from ask_engine import Vocab
from assistant import answer_anything
from stats_db import StatsDB

APP = str(Path(__file__).with_name("app.py"))
NOW = datetime(2026, 10, 17, 12, 0)
NONE = {"stable": None, "beta": None}


def release(version: str, beta: bool = False) -> dict:
    return {"version": version, "url": f"https://github.com/o/r/releases/tag/v{version}", "beta": beta,
            "installer": f"https://github.com/o/r/releases/download/v{version}/R6MatchStats-Setup.exe"}


class AppCase(unittest.TestCase):
    """The app in a throwaway folder: its stats, the Windows app's settings, and GitHub's releases as given."""

    releases = NONE

    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        self.data = Path(folder) / "R6MatchStats"
        st.cache_data.clear()
        self.addCleanup(st.cache_data.clear)
        for patch in (mock.patch.object(season_stats, "DEFAULT_DB_PATH", Path(folder) / "stats.db"),
                      mock.patch("branding.DEFAULT_DB_PATH", Path(folder) / "stats.db"),
                      mock.patch.object(replay_parser, "find_replay_folders", return_value=[]),
                      mock.patch("rosters.update_on_launch"),  # never online in a test
                      mock.patch.object(app_info, "latest_releases", side_effect=lambda *a, **k: self.releases),
                      mock.patch.object(app_info, "is_loopback", return_value=True),
                      mock.patch.dict(os.environ, {"LOCALAPPDATA": folder})):
            patch.start()
            self.addCleanup(patch.stop)

    def start(self, windows: bool = True, demo: bool = False) -> AppTest:
        """The app started: as the Windows app (from here on in the test), or the website."""
        if windows:
            self.enterContext(mock.patch.dict(os.environ, {"R6_DESKTOP": "1"}))
        at = AppTest.from_file(APP, default_timeout=60)
        if demo:
            at.query_params["demo"] = "1"
        at.run()
        self.assertFalse(at.exception)
        return at

    def keys(self, at: AppTest) -> list[str]:
        return [b.key for b in at.button]

    def link_urls(self, at: AppTest) -> list[str]:
        return [b.proto.url for b in at.get("link_button")]


# ---------------------------------------------------------------- versions --

class TestVersions(unittest.TestCase):
    def test_betas_come_before_their_release(self):
        order = ["1.9.1", "1.10.0-beta.1", "v1.10.0-beta.2", "1.10.0-beta.10", "1.10.0", "app-v1.10.1", "1.11"]
        self.assertEqual(sorted(order, key=app_info.version_key), order)
        self.assertTrue(app_info.newer("1.10.0", "1.10.0-beta.3"))
        self.assertFalse(app_info.newer("1.10.0-beta.3", "1.10.0"))
        self.assertEqual(app_info.release_label("v1.10.0-beta.2"), "1.10.0-beta.2")
        self.assertEqual(app_info.release_label("app-v1.2.0"), "1.2.0")
        self.assertTrue(app_info.is_beta("1.10.0-beta.2"))
        self.assertFalse(app_info.is_beta("1.10.0"))

    def fetch(self, releases: list[dict]) -> dict:
        response = mock.MagicMock()
        response.__enter__.return_value = io.BytesIO(json.dumps(releases).encode())
        with mock.patch("urllib.request.urlopen", return_value=response):
            return app_info.latest_releases("o/r", details=False)

    @staticmethod
    def tag(tag: str, *assets: str, **flags) -> dict:
        return {"tag_name": tag, "html_url": f"https://github.com/o/r/releases/tag/{tag}", **flags,
                "assets": [{"name": a, "browser_download_url": f"https://dl/{tag}/{a}"} for a in assets]}

    def test_the_newest_release_and_the_beta_after_it(self):
        found = self.fetch([self.tag("v2.1.0-beta.2", "R6MatchStats-Setup.exe", prerelease=True),
                            self.tag("v2.1.0-beta.1", "R6MatchStats-Setup.exe", prerelease=True),
                            self.tag("v2.0.0", "R6MatchStats-Setup.exe")])
        self.assertEqual((found["stable"]["version"], found["stable"]["beta"]), ("2.0.0", False))
        self.assertEqual((found["beta"]["version"], found["beta"]["beta"]), ("2.1.0-beta.2", True))
        self.assertEqual(found["beta"]["installer"], "https://dl/v2.1.0-beta.2/R6MatchStats-Setup.exe")

    def test_a_beta_whose_release_is_out_isnt_offered(self):
        found = self.fetch([self.tag("v2.1.0", "R6MatchStats-Setup.exe"),
                            self.tag("v2.1.0-beta.2", "R6MatchStats-Setup.exe", prerelease=True)])
        self.assertEqual(found["stable"]["version"], "2.1.0")
        self.assertIsNone(found["beta"])


class TestWhatsOffered(unittest.TestCase):
    """updates.available: the release to update to, and a beta to try."""

    def offered(self, version: str, stable: str | None, beta: str | None, betas: bool = True):
        found = {"stable": stable and release(stable), "beta": beta and release(beta, beta=True)}
        with mock.patch.object(app_info, "APP_VERSION", version), mock.patch.object(updates, "releases",
                                                                                     return_value=found), \
                mock.patch.object(updates, "wants_betas", return_value=betas):
            update, trial = updates.available()
        return update and update["version"], trial and trial["version"]

    def test_on_a_release(self):
        self.assertEqual(self.offered("1.9.1", "1.10.0", None), ("1.10.0", None))
        self.assertEqual(self.offered("1.10.0", "1.10.0", "1.11.0-beta.1"), (None, "1.11.0-beta.1"))
        self.assertEqual(self.offered("1.10.0", "1.10.0", "1.11.0-beta.1", betas=False), (None, None))
        self.assertEqual(self.offered("1.9.1", "1.10.0", "1.11.0-beta.1"), ("1.10.0", "1.11.0-beta.1"))
        self.assertEqual(self.offered("1.10.0", None, None), (None, None))  # GitHub unreachable

    def test_on_a_beta_the_next_beta_or_the_release(self):
        self.assertEqual(self.offered("1.10.0-beta.2", "1.9.1", "1.10.0-beta.3"), ("1.10.0-beta.3", None))
        self.assertEqual(self.offered("1.10.0-beta.3", "1.10.0", None), ("1.10.0", None))  # the release is out
        self.assertEqual(self.offered("1.10.0-beta.3", "1.9.1", "1.10.0-beta.3"), (None, None))


class TestUpdateBanner(AppCase):
    def test_a_newer_version_on_the_page_the_app_opens_on(self):
        self.releases = {"stable": release("99.0.0"), "beta": None}
        at = self.start()
        self.assertIn("**Version 99.0.0 is out.**", at.info[0].value)
        self.assertIn(release("99.0.0")["installer"], self.link_urls(at))
        at.button(key="update_later").click().run()  # until the app starts again
        self.assertFalse(any("is out" in i.value for i in at.info))

    def test_a_beta_to_try_says_its_still_being_tested(self):
        self.releases = {"stable": release(app_info.APP_VERSION), "beta": release("99.0.0-beta.1", beta=True)}
        at = self.start()
        line = next(c.value for c in at.caption if "Beta 99.0.0-beta.1 is out" in c.value)
        self.assertIn("still being tested", line)
        self.assertIn(release("99.0.0-beta.1")["installer"], self.link_urls(at))
        at.button(key="update_no_betas").click().run()
        self.assertFalse(desktop_settings.setting(self.data, "beta_notices"))
        self.assertFalse(any("Beta 99.0.0-beta.1" in c.value for c in at.caption))
        at.switch_page("download.py").run()  # turned back on there
        self.assertFalse(at.toggle(key="download_betas").value)
        at.toggle(key="download_betas").set_value(True).run()
        self.assertTrue(desktop_settings.setting(self.data, "beta_notices"))

    def test_the_website_and_an_up_to_date_app_say_nothing(self):
        self.releases = {"stable": release("99.0.0"), "beta": None}
        self.assertFalse(any("is out" in i.value for i in self.start(windows=False).info))
        self.releases = {"stable": release(app_info.APP_VERSION), "beta": None}
        st.cache_data.clear()
        at = self.start()
        self.assertFalse([k for k in self.keys(at) if k and k.startswith("update_")])


# ------------------------------------------------------------ tour and news --

class TestWelcome(AppCase):
    def test_a_new_install_gets_the_tour_once(self):
        at = self.start()
        self.assertIn("welcome_next", self.keys(at))
        self.assertEqual(desktop_settings.text_setting(self.data, "welcome_version"), app_info.APP_VERSION)
        for _ in welcome.TOUR[1:]:
            at.button(key="welcome_next").click().run()
            self.assertFalse(at.exception)
        self.assertNotIn("welcome_next", self.keys(at))
        self.assertIn("welcome_demo", self.keys(at))
        at.button(key="welcome_back").click().run()
        self.assertIn("welcome_next", self.keys(at))
        at.button(key="welcome_skip").click().run()
        self.assertNotIn("welcome_open", at.session_state)
        self.assertNotIn("welcome_next", self.keys(at))
        again = self.start()  # started again: not again
        self.assertNotIn("welcome_next", self.keys(again))
        self.assertNotIn("welcome_got_it", self.keys(again))

    def test_the_tour_can_start_the_demo_season(self):
        at = self.start()
        for _ in welcome.TOUR[1:]:
            at.button(key="welcome_next").click().run()
        at.button(key="welcome_demo").click().run()
        self.assertFalse(at.exception)
        self.assertIn("demo_season_folder", at.session_state)
        self.assertNotIn("welcome_next", self.keys(at))

    def test_after_an_update_whats_new_once(self):
        desktop_settings.save_text_setting(self.data, "welcome_version", "1.9.1")
        at = self.start()
        self.assertIn("welcome_got_it", self.keys(at))
        self.assertNotIn("welcome_next", self.keys(at))
        title, lines = welcome.whats_new()
        self.assertIn(title, [h.value for h in at.subheader][0])
        at.button(key="welcome_got_it").click().run()
        self.assertNotIn("welcome_got_it", self.keys(at))
        self.assertNotIn("welcome_got_it", self.keys(self.start()))

    def test_someone_who_used_an_earlier_version_isnt_given_the_tour(self):
        self.data.mkdir(parents=True)
        (self.data / "replay_folder.json").write_text('{"path": "C:/replays"}', encoding="utf-8")
        at = self.start()  # no version saved: 1.9 didn't keep one
        self.assertIn("welcome_got_it", self.keys(at))
        self.assertNotIn("welcome_next", self.keys(at))

    def test_a_beta_and_its_fixes_are_the_same_news(self):
        desktop_settings.save_text_setting(self.data, "welcome_version", "1.10.0-beta.2")
        with mock.patch.object(welcome, "APP_VERSION", "1.10.0-beta.3"):
            self.assertNotIn("welcome_got_it", self.keys(self.start()))
        desktop_settings.save_text_setting(self.data, "welcome_version", "1.10.0")
        with mock.patch.object(welcome, "APP_VERSION", "1.10.1"):
            self.assertNotIn("welcome_got_it", self.keys(self.start()))

    def test_the_release_after_its_betas_says_it_once_more(self):
        """What was added after the betas (Charts' Advanced options in 1.10) reaches those who tried them."""
        desktop_settings.save_text_setting(self.data, "welcome_version", "1.10.0-beta.3")
        with mock.patch.object(welcome, "APP_VERSION", "1.10.0"):
            self.assertIn("welcome_got_it", self.keys(self.start()))
            self.assertNotIn("welcome_got_it", self.keys(self.start()))  # once

    def test_from_the_sidebar_on_the_website_too(self):
        at = self.start(windows=False)
        self.assertNotIn("welcome_next", self.keys(at))  # never by itself on the website
        at.button(key="welcome_tour").click().run()
        self.assertIn("welcome_next", self.keys(at))
        at.button(key="welcome_skip").click().run()
        at.button(key="welcome_new").click().run()
        self.assertIn("welcome_got_it", self.keys(at))

    def test_whats_new_is_said_for_this_version(self):
        self.assertIsNotNone(welcome.whats_new(), f"add {app_info.APP_VERSION}'s news to welcome.WHATS_NEW")
        self.assertEqual(welcome.whats_new("1.10.0-beta.3"), welcome.whats_new("1.10.2"))
        self.assertIn("fixes a few things", welcome.whats_new_text("0.1.0"))

    def test_the_news_and_tour_name_pages_that_are_there(self):
        from menu import TITLES
        told = " ".join(line for _, lines in welcome.WHATS_NEW.values() for line in lines)
        told += " ".join(text for _, _, text in welcome.TOUR)
        pages = {"Export & share", "Display & accessibility", "Sync & devices", "Privacy & offline", "Team Analytics",
                 "Coach", "Match day", "Players"}
        bold = set(re.findall(r"\*\*([^*]+)\*\*", told))
        for page in pages:
            self.assertIn(page, bold)  # told about
            self.assertIn(page, TITLES.values())  # and in the menu by that name


# ------------------------------------------------------------------ tasks --

class FakeSession:
    """What assistant_actions.run uses of the Session, over a stats database."""

    def __init__(self, db: StatsDB):
        self.db, self.replays, self.opened = db, None, None

    def stats(self):
        return contextlib.nullcontext(self.db)

    def open_on_dashboard(self, name: str) -> None:
        self.opened = name


class TestTasks(unittest.TestCase):
    """What the assistant reads as a task, and what doing one changes."""

    def setUp(self):
        self.db = StatsDB(":memory:")
        demo_season.load(self.db)
        self.addCleanup(self.db.close)
        self.vocab = Vocab.from_db(self.db)
        self.newest = self.db.query("SELECT match_id, source FROM matches ORDER BY played_at DESC, match_id")

    def read(self, question: str, here: str | None = None):
        return assistant_tasks.read(question, self.db, self.vocab, here, NOW)

    def task(self, question: str, here: str | None = None) -> dict:
        found = self.read(question, here)
        self.assertIsNotNone(found, question)
        self.assertIsNotNone(found[1], f"{question}: {found[0]}")
        return found[1]

    def test_what_the_news_says_the_assistant_does_it_does(self):
        line = next(line for line in welcome.WHATS_NEW["1.11"][1] if line.startswith("**The assistant"))
        for question in re.findall(r"“([^”]+)”", line):
            self.task(question)

    def test_moving_around_is_done_straight_away(self):
        cases = {"open my last match": "open_match", "show me the tour": "tour", "Start the demo season": "demo",
                 "leave the demo": "leave_demo", "clear the chat": "clear", "dock right": "dock",
                 "check for updates": "updates", "can you open my last game please": "open_match",
                 "show my last match on the dashboard": "open_match"}
        for question, do in cases.items():
            with self.subTest(question):
                task = self.task(question)
                self.assertEqual(task["do"], do)
                self.assertFalse(task.get("confirm"))
        self.assertEqual(self.task("open my last match")["source"], self.newest[0]["source"])

    def test_changing_your_stats_asks_first(self):
        task = self.task("Can you mark my last match as a scrim?")
        self.assertEqual((task["do"], task["ids"], task["type"], task["stage"], task["confirm"]),
                         ("set_type", [self.newest[0]["match_id"]], "Scrim", None, True))
        task = self.task("my last 3 matches were playoff semifinals")
        self.assertEqual((task["ids"], task["type"], task["stage"]),
                         ([r["match_id"] for r in self.newest[:3]], None, "Playoffs: Semifinals"))
        self.assertEqual(task["label"], "Mark them as Playoffs: Semifinals")
        shown = self.newest[2]["match_id"]  # the Dashboard's
        self.assertEqual(self.task("mark this match as game day", here=shown)["ids"], [shown])
        note = self.task("add a note to my last match: Work on *retakes*")
        self.assertEqual((note["do"], note["id"], note["note"]), ("note", self.newest[0]["match_id"], "Work on *retakes*"))
        goal = self.task("set my K/D goal to 1.2")
        self.assertEqual((goal["do"], goal["player"], goal["stat"], goal["target"]), ("goal", self.vocab.me, "kd", 1.2))
        self.assertEqual(self.task("set a goal of 60% KOST")["stat"], "kost")

    def test_what_cant_be_done_says_why(self):
        self.assertIsNone(self.read("mark this match as a scrim")[1])  # not on the Dashboard
        self.assertIn("I can't find", self.read("mark tonight's matches as scrims")[0])
        self.assertIsNone(self.read("set Nobody's K/D goal to 1")[1])

    def test_questions_arent_tasks(self):
        for question in ("show my last 5 matches", "was my last match a scrim?", "my K/D in scrims",
                         "count my kills in ranked in my last match", "my record in my last 5 matches in the playoffs",
                         "how did I do in my last match", "what's my win rate in the semifinals", "my last match",
                         "analyze my last match", "is there an update to my stats"):
            with self.subTest(question):
                self.assertIsNone(self.read(question))
                self.assertIsNone(answer_anything(question, self.db, vocab=self.vocab, now=NOW).task)

    def test_the_assistant_says_it_and_the_page_it_opens(self):
        reply = answer_anything("take me to match history", self.db, vocab=self.vocab, now=NOW)
        self.assertEqual(reply.task, {"do": "go", "page": "history", "label": "Open Match History"})
        reply = answer_anything("mark my last match as practice", self.db, vocab=self.vocab, now=NOW)
        self.assertEqual((reply.kind, reply.task["do"]), ("task", "set_type"))
        self.assertIn("Do simple tasks", answer_anything("what can you do?", self.db).text)

    def test_doing_them(self):
        session = FakeSession(self.db)
        first = self.newest[0]["match_id"]
        out = assistant_actions.run(self.task("mark my last match as a scrim"), session)
        self.assertEqual((out["kind"], out["rerun"]), ("success", True))
        self.assertEqual(self.db.kind(first)[0], "Scrim")  # its stage and league stay
        self.db.save_note(first, "Comms were good", "https://youtu.be/x")
        assistant_actions.run(self.task("note on my last match: work on retakes"), session)
        self.assertEqual(self.db.notes()[first], {"note": "Comms were good\nwork on retakes",
                                                  "vod": "https://youtu.be/x"})
        assistant_actions.run(self.task("set my KOST goal to 70%"), session)
        self.assertEqual(self.db.goals(self.vocab.me), {"kost": 70.0})
        out = assistant_actions.run(self.task("open my last match"), session)  # its replay isn't open here
        self.assertEqual((out["kind"], out["go"], session.opened), ("warning", "dashboard", None))
        self.assertEqual(assistant_actions.run({"do": "go", "page": "teams"}, session)["go"], "teams")
        self.assertEqual(assistant_actions.run({"do": "dock", "edge": "left"}, session)["kind"], "warning")  # not here

    def test_opening_a_match_whose_replay_is_open(self):
        session = FakeSession(self.db)
        session.replays = mock.Mock(has=lambda name: name == "here.rec")
        out = assistant_actions.run({"do": "open_match", "source": "here.rec"}, session)
        self.assertEqual((out["kind"], out["go"], session.opened), ("success", "dashboard", "here.rec"))

    def test_the_tour_the_demo_and_docking(self):
        import app_info
        import sources
        import welcome

        session = FakeSession(self.db)
        with mock.patch.object(welcome, "open_tour") as tour:
            self.assertTrue(assistant_actions.run({"do": "tour"}, session)["rerun"])
        tour.assert_called_once_with()
        for do, on, started, stopped in (("demo", False, 1, 0), ("demo", True, 0, 0), ("leave_demo", True, 0, 1),
                                         ("leave_demo", False, 0, 0)):
            with self.subTest(do=do, on=on), mock.patch.object(sources, "demo_active", return_value=on), \
                    mock.patch.object(sources, "start_demo") as start, mock.patch.object(sources, "stop_demo") as stop:
                self.assertTrue(assistant_actions.run({"do": do}, session)["rerun"])  # only a change if it's needed
                self.assertEqual((start.call_count, stop.call_count), (started, stopped))
        with mock.patch.object(app_info, "can_dock", return_value=True), \
                mock.patch.object(app_info, "send_window_command") as window:
            assistant_actions.run({"do": "dock", "edge": "right"}, session)
            assistant_actions.run({"do": "undock"}, session)
        self.assertEqual(window.call_args_list, [mock.call("dock", edge="right"), mock.call("undock")])

    def test_what_it_cant_do_or_couldnt_do_says_so(self):
        out = assistant_actions.run({"do": "fly"}, FakeSession(self.db))
        self.assertEqual((out["kind"], out["text"]), ("warning", "I can't do that one."))
        out = assistant_actions.run({"do": "note", "id": "nope"}, FakeSession(self.db))  # no note: a KeyError
        self.assertEqual((out["kind"], out["go"], out["rerun"]), ("warning", None, False))
        self.assertTrue(out["text"].startswith("That didn't work: "))

    def test_checking_for_updates(self):
        import app_info
        import connections
        import updates

        def check(windows=True, offline=False, available=(None, None), found=None):
            with mock.patch.object(app_info, "is_windows_app", return_value=windows), \
                    mock.patch.object(connections, "offline", return_value=offline), \
                    mock.patch.object(updates, "available", return_value=available), \
                    mock.patch.object(updates, "releases", return_value=found or {"stable": None, "beta": None}):
                return assistant_actions.run({"do": "updates"}, FakeSession(self.db))

        version = app_info.APP_VERSION
        self.assertIn("The website is always the newest", check(windows=False)["text"])
        out = check(offline=True)
        self.assertEqual((out["kind"], out["go"]), ("warning", "privacy"))
        out = check(available=({"version": "9.0.0", "url": "https://example.com/r", "beta": True}, None))
        self.assertEqual((out["kind"], out["go"]), ("success", "download"))
        self.assertIn(f"Version 9.0.0 (a beta) is out (you have {version})", out["text"])
        self.assertIn("I couldn't reach GitHub", check()["text"])
        newest = check(found={"stable": {"version": version}})
        self.assertEqual(newest, {"text": f"You're on the newest version, {version}.", "kind": "success", "go": None,
                                  "rerun": False})
        self.assertIn("There's a beta, 9.1.0-beta.1", check(available=(None, {"version": "9.1.0-beta.1"}),
                                                              found={"stable": {"version": version}})["text"])

    def test_how_the_app_looks(self):
        cases = {"make the text bigger": {"text": 1}, "bigger text": {"text": 1}, "zoom in": {"text": 1},
                 "make the font a bit smaller": {"text": -1}, "decrease text size": {"text": -1},
                 "turn on high contrast": {"contrast": "High"}, "high contrast": {"contrast": "High"},
                 "turn off high contrast": {"contrast": "Standard"}, "high contrast off": {"contrast": "Standard"},
                 "use colorblind colours": {"results": "Blue and orange"},
                 "colour blind mode off": {"results": "Green and red"},
                 "turn off animations": {"motion": False}, "reduce motion": {"motion": False},
                 "turn on animations": {"motion": True}}
        for question, changes in cases.items():
            with self.subTest(question):
                task = self.task(question)
                self.assertEqual((task["do"], task["changes"]), ("display", changes))
                self.assertFalse(task.get("confirm"))  # done straight away, and undone as easily
        for question in ("contrast", "what is high contrast", "is there a colorblind mode?", "text"):
            with self.subTest(question):
                self.assertIsNone(self.read(question))  # asking about it, not asking for it

    def test_going_offline(self):
        import connections

        cases = {"go offline": True, "turn on offline mode": True, "offline mode on": True, "stay offline": True,
                 "turn off offline mode": False, "offline mode off": False, "go back online": False}
        for question, on in cases.items():
            with self.subTest(question):
                task = self.task(question)
                self.assertEqual((task["do"], task["on"]), ("offline", on))
        for question in ("offline", "what is offline mode", "is offline mode on?"):
            with self.subTest(question):
                self.assertIsNone(self.read(question))  # asking about it, not asking for it
        for patch in (mock.patch.object(st, "session_state", {}),
                      mock.patch.object(connections, "_saved_here", return_value=False)):
            self.enterContext(patch)
        out = assistant_actions.run(self.task("go offline"), FakeSession(self.db))
        self.assertEqual((out["kind"], out["rerun"]), ("success", True))
        self.assertIn("Kept for this visit", out["text"])
        self.assertTrue(connections.offline())

    def test_changing_how_it_looks(self):
        import display_settings

        for patch in (mock.patch.object(st, "session_state", {}),
                      mock.patch.object(display_settings, "saved_here", return_value=False)):
            self.enterContext(patch)
        out = assistant_actions.run(self.task("make the text bigger"), FakeSession(self.db))
        self.assertEqual((out["kind"], out["text"], out["rerun"]), ("success", "Done. Text size: **Large**.", True))
        assistant_actions.run(self.task("turn off animations"), FakeSession(self.db))
        self.assertEqual(display_settings.current().changed(), ["text", "motion"])


class TestTaskPanel(AppCase):
    """The chat panel doing them, with the demo season."""

    def ask(self, at: AppTest, question: str) -> dict | None:
        if "assistant_open" not in at.session_state or not at.session_state["assistant_open"]:
            at.button(key="assistant_launch").click().run()
        at.chat_input(key="assistant_input").set_value(question).run()
        self.assertFalse(at.exception)
        chat = at.session_state["assistant_chat"]
        return chat[-1] if chat else None

    def demo_db(self, at: AppTest) -> StatsDB:
        return StatsDB(Path(at.session_state["demo_season_folder"]) / "stats.db")

    def test_a_change_waits_for_its_button(self):
        at = self.start(windows=False, demo=True)
        with self.demo_db(at) as db:
            last = db.query("SELECT match_id FROM matches ORDER BY played_at DESC, match_id")[0]["match_id"]
            before = db.kind(last)
        message = self.ask(at, "mark my last match as a scrim")
        self.assertTrue(message["task"]["confirm"])
        with self.demo_db(at) as db:
            self.assertEqual(db.kind(last), before)  # nothing yet
        i = len(at.session_state["assistant_chat"]) - 1
        at.button(key=f"assistant_task_{i}").click().run()
        self.assertFalse(at.exception)
        with self.demo_db(at) as db:
            self.assertEqual(db.kind(last)[0], "Scrim")
        done = at.session_state["assistant_chat"][i]
        self.assertEqual((done["task"], done["done_kind"]), (None, "success"))
        message = self.ask(at, "mark my last match as ranked")
        i = len(at.session_state["assistant_chat"]) - 1
        at.button(key=f"assistant_task_cancel_{i}").click().run()
        with self.demo_db(at) as db:
            self.assertEqual(db.kind(last)[0], "Scrim")
        self.assertEqual(at.session_state["assistant_chat"][i]["done"], "Left as it was.")

    def test_moving_around_happens_straight_away(self):
        at = self.start(windows=False, demo=True)
        self.ask(at, "take me to match history")
        self.assertEqual(at.title[0].value, "Match History")
        message = self.ask(at, "show me the tour")
        self.assertIsNone(message["task"])
        self.assertIn("welcome_next", self.keys(at))
        at.button(key="welcome_skip").click().run()
        self.assertIsNone(self.ask(at, "clear the chat"))
        self.assertEqual(at.session_state["assistant_chat"], [])

    def test_bigger_text_shows_at_once_and_is_kept(self):
        at = self.start(windows=False, demo=True)
        self.ask(at, "make the text a lot bigger")
        self.ask(at, "use colorblind colours")
        css = next(m.value for m in at.markdown if m.value.startswith("<style>"))
        self.assertIn("html {font-size:18px;}", css)
        self.assertIn("--pos:#6cb4ee", css)
        saved = json.loads((season_stats.DEFAULT_DB_PATH.parent / "display.json").read_text(encoding="utf-8"))
        self.assertEqual((saved["text"], saved["results"]), ("Large", "Blue and orange"))

    def test_ask_offers_the_tasks_button(self):
        at = self.start(windows=False, demo=True)
        at.switch_page("ask.py").run()
        at.text_input(key="ask_question").set_value("mark my last match as practice")
        at.button[[b.label for b in at.button].index("Ask")].click().run()
        self.assertFalse(at.exception)
        at.button(key="ask_task").click().run()
        self.assertFalse(at.exception)
        self.assertTrue(any("Marked your last match as **Practice**" in s.value for s in at.success))


if __name__ == "__main__":
    unittest.main()
