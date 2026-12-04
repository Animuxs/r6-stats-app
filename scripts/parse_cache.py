"""Parsed replays kept on disk, so a match is read from its replay files once per PC instead of
once per session: opening the app again, or Team Analytics looking through the whole replay
folder, loads each match in about a millisecond instead of running r6-dissect (most of a second).

A match is stored under a key made of its .rec files (path, size and modified time) and of the
parser itself (this app's parser.py and the r6-dissect program), so a replay that changes, or a
new version of the app, reads it again. Entries are gzipped JSON, never pickle: a file planted in
the folder can't run code. The least recently used are deleted past MAX_ENTRIES.

Where every player was in each round (the replay viewer's positions, about 200 KB a round) is kept
the same way in a folder of its own, read only when the Replays pages ask for it."""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import os
import tempfile
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable

import parser as replay_parser
from stats_db import default_path

FOLDER_NAME = "parsed-replays"
POSITIONS_FOLDER = "parsed-positions"
FORMAT = 1           # change when what's stored changes
MAX_ENTRIES = 2000   # matches kept, about 6 KB each
MAX_POSITIONS = 150  # matches' positions kept, about 700 KB each
LEFTOVER_AGE = 600   # seconds after which a .tmp file is an interrupted save, not one being written


def folder() -> Path:
    """Where the parsed matches are kept: next to the stats database on this PC."""
    return default_path().parent / FOLDER_NAME


def positions_folder() -> Path:
    """Where the matches' positions are kept, next to the parsed matches."""
    return default_path().parent / POSITIONS_FOLDER


@lru_cache(maxsize=1)
def parser_fingerprint() -> str:
    """Changes with the parser: this app's parser.py and the r6-dissect program it runs."""
    h = hashlib.sha256(f"format {FORMAT}".encode())
    with contextlib.suppress(OSError):
        h.update(Path(replay_parser.__file__).read_bytes())
    binary = replay_parser.R6_DISSECT_BIN
    if binary:
        with contextlib.suppress(OSError):
            stat = Path(binary).stat()
            h.update(f"{stat.st_size}:{stat.st_mtime_ns}".encode())
    return h.hexdigest()


def key(rec_paths: Iterable[str]) -> str | None:
    """The match's cache key, or None when one of its files can't be looked at (then it isn't cached)."""
    h = hashlib.sha256(parser_fingerprint().encode())
    paths = sorted(str(Path(p).resolve()) for p in rec_paths)
    if not paths:
        return None
    for p in paths:
        try:
            stat = os.stat(p)
        except OSError:
            return None
        h.update(f"{p}\0{stat.st_size}\0{stat.st_mtime_ns}\n".encode())
    return h.hexdigest()


def kept(rec_paths: Iterable[str], where: Path | None = None) -> bool:
    """Whether these files' entry is kept, without reading it."""
    k = key(rec_paths)
    return k is not None and ((where or folder()) / f"{k}.json.gz").is_file()


def load(rec_paths: Iterable[str], where: Path | None = None) -> tuple[dict, dict, list[str]] | None:
    """The match parsed earlier from these files, or None if it isn't kept (or the entry is damaged)."""
    k = key(rec_paths)
    if k is None:
        return None
    path = (where or folder()) / f"{k}.json.gz"
    try:
        stored = json.loads(gzip.decompress(path.read_bytes()))
        match, raw, warnings = stored["match"], stored["raw"], stored["warnings"]
    except (OSError, ValueError, KeyError, TypeError, EOFError):
        return None
    with contextlib.suppress(OSError):
        os.utime(path)  # recently used: kept when older ones are deleted
    return match, raw, list(warnings)


def save(rec_paths: Iterable[str], result: tuple[dict, dict, list[str]], where: Path | None = None,
         keep: int = MAX_ENTRIES) -> None:
    """Keep a parsed match. Never fails the caller: a match that can't be kept is just parsed again."""
    k = key(rec_paths)
    if k is None:
        return
    target = where or folder()
    try:
        target.mkdir(parents=True, exist_ok=True)
        data = gzip.compress(json.dumps({"match": result[0], "raw": result[1], "warnings": list(result[2])}).encode())
        fd, tmp = tempfile.mkstemp(dir=target, suffix=".tmp")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, target / f"{k}.json.gz")  # whole or not at all, even if the app closes mid-write
    except (OSError, TypeError, ValueError):
        with contextlib.suppress(OSError, UnboundLocalError):
            os.remove(tmp)
        return
    prune(target, keep)


def prune(where: Path | None = None, keep: int = MAX_ENTRIES) -> int:
    """Delete the least recently used entries past `keep`, and leftovers of interrupted saves; how many went.
    A save still being written (on another thread: matches are read a few at once) is left alone."""
    target = where or folder()
    try:
        entries = sorted(target.glob("*.json.gz"), key=lambda p: p.stat().st_mtime, reverse=True)
        abandoned = time.time() - LEFTOVER_AGE
        leftovers = [p for p in target.glob("*.tmp") if p.stat().st_mtime < abandoned]
    except OSError:
        return 0
    gone = 0
    for path in entries[keep:] + leftovers:
        with contextlib.suppress(OSError):
            path.unlink()
            gone += 1
    return gone


def parse(rec_paths: list[str], parse_match: Callable[[list[str]], Any] = replay_parser.parse_match,
          where: Path | None = None, read_both: Callable[[list[str]], Any] | None = None) -> tuple[dict, dict, list[str]]:
    """parse_match, from the cache when this match was read before. Errors aren't kept: a replay that
    couldn't be read is tried again next time (the game may still have been writing it).

    `read_both` (parser.parse_match_and_positions): a match that has to be read is read with its
    positions in the same r6-dissect run, and both are kept (see parse_and_positions), unless its
    positions are kept already or can't be."""
    found = load(rec_paths, where)
    if found is not None:
        return found
    if read_both is not None and key(rec_paths) is not None and not kept(rec_paths, positions_folder()):
        return parse_and_positions(rec_paths, read_both, where)[0]
    result = parse_match(rec_paths)
    save(rec_paths, result, where)
    return result


def positions(rec_paths: list[str], parse_positions: Callable[[list[str]], Any] = replay_parser.parse_positions,
              where: Path | None = None) -> tuple[dict, list[str]]:
    """parse_positions (where every player was, for the replay viewer), from the cache when this
    match's positions were read before."""
    target = where or positions_folder()
    found = load(rec_paths, target)
    if found is not None:
        return found[1], found[2]
    data, warnings = parse_positions(rec_paths)
    save(rec_paths, ({}, data, warnings), target, keep=MAX_POSITIONS)
    return data, warnings


def parse_and_positions(rec_paths: list[str],
                        read: Callable[[list[str]], Any] = replay_parser.parse_match_and_positions,
                        where: Path | None = None, positions_where: Path | None = None):
    """parser.parse_match_and_positions, keeping both: the match and where everyone was from one
    r6-dissect run. -> (parse_match's result, parse_positions' result or why positions couldn't be read)."""
    result, found = read(rec_paths)
    save(rec_paths, result, where)
    if not isinstance(found, replay_parser.ReplayParseError):
        save(rec_paths, ({}, found[0], found[1]), positions_where or positions_folder(), keep=MAX_POSITIONS)
    return result, found
