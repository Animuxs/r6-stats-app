"""
library_sync.py
===============
One collection of matches on every PC you use the app on, with no account to make and no server of ours.

Your library is everything in your stats that's yours to keep (StatsDB.library()): the matches you confirmed,
with the players you picked in them, what you wrote about them and said they were, the teams you built,
everyone's goals and the names you said are one player. Each comes with when it last changed, and what was
removed and when, so merging one PC's library into another's (StatsDB.merge_library) keeps the newest of each,
never counts a match twice, never brings back what was removed, and is safe to repeat in any order.

A sync folder is any folder your PCs can all reach: one in OneDrive, Google Drive, Dropbox or iCloud (with
whatever email or account you have there), a network share, or a USB stick. Each PC writes its library there
as a file of its own (so two PCs never write the same file), and merges everyone else's. The app only reads
and writes that folder: your cloud drive's own app is what carries it between PCs, under your own account.
Share the folder with your teammates and everyone's matches land in one library.

A library file can also be saved and merged by hand (Sync & devices): to email it to yourself, say.

Every library file is encrypted (library_crypto.py), so the cloud drive's company, anyone who finds the folder or a
copy of a file, and the developers can't read a thing in it. A sync folder has a sync passphrase, chosen on the first
PC and typed once on each PC that joins; a file saved by hand has a passphrase of its own.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import platform
import re
import secrets
import sqlite3
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from file_guard import json_value
from library_crypto import (KEY_NAME, BadLibrary, key_id, lock_key, locked_key_id, new_key, seal,
                            unlock_key, unseal)
from stats_db import (MATCH_TABLES, MAX_NOTE, MAX_TYPE, SYNCED, BadNote, StatsDB, clean_vod, default_path,
                      sync_time)

FORMAT, VERSION = "r6-match-library", 1
SUFFIX = ".r6library"
FOLDER_NAME = "R6 Match Stats library"  # made in the folder picked, so the app's files keep to themselves
MAX_BYTES = 200 * 1024 * 1024  # a library unpacked: many times what thousands of matches take
_MAX_TEXT = 1000  # characters in any one value of a match's rows (a replay folder's path is the longest)
_NEEDED = {"matches": {"match_id", "rounds"}, "match_players": {"match_id", "player_key", "player"},
           "round_players": {"match_id"}, "team_rounds": {"match_id"}}
_NOT_ONE = "That isn't a library file from R6 Match Stats."


def write(library: dict[str, Any], device: str = "", name: str = "", *, key: bytes | None = None,
          passphrase: str | None = None) -> bytes:
    """A library (StatsDB.library()) as a file's bytes: JSON with the PC that wrote it, compressed, then encrypted
    with a sync folder's `key` or else `passphrase` (one is needed: a library never leaves the PC readable)."""
    body = {"format": FORMAT, "version": VERSION, "device": device, "name": name, "written": sync_time(), **library}
    packed = gzip.compress(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), mtime=0)
    return seal(packed, key=key, passphrase=passphrase)


def read(data: bytes, *, key: bytes | None = None, passphrase: str | None = None) -> dict[str, Any]:
    """A library file's contents, decrypted with a sync folder's `key` or `passphrase`, and checked: everything
    merging goes by is there and of its kind, so a damaged or made-up file is turned down whole (BadLibrary), never
    half merged."""
    packed = unseal(data, key=key, passphrase=passphrase)
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(packed)) as file:
            raw = file.read(MAX_BYTES + 1)  # never more than that unpacked, however small the file
    except (OSError, EOFError):  # opened, so it's whole: what was encrypted wasn't a library
        raise BadLibrary(_NOT_ONE) from None
    if len(raw) > MAX_BYTES:
        raise BadLibrary("That library file is too big to be one.")
    try:
        body = json_value(raw)
    except ValueError:
        raise BadLibrary(_NOT_ONE) from None
    if not isinstance(body, dict) or body.get("format") != FORMAT or not isinstance(body.get("version"), int):
        raise BadLibrary(_NOT_ONE)
    if body["version"] > VERSION:
        raise BadLibrary("That library file is from a newer version of the app: update this one to merge it.")
    try:
        return _checked(body)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, BadNote) as problem:
        raise BadLibrary(f"That library file is damaged, so nothing was merged from it. ({problem})") from None


def _text(value: Any, longest: int, what: str) -> str:
    if not isinstance(value, str) or len(value) > longest:
        raise ValueError(f"a bad {what}")
    return value


