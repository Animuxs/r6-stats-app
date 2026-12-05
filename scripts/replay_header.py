"""What a replay says about its match before it's read: the map, the two team names and the kind of match,
from the plain text a round file starts with. It takes a few KB of one file, so the match pickers can name
(and sort by match type) every match in a replay folder without running r6-dissect on it."""

from __future__ import annotations

from functools import lru_cache

HEADER_BYTES = 16384  # more than any replay's header: about 300 bytes a player
MAGIC = b"dissect"    # replays from before Y8S4 are compressed from the first byte: no plain header

# the map ids of dissect/header.go, with the names the app shows (test_replay_header.py compares them)
MAPS = {
    837214085: "Club House", 1378191338: "Kafe Dostoyevsky", 1460220617: "Kanal", 1767965020: "Yacht",
    2609218856: "Presidential Plane", 2609221242: "Consulate", 2697268122: "Bartlett U",
    42090092951: "Coastline", 53627213396: "Tower", 88107330328: "Villa", 126196841359: "Fortress",
    127951053400: "Hereford Base", 199824623654: "Theme Park", 231702797556: "Oregon", 237873412352: "House",
    259816839773: "Chalet", 276279025182: "Skyscraper", 305979357167: "Border", 329867321446: "Favela",
    355496559878: "Bank", 362605108559: "Outback", 365284490964: "Emerald Plains", 270063334510: "Stadium Bravo",
    378595635123: "Nighthaven Labs", 379218689149: "Consulate", 388073319671: "Lair", 405306299908: "Stadium2020",
    413779563590: "Bank", 407987100456: "Border", 407558616688: "Chalet", 407193663917: "Club House",
    413845419788: "Kafe Dostoyevsky", 417890697769: "Lair", 418119057546: "Nighthaven Labs",
    418126004176: "Consulate", 409325881472: "Villa", 423767322185: "Tower", 398899676157: "Fortress",
    436375283234: "Coastline",
}
# the match types of dissect/header.go, named as parser.py names them ("Standard" was Unranked's name until Y10S2)
MATCH_TYPES = {1: "Quick Match", 2: "Ranked", 3: "Custom game", 4: "Custom game", 8: "Unranked", 9: "Unranked"}


def _text(head: bytes, key: str) -> str:
    """The header's value of `key` ("" without one): every key and value is its length in 8 bytes, then its text."""
    name = key.encode()
    at = head.find(len(name).to_bytes(8, "little") + name)
    if at < 0:
        return ""
    at += 8 + len(name)
    size = int.from_bytes(head[at:at + 8], "little")
    return head[at + 8:at + 8 + min(size, 64)].decode("utf-8", "replace").strip()


def _named(head: bytes, key: str, names: dict[int, str]) -> str:
    """The name of the header's number for `key`: "" without one, or for a number it doesn't know (a new map)."""
    number = _text(head, key)
    return names.get(int(number), "") if number.isascii() and number.isdigit() else ""


@lru_cache(maxsize=4096)  # a round file's header never changes
def read(path: str) -> dict:
    """{"map": name or "", "teams": [name, name], "match_type": "Ranked", "Custom game"... or ""} of one round
    file; {} when it has no plain header."""
    try:
        with open(path, "rb") as f:
            head = f.read(HEADER_BYTES)
    except OSError:
        return {}
    if not head.startswith(MAGIC):
        return {}
    return {"map": _named(head, "worldid", MAPS), "teams": [_text(head, "teamname0"), _text(head, "teamname1")],
            "match_type": _named(head, "matchtype", MATCH_TYPES)}
