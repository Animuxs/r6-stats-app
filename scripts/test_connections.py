"""
test_connections.py
===================
What the app reaches on the internet (connections.py), and offline mode, which stops it: kept on this computer
for someone using it, for the visit for anyone else, and asked before every fetch, web font and web logo.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import streamlit as st

import connections
import desktop_settings
import replay_view
import updates
from connections import CONNECTIONS, NEVER_SENT, OFFLINE_NOTE, offline, remote, set_offline
from presentation import render_styles

SCRIPTS = Path(__file__).resolve().parent


class TestOfflineMode(unittest.TestCase):

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        for patch in (mock.patch.object(st, "session_state", {}),
                      mock.patch.object(connections, "_folder", return_value=self.folder)):
            patch.start()
            self.addCleanup(patch.stop)

    def here(self, on_this_pc: bool):
        patch = mock.patch.object(connections, "_saved_here", return_value=on_this_pc)
        patch.start()
        self.addCleanup(patch.stop)

    def saved(self) -> dict:
        return json.loads((self.folder / "desktop-settings.json").read_text(encoding="utf-8"))

    def test_off_until_turned_on_then_kept_on_this_computer_and_read_once_a_visit(self):
        self.here(True)
        self.assertFalse(offline())
        self.assertTrue(set_offline(True))
        self.assertTrue(offline())
        self.assertIs(self.saved()["offline"], True)
        st.session_state.clear()  # the next visit
        with mock.patch.object(desktop_settings, "setting", wraps=desktop_settings.setting) as read:
            self.assertTrue(offline())
            self.assertTrue(offline())
        self.assertEqual(read.call_count, 1)
        set_offline(False)
        self.assertIs(self.saved()["offline"], False)

    def test_someone_on_another_computer_has_it_for_the_visit(self):
        self.here(False)
        self.assertFalse(set_offline(True))
        self.assertTrue(offline())
        self.assertFalse((self.folder / "desktop-settings.json").exists())  # nothing written on the owner's PC
        desktop_settings.save_setting(self.folder, "offline", True)  # the owner's
        st.session_state.clear()
        self.assertFalse(offline())  # never the owner's

    def test_pictures_on_the_internet_are_left_out_offline(self):
        self.here(False)
        online, saved_here = ("https://images.leagueos.gg/logo.png", "http://example.com/a.png"), \
            ("data:image/png;base64,AAAA", "", "logo.png")
        for url in online + saved_here:
            self.assertEqual(remote(url), url)
        set_offline(True)
        self.assertEqual([remote(url) for url in online], ["", ""])
        self.assertEqual([remote(url) for url in saved_here], list(saved_here))

    def test_the_update_check_is_not_even_asked(self):
        self.here(False)
        set_offline(True)
        with mock.patch.object(updates, "releases") as asked:
            self.assertEqual(updates.available(), (None, None))
        asked.assert_not_called()


class TestWhatGoesOnline(unittest.TestCase):

    def test_each_says_where_when_and_what_goes_with_it(self):
        for found in CONNECTIONS:
            with self.subTest(found.what):
                self.assertTrue(all((found.what, found.where, found.when, found.sends)))
        self.assertTrue(NEVER_SENT)
        self.assertIn("Privacy & offline", OFFLINE_NOTE.format("It can be sent"))

    def test_every_module_that_goes_online_is_known(self):
        """A new connection is listed in CONNECTIONS (the Privacy page shows it), and stopped in offline mode."""
        online = re.compile(r"urlopen|HTTPS?Connection|requests\.(?:get|post)|socket\.")
        found = {p.stem for p in SCRIPTS.glob("*.py")
                 if not p.name.startswith("test_") and online.search(p.read_text(encoding="utf-8"))}
        self.assertEqual(found, {"app_info", "events", "necc_data", "rosters"})

    def test_the_web_fonts_are_left_out_offline(self):
        with mock.patch.object(st, "markdown") as shown:
            render_styles("x", fonts=False)
            render_styles("x")
        without, with_fonts = (call.args[0] for call in shown.call_args_list)
        self.assertNotIn("fonts.googleapis", without)
        self.assertIn("fonts.googleapis", with_fonts)
        self.assertTrue(without.endswith("x</style>"))  # the display settings still last
        self.assertNotIn("fonts.googleapis", replay_view.page([], fonts=False))
        self.assertIn("fonts.googleapis", replay_view.page([]))


if __name__ == "__main__":
    unittest.main()
