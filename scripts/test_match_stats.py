"""Tests for match_stats.py, the command-line tool. Run from the repo root:
python -m unittest discover -s scripts"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import match_stats
from sample_data import SAMPLE_MATCH


RECS = ["m1/Match-1-R01.rec", "m2/Match-2-R01.rec"]


def run_cli(*args: str, recs=RECS, parsed=None, errors: io.StringIO | None = None) -> tuple[int, str]:
    """Run match_stats on two matches that are both the demo match (no r6-dissect needed);
    returns the exit code and what it printed. `recs` and `parsed` stand in for what
    collect_rec_files and parse_match return or raise."""
    out = io.StringIO()
    collect = {"side_effect": recs} if isinstance(recs, Exception) else {"return_value": recs}
    parse = {"side_effect": parsed} if parsed is not None else {"return_value": (SAMPLE_MATCH, {}, [])}
    with mock.patch.object(match_stats, "collect_rec_files", **collect), \
            mock.patch.object(match_stats, "parse_match", **parse), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(errors or io.StringIO()):
        code = match_stats.main(["replays", *args])
    return code, out.getvalue()


class TestCommandLine(unittest.TestCase):
    def test_writes_csv_json_and_txt(self):
        with tempfile.TemporaryDirectory() as td:
            files = {ext: Path(td) / f"stats.{ext}" for ext in ("csv", "json", "txt")}
            code, printed = run_cli(*(arg for ext, path in files.items() for arg in (f"--{ext}", str(path))))
            self.assertEqual(code, 0)

            text = files["txt"].read_text(encoding="utf-8")
            self.assertEqual(text, printed.lstrip("\n"))  # the scoreboards, as printed
            self.assertEqual(text.count("=== Match-"), 2)
            for player in SAMPLE_MATCH["players"]:
                self.assertIn(player["name"], text)

            self.assertEqual([m["match"] for m in json.loads(files["json"].read_text(encoding="utf-8"))],
                             ["Match-1", "Match-2"])
            rows = list(csv.DictReader(io.StringIO(files["csv"].read_text(encoding="utf-8"))))
            self.assertEqual(len(rows), 2 * len(SAMPLE_MATCH["players"]))
            self.assertEqual(list(rows[0])[:3], ["Match", "Team Name", "Player"])

    def test_writes_only_the_files_asked_for(self):
        with tempfile.TemporaryDirectory() as td:
            txt = Path(td) / "scores.txt"
            code, _ = run_cli("--txt", str(txt))
            self.assertEqual(code, 0)
            self.assertEqual([p.name for p in Path(td).iterdir()], ["scores.txt"])


class TestWhatGoesWrong(unittest.TestCase):
    """Each problem is said on stderr, and the exit code is 1 only when no scoreboard came out."""

    def test_a_source_it_cant_read(self):
        errors = io.StringIO()
        code, printed = run_cli(recs=match_stats.ReplayParseError("not a zip"), errors=errors)
        self.assertEqual((code, printed), (1, ""))
        self.assertEqual(errors.getvalue(), "error: not a zip\n")

    def test_no_replays_in_it(self):
        errors = io.StringIO()
        self.assertEqual(run_cli(recs=[], errors=errors), (1, ""))
        self.assertEqual(errors.getvalue(), "error: no Siege replay files found\n")

    def test_one_match_that_wont_parse_leaves_the_other(self):
        errors = io.StringIO()
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "stats.json"

            def parsed(recs):  # matches parse on several threads, so in no set order
                if "m1/" in recs[0]:
                    raise match_stats.ReplayParseError("round 3 is cut short")
                return SAMPLE_MATCH, {}, ["no score in round 2"]
            code, printed = run_cli("--json", str(out), parsed=parsed, errors=errors)
            self.assertEqual(code, 0)
            self.assertEqual([m["match"] for m in json.loads(out.read_text(encoding="utf-8"))], ["Match-2"])
        self.assertEqual(printed.count("=== Match-"), 1)
        self.assertEqual(errors.getvalue().splitlines(), ["error: Match-1: round 3 is cut short",
                                                          "warning: Match-2: no score in round 2"])

    def test_no_match_that_parses_is_a_failure_and_writes_no_scoreboards(self):
        with tempfile.TemporaryDirectory() as td:
            txt, csv_file = Path(td) / "scores.txt", Path(td) / "stats.csv"
            code, printed = run_cli("--txt", str(txt), "--csv", str(csv_file),
                                    parsed=match_stats.ReplayParseError("unreadable"))
            self.assertEqual((code, printed), (1, ""))
            self.assertEqual(list(Path(td).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
