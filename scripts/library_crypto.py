"""
library_crypto.py
=================
Encryption for a match library that leaves this PC (library_sync.py): into a sync folder, which a cloud drive
copies to its servers, or into a file saved to take to another PC. Everything in it (matches, players, notes,
teams, goals, the PC's name) is compressed, then encrypted with AES-256-GCM from the `cryptography` package, so
the cloud drive, anyone who gets hold of the file, and the developers only ever see scrambled bytes. GCM also
proves a file wasn't changed: an altered or damaged one fails to open instead of merging something else.

There are two kinds of key:

- A sync folder's key: 256 random bits, made by the first PC to sync there. It's kept in the folder (KEY_NAME)
  only locked with the folder's sync passphrase, and on each PC that has joined (library_sync.json, next to that
  PC's stats, which are readable there anyway). Changing the passphrase locks the same key again, so the other
  PCs keep syncing; each file names its key by a short id, so one made with another key says so.
- A file saved by hand: a key of its own, from a passphrase typed when saving it and the file's own salt.

A passphrase becomes a key through scrypt (OWASP's minimum: N=2^17, r=8, p=1, about 128 MB and a fraction of a
second), so guessing one from a stolen file is slow and costly. Nothing here is ever sent anywhere.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from file_guard import json_value

MAGIC = b"R6LIBENC"  # the start of an encrypted library file
_VERSION = 1
FOLDER, PASSPHRASE = 1, 2  # what opens a file: the sync folder's key, or a passphrase of its own
KEY_NAME = "library.key"  # the sync folder's key, locked with its passphrase
KEY_FORMAT = "r6-library-key"
MIN_PASSPHRASE, MAX_PASSPHRASE = 12, 1000
_SCRYPT = (17, 8, 1)  # log2(N), r, p for what's made here; files may say otherwise within _SCRYPT_LIMITS
_SCRYPT_LIMITS = ((14, 20), (1, 16), (1, 4))
_SCRYPT_MEMORY = 2 ** 28  # 256 MiB at most (ours takes 128 MiB): a made-up file can't ask for gigabytes
_ID_BYTES, _SALT_BYTES, _NONCE_BYTES = 8, 16, 12


class BadLibrary(ValueError):
    """A library file or sync folder that can't be used, and why (in words to show as they are)."""


def check_passphrase(passphrase: str | None) -> str:
    """`passphrase` without spaces at its ends, if it's long enough to resist guessing; raises BadLibrary if not."""
    text = (passphrase or "").strip()
    if len(text) < MIN_PASSPHRASE:
        raise BadLibrary(f"Use a passphrase of at least {MIN_PASSPHRASE} characters. A few words you'll remember, "
                         "like “purple ladder rains tuesday”, work well.")
    if len(text) > MAX_PASSPHRASE:
        raise BadLibrary(f"Use a passphrase of at most {MAX_PASSPHRASE} characters.")
    return text


def new_key() -> bytes:
    return secrets.token_bytes(32)


def key_id(key: bytes) -> str:
    """A short name for `key` that gives nothing of it away: which key a file was made with."""
    return hashlib.sha256(b"r6-library-key-id:" + key).hexdigest()[:2 * _ID_BYTES]


def _derive(passphrase: str, salt: bytes, log_n: int, r: int, p: int) -> bytes:
    for value, (low, high) in zip((log_n, r, p), _SCRYPT_LIMITS):
        if not isinstance(value, int) or not low <= value <= high:
            raise BadLibrary("That file asks for a passphrase setting this app doesn't use.")
    n = 2 ** log_n
    if 128 * r * n > _SCRYPT_MEMORY:
        raise BadLibrary("That file asks for a passphrase setting this app doesn't use.")
    try:
        return hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32,
                              maxmem=128 * r * (n + p + 2) + 2 ** 20)
    except (ValueError, MemoryError) as problem:  # this computer can't spare the memory
        raise BadLibrary("This computer couldn't open that passphrase setting.") from problem


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(value: Any, size: int | None = None) -> bytes:
    try:
        data = base64.b64decode(value, validate=True) if isinstance(value, str) else None
    except ValueError:
        data = None
    if data is None or size is not None and len(data) != size:
        raise BadLibrary("The sync folder's key file is damaged.")
    return data


# ---------------------------------------------------------------- a sync folder's key ----

def lock_key(key: bytes, passphrase: str) -> bytes:
    """The key file for a sync folder: `key` locked with `passphrase` (checked), for the folder to hold."""
    passphrase = check_passphrase(passphrase)
    salt, nonce, (log_n, r, p) = secrets.token_bytes(_SALT_BYTES), secrets.token_bytes(_NONCE_BYTES), _SCRYPT
    ident = key_id(key)
    locked = AESGCM(_derive(passphrase, salt, log_n, r, p)).encrypt(nonce, key, f"{KEY_FORMAT}:{ident}".encode())
    return json.dumps({"format": KEY_FORMAT, "version": _VERSION, "id": ident, "kdf": "scrypt", "log_n": log_n,
                       "r": r, "p": p, "salt": _b64(salt), "nonce": _b64(nonce), "key": _b64(locked)},
                      indent=1).encode("utf-8")


