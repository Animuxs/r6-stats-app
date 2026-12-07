"""Tests for display_settings.py and menu.py: the display settings, kept and turned into CSS, and the menu laid out
the way the person likes it. The page itself is tested in test_app.py (TestDisplayPage)."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import streamlit as st

import display_settings
import menu
from display_settings import TEXT_SIZES, Display
from tab import PAGES


class TestDisplay(unittest.TestCase):
    def test_the_usual_look_adds_nothing(self):
        self.assertEqual(Display().css(), "")
        self.assertEqual(Display().changed(), [])
        self.assertEqual(Display.clean(None), Display())

    def test_anything_unknown_is_the_usual_setting(self):
        odd = {"text": "Huge", "contrast": 3, "results": ["Green and red"], "motion": "no", "menu": "left",
               "start": "nowhere", "hidden": "players", "width": None}
        self.assertEqual(Display.clean(odd), Display())

    def test_pages_taken_out_of_the_menu(self):
        hidden = Display.clean({"hidden": ["players", "players", "nowhere", menu.START, "display", "export"]}).hidden
        self.assertEqual(hidden, ("players", "export"))  # known, once each, and never the ones always kept

    def test_each_setting_adds_its_own_css(self):
        cases = {"text": ("Largest", "font-size:22px"),
                 "results": ("Blue and orange", "--pos:#6cb4ee;--neg:#f0a35e"),
                 "contrast": ("High", "--pos:#a6efc0;--neg:#ffab96"),  # green and red, in brighter shades
                 "headings": ("Plain", "text-transform:none"),
                 "spacing": ("Roomy", "line-height:1.8"),
                 "motion": (False, "animation:none"),
                 "width": ("Centered", "max-width:1200px"),
                 "assistant": ("Bottom left", ".st-key-r6_assistant")}
        for setting, (value, css) in cases.items():
            with self.subTest(setting):
                display = Display.clean({setting: value})
                self.assertEqual(display.changed(), [setting])
                self.assertIn(css, display.css())
                for other, (_, other_css) in cases.items():
                    if other != setting and not (setting == "contrast" and other == "results"):
                        self.assertNotIn(other_css, display.css(), other)

    def test_high_contrast_with_the_colour_blind_colours(self):
        css = Display(contrast="High", results="Blue and orange").css()
        self.assertIn("--pos:#9fd0ff;--neg:#ffc285", css)
        self.assertIn("--dim:#e3ebf3", css)

    def test_kept_in_a_file(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        path = folder / "deeper" / display_settings.FILE
        self.assertEqual(Display.load(path), Display())  # none yet
        display = Display(text="Large", contrast="High", motion=False, menu="sidebar", start="history",
                          hidden=("heatmaps", "replay"))
        display.save(path)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["hidden"], ["heatmaps", "replay"])
        self.assertEqual(Display.load(path), display)
        path.write_text("{not json", encoding="utf-8")
        self.assertEqual(Display.load(path), Display())  # a damaged file is the usual look, never an error


class TestThisVisit(unittest.TestCase):
    """current(), apply() and adjust(): kept on this computer for someone using it, for the visit for anyone else."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        for patch in (mock.patch.object(st, "session_state", {}),
                      mock.patch.object(display_settings, "_path", return_value=self.folder / "display.json")):
            patch.start()
            self.addCleanup(patch.stop)

    def here(self, on_this_pc: bool):
        patch = mock.patch.object(display_settings, "saved_here", return_value=on_this_pc)
        patch.start()
        self.addCleanup(patch.stop)

    def test_saved_on_this_computer_and_read_once_a_visit(self):
        self.here(True)
        self.assertTrue(display_settings.apply(Display(text="Larger")))
        st.session_state.clear()  # the next visit
        with mock.patch.object(Display, "load", wraps=Display.load) as load:
            self.assertEqual(display_settings.current().text, "Larger")
            self.assertEqual(display_settings.current().text, "Larger")
        self.assertEqual(load.call_count, 1)

    def test_someone_on_another_computer_keeps_them_for_the_visit(self):
        Display(text="Larger").save(self.folder / "display.json")  # the owner's
        self.here(False)
        self.assertEqual(display_settings.current(), Display())  # never the owner's
        self.assertFalse(display_settings.apply(Display(contrast="High")))
        self.assertEqual(display_settings.current().contrast, "High")
        self.assertEqual(Display.load(self.folder / "display.json").text, "Larger")  # untouched

    def test_the_assistant_makes_the_text_a_step_bigger_or_smaller(self):
        self.here(False)
        sizes = list(TEXT_SIZES)
        for step, sizes_seen in ((1, sizes[2:] + sizes[-1:]), (-1, sizes[-2::-1] + sizes[:1])):
            with self.subTest(step=step):
                self.assertEqual([display_settings.adjust({"text": step}).text for _ in sizes_seen], sizes_seen)
        now = display_settings.adjust({"motion": False, "contrast": "High"})
        self.assertEqual((now.text, now.contrast, now.motion), ("Smaller", "High", False))  # the rest kept
        self.assertEqual(display_settings.update(menu="nowhere").menu, "top")  # cleaned


class TestMenu(unittest.TestCase):
    def setUp(self):
        # the pages handed to st.navigation, as plain values
        patches = (mock.patch.object(st, "Page", lambda page, **options: {"page": page, **options}),
                   mock.patch.object(st, "navigation", lambda pages, position: (pages, position)))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def pages(start=menu.START, hidden=(), position="top"):
        groups, position = menu.navigation(start, hidden, position)
        return {p["page"]: p for pages in groups.values() for p in pages}, position

    def test_every_page_once(self):
        names = [p.name for pages in menu.MENU.values() for p in pages]
        self.assertEqual(len(names), len(set(names)))
        self.assertLessEqual(set(names), set(PAGES))
        pages, position = self.pages()
        self.assertEqual(position, "top")
        self.assertEqual([p for p, options in pages.items() if options["default"]], ["report.py"])
        self.assertTrue(all(p["visibility"] == "visible" for p in pages.values()))

    def test_laid_out_the_way_they_like(self):
        pages, position = self.pages("history", ("players", "history", "dashboard", "display"), "sidebar")
        self.assertEqual(position, "sidebar")
        self.assertEqual([p for p, options in pages.items() if options["default"]], ["history.py"])
        # the start page, the Dashboard and this page stay in the menu
        self.assertEqual([p for p, options in pages.items() if options["visibility"] == "hidden"], ["players.py"])

    def test_an_unknown_start_or_place_is_the_usual_one(self):
        pages, position = self.pages("nowhere", (), "left")
        self.assertEqual(position, "top")
        self.assertTrue(pages["report.py"]["default"])


if __name__ == "__main__":
    unittest.main()
