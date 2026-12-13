"""Tests for spreadsheet.py: the Excel workbooks every table can be saved as."""

from __future__ import annotations

import io
import math
import re
import unittest
import zipfile
import xml.etree.ElementTree as ET

from spreadsheet import MAX_TEXT, column, sheet_names, workbook

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def read(book: bytes) -> dict[str, list[list]]:
    """A workbook as {sheet name: rows of values}, the way a spreadsheet would read it: numbers as numbers,
    true/false as bools, text as text, and None for an empty cell."""
    with zipfile.ZipFile(io.BytesIO(book)) as z:
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        targets = {r.get("Id"): r.get("Target") for r in rels}
        out = {}
        for sheet in ET.fromstring(z.read("xl/workbook.xml")).iterfind("m:sheets/m:sheet", NS):
            rows = []
            for row in ET.fromstring(z.read("xl/" + targets[sheet.get(REL)])).iterfind("m:sheetData/m:row", NS):
                cells = {}
                for c in row.iterfind("m:c", NS):
                    index = sum((ord(ch) - 64) * 26 ** i for i, ch in enumerate(reversed(re.sub(r"\d", "", c.get("r")))))
                    kind = c.get("t")
                    if kind == "inlineStr":
                        cells[index] = c.find("m:is/m:t", NS).text or ""
                    elif kind == "b":
                        cells[index] = c.find("m:v", NS).text == "1"
                    else:
                        value = float(c.find("m:v", NS).text)
                        cells[index] = int(value) if value.is_integer() and "." not in c.find("m:v", NS).text else value
                rows.append([cells.get(i) for i in range(1, max(cells, default=0) + 1)])
            out[sheet.get("name")] = rows
    return out


class TestWorkbook(unittest.TestCase):
    def test_values_keep_their_kind(self):
        rows = [{"Player": "Ace", "K": 12, "K/D": 1.5, "Won": True, "Note": None},
                {"Player": "Bee", "K": -3, "K/D": float("nan"), "Won": False, "Note": "  spaced  "}]
        self.assertEqual(read(workbook({"Players": rows})), {"Players": [
            ["Player", "K", "K/D", "Won", "Note"],
            ["Ace", 12, 1.5, True],
            ["Bee", -3, None, False, "  spaced  "],  # no number is an empty cell; spaces are kept
        ]})

    def test_numpy_numbers_are_numbers(self):
        import numpy as np

        [_, row] = read(workbook({"S": [{"a": np.int64(7), "b": np.float64(0.25), "c": np.float32(math.inf)}]}))["S"]
        self.assertEqual(row, [7, 0.25])  # infinity, like NaN, is no number

    def test_dates_are_dates(self):
        from datetime import date, datetime

        book = workbook({"S": [{"Played": datetime(2026, 10, 9, 20, 15), "Day": date(1900, 3, 1)}]})
        with zipfile.ZipFile(io.BytesIO(book)) as z:
            cells = ET.fromstring(z.read("xl/worksheets/sheet1.xml")).findall("m:sheetData/m:row/m:c", NS)[2:]
        # days since 30 December 1899, with a date's number format (style 2: date and time, 3: date)
        self.assertEqual([(c.get("s"), c.find("m:v", NS).text) for c in cells], [("2", "46304.84375"), ("3", "61")])

    def test_text_that_looks_like_a_formula_is_only_text(self):
        evil = ['=HYPERLINK("http://example.com","click")', "+cmd|' /C calc'!A0", "@SUM(A1)"]
        book = workbook({"S": [{"Player": name} for name in evil]})
        with zipfile.ZipFile(io.BytesIO(book)) as z:
            self.assertNotIn(b"<f>", z.read("xl/worksheets/sheet1.xml"))  # no cell holds a formula
        self.assertEqual([r[0] for r in read(book)["S"][1:]], evil)

    def test_any_text_is_safe_xml(self):
        text = '<b>"Tom" & Jerry</b>\x01\x1f￾ end'
        [_, [cell]] = read(workbook({"S": [{"x": text}]}))["S"]
        self.assertEqual(cell, '<b>"Tom" & Jerry</b> end')  # characters XML can't hold are dropped

    def test_long_text_is_cut_to_what_a_cell_holds(self):
        [_, [cell]] = read(workbook({"S": [{"x": "a" * (MAX_TEXT + 10)}]}))["S"]
        self.assertEqual(len(cell), MAX_TEXT)

    def test_columns_come_from_every_row_in_order(self):
        rows = [{"a": 1}, {"b": 2, "a": 3}, {"c": 4}]
        self.assertEqual(read(workbook({"S": rows}))["S"], [["a", "b", "c"], [1], [3, 2], [None, None, 4]])

    def test_sheets_in_order_and_one_when_none(self):
        self.assertEqual(list(read(workbook({"One": [{"a": 1}], "Two": [], "Three": [{"b": 2}]}))),
                         ["One", "Two", "Three"])
        self.assertEqual(read(workbook({})), {"Sheet": []})

    def test_header_frozen_and_filtered(self):
        with zipfile.ZipFile(io.BytesIO(workbook({"S": [{"a": 1, "b": 2}, {"a": 3}]}))) as z:
            sheet = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
            names = z.namelist()
        self.assertEqual(sheet.find("m:sheetViews/m:sheetView/m:pane", NS).get("state"), "frozen")
        self.assertEqual(sheet.find("m:autoFilter", NS).get("ref"), "A1:B3")
        self.assertEqual(sheet.find("m:dimension", NS).get("ref"), "A1:B3")
        header, *rest = sheet.iterfind("m:sheetData/m:row", NS)
        self.assertEqual([c.get("s") for c in header], ["1", "1"])  # bold
        self.assertEqual({c.get("s") for row in rest for c in row}, {None})
        self.assertIn("[Content_Types].xml", names)


class TestNames(unittest.TestCase):
    def test_column_letters(self):
        self.assertEqual([column(i) for i in (0, 25, 26, 51, 701, 702)], ["A", "Z", "AA", "AZ", "ZZ", "AAA"])

    def test_sheet_names_excel_takes(self):
        self.assertEqual(sheet_names(["Map pool", "map POOL", "a/b:c*d?", "", "History", "x" * 40, "x" * 40]),
                         ["Map pool", "map POOL (2)", "a b c d", "Sheet", "Match history", "x" * 31,
                          "x" * 27 + " (2)"])


if __name__ == "__main__":
    unittest.main()