def _key_file(data: bytes) -> dict[str, Any]:
    try:
        body = json_value(data)
    except ValueError:
        body = None
    if not isinstance(body, dict) or body.get("format") != KEY_FORMAT or body.get("kdf") != "scrypt":
        raise BadLibrary("The sync folder's key file is damaged.")
    if body.get("version") != _VERSION:
        raise BadLibrary("The sync folder was set up by a newer version of the app: update this one.")
    if not isinstance(body.get("id"), str) or len(body["id"]) != 2 * _ID_BYTES:
        raise BadLibrary("The sync folder's key file is damaged.")
    return body


def locked_key_id(data: bytes) -> str:
    """The id of the key a sync folder's key file holds, read without its passphrase."""
    return _key_file(data)["id"]


def unlock_key(data: bytes, passphrase: str | None) -> bytes:
    """The key in a sync folder's key file, opened with `passphrase`; raises BadLibrary if it doesn't open."""
    body = _key_file(data)
    salt, nonce = _unb64(body.get("salt"), _SALT_BYTES), _unb64(body.get("nonce"), _NONCE_BYTES)
    secret = _derive((passphrase or "").strip(), salt, body.get("log_n"), body.get("r"), body.get("p"))
    try:
        key = AESGCM(secret).decrypt(nonce, _unb64(body.get("key")), f"{KEY_FORMAT}:{body['id']}".encode())
    except InvalidTag:
        raise BadLibrary("That passphrase doesn't open this sync folder. It's the one chosen when the folder was "
                         "first synced, or last changed on Sync & devices.") from None
    if len(key) != 32 or key_id(key) != body["id"]:
        raise BadLibrary("The sync folder's key file is damaged.")
    return key


# ------------------------------------------------------------------- library files ----

def seal(data: bytes, *, key: bytes | None = None, passphrase: str | None = None) -> bytes:
    """`data` encrypted with a sync folder's `key`, or else with `passphrase` (checked). The header (what opens it)
    is authenticated with it, so changing a byte anywhere makes the file fail to open."""
    if key is not None:
        header = MAGIC + bytes([_VERSION, FOLDER]) + bytes.fromhex(key_id(key))
        secret = key
    else:
        passphrase = check_passphrase(passphrase)
        salt, (log_n, r, p) = secrets.token_bytes(_SALT_BYTES), _SCRYPT
        header = MAGIC + bytes([_VERSION, PASSPHRASE, log_n, r, p]) + salt
        secret = _derive(passphrase, salt, log_n, r, p)
    nonce = secrets.token_bytes(_NONCE_BYTES)
    return header + nonce + AESGCM(secret).encrypt(nonce, data, header + nonce)


def sealed_with(data: bytes) -> int | None:
    """What opens `data`: FOLDER or PASSPHRASE, or None if it isn't an encrypted library."""
    if len(data) < len(MAGIC) + 2 or not data.startswith(MAGIC):
        return None
    return data[len(MAGIC) + 1] if data[len(MAGIC) + 1] in (FOLDER, PASSPHRASE) else None


def unseal(data: bytes, *, key: bytes | None = None, passphrase: str | None = None) -> bytes:
    """What seal() encrypted. Raises BadLibrary for a file that isn't encrypted, needs another key or passphrase,
    or was changed or cut short."""
    kind, start = sealed_with(data), len(MAGIC)
    if kind is None:
        raise BadLibrary("That isn't an encrypted library file from R6 Match Stats. Library files are always "
                         "encrypted: save it again with this version of the app.")
    if data[start] > _VERSION:
        raise BadLibrary("That library file is from a newer version of the app: update this one to merge it.")
    end = start + (2 + _ID_BYTES if kind == FOLDER else 5 + _SALT_BYTES)
    if len(data) < end + _NONCE_BYTES + 16:  # 16: GCM's tag
        raise BadLibrary("That library file is incomplete (it may still be copying: try again in a moment).")
    if kind == FOLDER:
        if key is None or data[start + 2:end] != bytes.fromhex(key_id(key)):
            raise BadLibrary("That library file was made with another sync folder's key (or before its passphrase "
                             "was set up again), so this PC can't open it.")
        secret = key
    else:
        if not (passphrase or "").strip():
            raise BadLibrary("That library file is locked with a passphrase: enter it to merge the file.")
        log_n, r, p = data[start + 2:start + 5]
        secret = _derive(passphrase.strip(), data[start + 5:end], log_n, r, p)
    nonce = data[end:end + _NONCE_BYTES]
    try:
        return AESGCM(secret).decrypt(nonce, data[end + _NONCE_BYTES:], data[:end + _NONCE_BYTES])
    except (InvalidTag, ValueError):
        if kind == PASSPHRASE:
            raise BadLibrary("That passphrase doesn't open the library file, or the file was changed.") from None
        raise BadLibrary("That library file was changed or is incomplete (it may still be copying: try again in a "
                         "moment).") from None