def _checked(body: dict[str, Any]) -> dict[str, Any]:
    """`body` as merge_library takes it; raises on anything missing or of the wrong kind."""
    columns = {}
    for table in MATCH_TABLES:
        names = body["columns"][table]
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names) or not _NEEDED[table] <= {*names}:
            raise ValueError(f"the columns of {table}")
        columns[table] = names
    library: dict[str, Any] = {"columns": columns}
    for what in ("device", "name", "written"):
        library[what] = _text(body.get(what, ""), 100, what)
    for kind, fields in SYNCED.items():
        entries = body.get(kind, {})
        if not isinstance(entries, dict):
            raise ValueError(kind)
        library[kind] = {}
        for key, entry in entries.items():
            _text(key, 300, kind)
            if not isinstance(entry, dict) or not isinstance(entry.get("removed"), bool):
                raise ValueError(kind)
            checked = {"stamp": _text(entry.get("stamp"), 40, "stamp"), "removed": entry["removed"]}
            if not checked["removed"]:
                checked |= _value(kind, key, entry, columns if kind == "match" else fields)
            library[kind][key] = checked
    return library


def _value(kind: str, key: str, entry: dict[str, Any], shape: Any) -> dict[str, Any]:
    """The fields of one record that's here (not removed) of `kind`: a match's rows, laid out as `shape`'s columns,
    or the other kinds' fields, `shape` naming them."""
    if kind == "match":
        rows = {}
        for table, names in shape.items():
            rows[table] = entry.get(table, [])
            for row in rows[table]:
                if (not isinstance(row, list) or len(row) != len(names)
                        or not all(c is None or isinstance(c, (int, float)) or isinstance(c, str) and len(c) <= _MAX_TEXT
                                   for c in row)):
                    raise ValueError(f"a row of {table}")
        if len(rows["matches"]) != 1 or not isinstance(rows["matches"][0][shape["matches"].index("rounds")], int):
            raise ValueError(f"match {key}")
        return rows
    if kind == "note":
        return {"note": _text(entry["note"], MAX_NOTE, "note"), "vod": clean_vod(_text(entry["vod"], 600, "link"))}
    if kind == "type":
        return {f: _text(entry[f], MAX_TYPE, "match type") for f in shape}
    if kind == "team":
        players = entry["players"]
        if not isinstance(players, list) or len(players) > 50:
            raise ValueError("a team")
        return {"team": _text(entry["team"], 100, "team").strip() or key,
                "players": [_text(p, 100, "player").strip() for p in players if str(p).strip()]}
    if kind == "link":  # two names, casefolded and in order, as its key has them
        names = entry["names"]
        if not isinstance(names, list) or len(names) != 2 or "\n".join(_text(n, 100, "player") for n in names) != key \
                or sorted({n.strip().casefold() for n in names if n.strip()}) != names:
            raise ValueError("a player link")
        return {"names": names}
    goals = entry["goals"]
    if not isinstance(goals, dict) or not all(isinstance(k, str) and len(k) <= 100 and isinstance(v, (int, float))
                                              and not isinstance(v, bool) for k, v in goals.items()):
        raise ValueError("goals")
    return {"goals": {k: float(v) for k, v in goals.items()}}


@dataclass
class Synced:
    """What a sync did: how many of each kind changed here (StatsDB.merge_library's counts, all files'), the PCs
    whose libraries were merged, whether this PC's own file was written, and the files that couldn't be read."""
    changed: Counter = field(default_factory=Counter)
    merged: list[str] = field(default_factory=list)
    wrote: bool = False
    problems: list[str] = field(default_factory=list)

    def merge(self, db: StatsDB, library: dict[str, Any], name: str) -> None:
        self.changed.update(db.merge_library(library))
        self.merged.append(name)

    def summary(self) -> str:
        """In words: "3 matches added or updated, 1 note." (nothing changed here: up to date)."""
        words = {"match": ("match added or updated", "matches added or updated"), "removed": ("match removed",
                 "matches removed"), "note": ("note", "notes"), "type": ("match type", "match types"),
                 "team": ("team", "teams"), "goals": ("player's goals", "players' goals"),
                 "link": ("player link", "player links")}
        said = [f"{n} {words[k][n != 1]}" for k, n in self.changed.items() if n and k in words]
        if said:
            return ", ".join(said).capitalize() + "."
        return "Up to date, and this PC's library is in the folder for the others." if self.wrote else "Already up to date."


