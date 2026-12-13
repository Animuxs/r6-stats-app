"""Tests for table_export.py: copies for a sheet or a chat, and the Export menu on every table."""

from __future__ import annotations

import unittest

from streamlit.testing.v1 import AppTest

from metrics_engine import DISCORD_LIMIT
from table_text import as_json, chat_message, csv_files, file_name, text_table, tsv

ROWS = [{"Player": "Ace", "K": 12, "K/D": 1.5, "Note": "first\tline\nsecond"},
        {"Player": "=EVIL()", "K": -3, "K/D": None, "Note": ""}]


class TestCopies(unittest.TestCase):
    def test_tsv_puts_each_value_in_its_own_cell(self):
        self.assertEqual(tsv(ROWS).split("\n"), ["Player\tK\tK/D\tNote",
                                                  "Ace\t12\t1.5\tfirst line second",
                                                  "'=EVIL()\t-3\t\t"])

    def test_tsv_keeps_numbers_in_full(self):
        self.assertEqual(tsv([{"x": 2 / 3}]).split("\n")[1], repr(2 / 3))

    def test_text_table_lines_up_numbers_on_the_right(self):
        text, shown = text_table([{"Player": "Ace", "K/D": 1.5}, {"Player": "Bumblebee", "K/D": 10.25}])
        self.assertEqual(shown, 2)
        self.assertEqual(text.split("\n"), ["```", "Player       K/D", "---------  -----",
                                            "Ace          1.5", "Bumblebee  10.25", "```"])

    def test_a_name_cant_break_the_text_table(self):
        text, shown = text_table([{"Player": "```@everyone\nhi", "K/D": 1.0}])
        self.assertEqual(text.split("\n"), ["```", "Player           K/D", "---------------  ---",
                                            "'''@everyone hi    1", "```"])

    def test_text_table_fits_one_message(self):
        rows = [{"Player": f"Player number {i}", "Kills": i} for i in range(500)]
        text, shown = text_table(rows)
        self.assertLessEqual(len(text), DISCORD_LIMIT)
        self.assertLess(shown, 500)
        self.assertEqual(text.count("\n"), shown + 3)  # the fences, the header and its rule
        self.assertEqual(text_table(rows[:shown], DISCORD_LIMIT)[1], shown)
        self.assertLess(text_table(rows, DISCORD_LIMIT - len(text.split("\n")[-2]) - 1)[1], shown)  # as many as fit

    def test_a_chat_message_of_words_and_tables(self):
        maps = [{"Map": "Bank", "Won": 2}, {"Map": "Clubhouse", "Won": 0}]
        self.assertEqual(chat_message("**Scouting**", {"Maps": maps, "None": []}),
                         "**Scouting**\n**Maps**\n" + text_table(maps)[0])

    def test_a_chat_message_pings_nobody(self):
        message = chat_message("**Scouting @everyone**", {"@here": [{"Player": "@everyone"}]})
        self.assertNotIn("@everyone**", message)
        self.assertIn("@\u200beveryone**\n**@\u200bhere**", message)
        self.assertIn("@everyone", message.split("```")[1])  # in a code block it pings nobody anyway

    def test_a_chat_message_fits_one_message(self):
        many = [{"Player": f"Player number {i}", "Kills": i} for i in range(300)]
        tables = {"Few": [{"Map": "Bank"}], "Many": many, "After": [{"Map": "Oregon"}]}
        for limit in (DISCORD_LIMIT, 300, 60, 10):
            with self.subTest(limit=limit):
                text = chat_message("Words", tables, limit)
                self.assertLessEqual(len(text), limit if limit > 10 else len("Words"))
                self.assertTrue(text.startswith("Words"))
                self.assertNotIn("Oregon", text)  # nothing after a table that's cut
        text = chat_message("Words", tables)
        shown = text.count("Player number ")
        self.assertTrue(text.endswith(f"…and {300 - shown:,} more rows"), text[-40:])

    def test_every_table_as_csv_files_or_json(self):
        import io
        import json
        import zipfile
        from datetime import datetime

        sheets = {"Player totals": ROWS, "Maps": [{"Map": "Bank", "When": datetime(2026, 10, 9, 20, 15)}]}
        with zipfile.ZipFile(io.BytesIO(csv_files(sheets))) as z:
            self.assertEqual(z.namelist(), ["Player_totals.csv", "Maps.csv"])
            self.assertEqual(z.read("Maps.csv").decode().splitlines(), ["Map,When", "Bank,2026-10-09 20:15:00"])
            self.assertIn("'=EVIL()", z.read("Player_totals.csv").decode())
        self.assertEqual(json.loads(as_json(sheets))["Maps"], [{"Map": "Bank", "When": "2026-10-09 20:15:00"}])

    def test_file_names_any_computer_takes(self):
        self.assertEqual(file_name("Team: Alpha/Beta  map pool"), "Team_Alpha_Beta_map_pool")
        self.assertEqual(file_name("???"), "r6_stats")


def _page():
    from table_export import export_menu

    export_menu([{"Player": "Ace", "K": 12}], "Test rows", key="t")
    export_menu(lambda: [{"Player": "Ace"}], "made", key="m")


class TestMenu(unittest.TestCase):
    def test_files_and_copies(self):
        at = AppTest.from_function(_page).run()
        self.assertFalse(at.exception)
        self.assertEqual([b.proto.label for b in at.get("download_button")],
                         ["Excel workbook (.xlsx)", "CSV"] * 2)
        # copies only for rows already made: one for a sheet, one for a chat
        self.assertEqual([c.value for c in at.code], ["Player\tK\nAce\t12", text_table([{"Player": "Ace", "K": 12}])[0]])


if __name__ == "__main__":
    unittest.main()
