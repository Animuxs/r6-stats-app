"""The map and team names read from the start of a round file (replay_header.py)."""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

import replay_header
from parser import _MATCH_TYPES, _display_map_name

ROOT = Path(__file__).resolve().parent.parent
REPLAYS = ROOT / "dissect" / "test" / "data" / "replays" / "valid"


def field(*texts: str) -> bytes:
    return b"".join(len(t.encode()).to_bytes(8, "little") + t.encode() for t in texts)


def round_file(**props: str) -> bytes:
    return b"dissect\0\0\0\0" + b"".join(field(k, v) for k, v in props.items()) + b"\x28\xb5\x2f\xfd" + b"\0" * 50


class TestReplayHeader(unittest.TestCase):
    def read(self, data: bytes) -> dict:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "round.rec"
            path.write_bytes(data)
            return replay_header.read(str(path))

    def test_maps_are_the_parsers(self):
        """A map added to dissect/header.go is added here too."""
        source = (ROOT / "dissect" / "header.go").read_text(encoding="utf-8")
        ids = {int(n): _display_map_name(name) for name, n in re.findall(r"^\t(\w+)\s+Map = (\d+)", source, re.M)}
        self.assertEqual(ids, replay_header.MAPS)

    def test_match_types_are_the_parsers(self):
        """Named as a match read by the parser is (stats_db's matches.match_type), so the Replays pages' buttons
        put a match not added yet with the added ones of its kind."""
        source = (ROOT / "dissect" / "header.go").read_text(encoding="utf-8")
        ids = {int(n): _MATCH_TYPES[name] for name, n in re.findall(r"^\t(\w+)\s+MatchType = (\d+)", source, re.M)}
        self.assertEqual(ids, replay_header.MATCH_TYPES)

    def test_reads_the_map_teams_and_match_type(self):
        found = self.read(round_file(worldid="409325881472", teamname0="Lakeside", teamname1="Équipe 2", matchtype="2"))
        self.assertEqual(found, {"map": "Villa", "teams": ["Lakeside", "Équipe 2"], "match_type": "Ranked"})
        real = replay_header.read(str(REPLAYS / "Y9S1" / "custom_1.rec"))
        self.assertEqual(real, {"map": "Chalet", "teams": ["JAY", "GOHLY"], "match_type": "Custom game"})

    def test_what_it_cannot_read(self):
        # a new map, and a kind of match newer than this version
        self.assertEqual(self.read(round_file(worldid="12", teamname0="A", matchtype="7")),
                         {"map": "", "teams": ["A", ""], "match_type": ""})
        self.assertEqual(self.read(b"dissect"), {"map": "", "teams": ["", ""], "match_type": ""})
        self.assertEqual(self.read(b"\x28\xb5\x2f\xfd older replay"), {})
        self.assertEqual(replay_header.read("no such file.rec"), {})


if __name__ == "__main__":
    unittest.main()
