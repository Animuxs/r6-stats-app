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

import app_info
import connections
import desktop_settings
import replay_view
import updates
from connections import CONNECTIONS, NEVER_SENT, OFFLINE_NOTE, offline, remote, set_offline
from presentation import FONT_CSS, FONT_FILES, font_css, render_styles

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

    def test_the_fonts_come_with_the_app(self):
        """Every font a page uses is one of the app's own files, with its license, so no page loads one from another
        site, online or offline; and every file there is used."""
        fonts = SCRIPTS / "static" / "fonts"
        urls = re.findall(r"url\('([^']+)'\)", FONT_CSS)
        self.assertTrue(urls)
        self.assertEqual(sorted(url.removeprefix("app/static/fonts/") for url in urls),
                         sorted(path.name for path in fonts.glob("*.woff2")))
        for path in fonts.glob("*.woff2"):
            self.assertEqual(path.read_bytes()[:4], b"wOF2", path.name)
        for family in FONT_FILES:
            self.assertIn("SIL Open Font License", (fonts / f"OFL-{family.replace(' ', '')}.txt").read_text(
                encoding="utf-8"), family)
        with mock.patch.object(st, "markdown") as shown:
            render_styles("x")
        css, viewer = shown.call_args.args[0], replay_view.page([])
        self.assertTrue(css.startswith("<style>" + FONT_CSS) and css.endswith("x</style>"))  # display settings last
        self.assertIn(FONT_CSS, viewer)
        self.assertNotRegex(css + viewer, r"@import|fonts\.g(oogleapis|static)\.com")

    def test_the_web_client_uses_the_apps_own_fonts(self):
        """The React client's font rules are the app's, read from the same files, so it loads no font from another
        site either."""
        web = SCRIPTS.parent / "web" / "src"
        rules = (web / "fonts.css").read_text(encoding="utf-8").split("*/\n", 1)[1]
        self.assertEqual(rules, font_css(lambda name: f"../../scripts/static/fonts/{name}"))
        self.assertIn('import "./fonts.css";', (web / "main.tsx").read_text(encoding="utf-8"))
        for path in web.rglob("*"):
            if path.suffix in {".css", ".ts", ".tsx", ".html"}:
                self.assertNotRegex(path.read_text(encoding="utf-8"), r"fonts\.g(oogleapis|static)\.com", path.name)
        self.assertNotRegex((SCRIPTS.parent / "web" / "index.html").read_text(encoding="utf-8"),
                            r"fonts\.g(oogleapis|static)\.com")

    def test_every_way_the_app_starts_serves_its_fonts(self):
        """Streamlit serves static/ (the fonts) only when it's told to: the Windows app, `python app.py`, and
        `streamlit run` (or the hosted site) with config.toml, each tell it; and the Windows app bundles them."""
        root, on = SCRIPTS.parent, "enableStaticServing"
        self.assertIn(f"--server.{on}=true", app_info.local_server_options({}))
        self.assertIn(f'"--server.{on}=true"', (root / "desktop" / "launcher.py").read_text(encoding="utf-8"))
        self.assertRegex((root / ".streamlit" / "config.toml").read_text(encoding="utf-8"),
                         rf"(?ms)^\[server\]$(?:(?!^\[).)*^{on} = true$")
        spec = (root / "desktop" / "R6MatchStats.spec").read_text(encoding="utf-8")
        self.assertIn('(ROOT / "scripts" / "static" / "fonts").iterdir()', spec)
        self.assertIn('"scripts/static/fonts"', spec)


if __name__ == "__main__":
    unittest.main()