def suggested_folders() -> list[Path]:
    """The cloud drive folders on this PC (OneDrive, Google Drive, Dropbox, iCloud): where a sync folder goes."""
    home = Path.home()
    found = [Path(os.environ[name]) for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")
             if os.environ.get(name)]
    found += [*sorted(home.glob("OneDrive*")), home / "Dropbox", home / "Google Drive", home / "My Drive",
              home / "iCloudDrive", home / "Library" / "Mobile Documents" / "com~apple~CloudDocs"]
    if os.name == "nt":
        found.append(Path("G:/My Drive"))  # Google Drive for desktop's own drive
    return [p for p in dict.fromkeys(found) if p.is_dir()]


class LibrarySync:
    """This PC's sync folder (kept in library_sync.json, next to the stats), and syncing with it."""

    def __init__(self, state: Path | None = None):
        self._path = state or default_path().parent / "library_sync.json"
        try:
            loaded = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            loaded = {}
        self._state: dict[str, Any] = loaded if isinstance(loaded, dict) else {}

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=self._path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(self._state, file, ensure_ascii=False, indent=1)
            os.replace(temporary, self._path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    @property
    def folder(self) -> Path | None:
        """The folder picked (the library's files go in FOLDER_NAME inside it), or None for no syncing."""
        return Path(self._state["folder"]) if self._state.get("folder") else None

    @property
    def library_folder(self) -> Path | None:
        return self.folder / FOLDER_NAME if self.folder else None

    @staticmethod
    def _where(folder: str | Path) -> Path:
        """The folder to sync in, from what was picked or typed (the library's own folder means the one it's in)."""
        path = Path(str(folder).strip().strip('"')).expanduser()
        if not path.is_dir():
            raise BadLibrary(f"There's no folder at {path}. Pick one that's already there, like your OneDrive.")
        path = path.resolve()
        return path.parent if path.name == FOLDER_NAME else path

    @classmethod
    def set_up(cls, folder: str | Path) -> bool:
        """Whether `folder` already has a sync passphrase (another PC synced there first), so joining it takes that
        passphrase rather than a new one. False for a folder that isn't there."""
        try:
            return (cls._where(folder) / FOLDER_NAME / KEY_NAME).is_file()
        except (BadLibrary, OSError):
            return False

    def use(self, folder: str | Path | None, passphrase: str | None = None) -> None:
        """Sync with `folder` from now on, opening its key with `passphrase`, or, for a folder no PC has synced in
        yet, making its key and locking it with `passphrase` (None or "" folder: stop syncing). Raises BadLibrary
        for a folder that isn't there or a passphrase that's wrong or too short."""
        if not folder or not str(folder).strip():
            self._state.update(folder="", key="", seen={}, written=None)
            self._save()
            return
        path = self._where(folder)
        locked = path / FOLDER_NAME / KEY_NAME
        if locked.is_file():
            key = unlock_key(locked.read_bytes(), passphrase)
        else:
            # the key file is gone (deleted, or not copied here yet) on a PC that already syncs there: lock the
            # key it has again, so the other PCs' files still open. A folder new to syncing gets a new key.
            key = (self.folder_key if str(path) == self._state.get("folder") else None) or new_key()
            lock = lock_key(key, passphrase)  # checks the passphrase before anything's made
            (path / FOLDER_NAME).mkdir(exist_ok=True)
            _write_atomically(locked, lock)
        self._state.update(folder=str(path), key=key.hex(), seen={}, written=None)
        self._save()

    @property
    def folder_key(self) -> bytes | None:
        """The sync folder's key, on this PC once it joined (None before): what opens the folder's files."""
        try:
            return bytes.fromhex(self._state.get("key") or "") or None
        except ValueError:
            return None

    @property
    def needs_passphrase(self) -> str:
        """Why this PC can't sync until the folder's passphrase is entered ("" when it can): it was picked before
        library files were encrypted, or another PC set the folder up again with a new passphrase."""
        folder, key = self.library_folder, self.folder_key
        if folder is None:
            return ""
        if key is None:
            return "Library files are encrypted now. Choose a sync passphrase for this folder (or enter the one " \
                   "another PC set up) to keep syncing."
        try:
            if locked_key_id((folder / KEY_NAME).read_bytes()) != key_id(key):
                return "The sync folder was set up again on another PC with a new passphrase. Enter it to keep " \
                       "syncing."
        except FileNotFoundError:
            return "The sync folder's key file is gone (removed, or not copied here yet). Enter the sync " \
                   "passphrase to set it up again."
        except (OSError, BadLibrary):
            return ""  # unreadable for now (the drive's still copying it): the sync says so if files don't open
        return ""

    def change_passphrase(self, passphrase: str) -> None:
        """Lock the folder's key with a new `passphrase`: the other PCs keep syncing, and a PC that joins next
        types the new one."""
        key, folder = self.folder_key, self.library_folder
        if key is None or folder is None or self.needs_passphrase:
            raise BadLibrary("Enter the folder's current sync passphrase first.")
        _write_atomically(folder / KEY_NAME, lock_key(key, passphrase))

    @property
    def device(self) -> str:
        """This PC's name in the folder: its computer name and a random id, made once, so two PCs with the same
        name write files of their own. (A stats folder copied to another PC brings the id along: still safe, as
        every file is merged, this PC's own included.)"""
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}-[0-9a-f]{8}", str(self._state.get("device", ""))):
            label = re.sub(r"[^A-Za-z0-9_-]+", "-", platform.node()).strip("-")[:30] or "PC"
            self._state["device"] = f"{label}-{secrets.token_hex(4)}"
            self._save()
        return self._state["device"]

    def own_file(self) -> Path | None:
        return self.library_folder / f"{self.device}{SUFFIX}" if self.library_folder else None

    def devices(self) -> list[dict[str, Any]]:
        """The PCs syncing in the folder, newest first: each one's "name", "file" and when it last wrote
        ("written": seconds since 1970)."""
        found = []
        for path in self._files():
            try:
                written = path.stat().st_mtime
            except OSError:
                continue
            found.append({"name": path.stem.rsplit("-", 1)[0] if "-" in path.stem else path.stem, "file": path.name,
                          "written": written, "this": path.name == f"{self.device}{SUFFIX}"})
        return sorted(found, key=lambda d: -d["written"])

    def _files(self) -> list[Path]:
        folder = self.library_folder
        try:
            return sorted(p for p in folder.iterdir() if p.suffix == SUFFIX and p.is_file()) if folder else []
        except OSError:
            return []

    def sync(self, db: StatsDB) -> Synced:
        """Merge every library in the folder that changed since the last sync (a copy a cloud drive made of one
        in a conflict too), then write this PC's own when the library changed since it was last written."""
        done = Synced()
        folder, own = self.library_folder, self.own_file()
        if folder is None or own is None:
            return done
        if not folder.is_dir():
            done.problems.append(f"The sync folder isn't there: {folder}. Is its drive connected?")
            return done
        if why := self.needs_passphrase:
            done.problems.append(why)
            return done
        key = self.folder_key
        seen, now_seen = self._state.get("seen") or {}, {}
        for path in self._files():
            try:
                stat = path.stat()
                stamp = [stat.st_size, stat.st_mtime_ns]
                if seen.get(path.name) == stamp:  # merged as it is: nothing to do twice
                    now_seen[path.name] = stamp
                    continue
                library = read(path.read_bytes(), key=key)
                done.merge(db, library, library["name"] or path.stem)
                now_seen[path.name] = stamp
            except (OSError, BadLibrary, sqlite3.Error) as problem:  # tried again next time
                if path.name != own.name:  # this PC's own (an old key's, say) is written afresh just below
                    done.problems.append(f"{path.name}: {problem}")
        # merged something (stamped earlier than what's here, maybe), changed since, or the file's gone: write it,
        # so this PC's file always holds all it has
        if any(done.changed.values()) or db.last_change() != self._state.get("written") or not own.is_file():
            written = db.last_change()
            _write_atomically(own, write(db.library(), self.device, platform.node()[:100], key=key))
            self._state["written"] = written
            done.wrote = True
        try:
            stat = own.stat()
            now_seen[own.name] = [stat.st_size, stat.st_mtime_ns]  # this PC's own: never read back
        except OSError:
            pass
        self._state["seen"] = now_seen
        self._save()
        return done


def _write_atomically(path: Path, data: bytes) -> None:
    """Write a whole file or none: another PC (or the cloud drive) never reads half of one. The file being
    written isn't named like a library meanwhile, so it's never merged."""
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def sync_on_open(session: Any) -> None:
    """Once a session, when the app opens: sync with the folder, if one is picked, and keep what it did for Sync &
    devices to show. Never a page down over it (a drive that's gone, a damaged file)."""
    if session.get("library_sync_done"):
        return
    session.set("library_sync_done", True)
    sync = LibrarySync()
    if sync.folder is None:
        return
    try:
        with session.stats() as db:
            session.set("library_sync_result", sync.sync(db))
    except (OSError, sqlite3.Error) as problem:
        session.set("library_sync_result", Synced(problems=[str(problem)]))
