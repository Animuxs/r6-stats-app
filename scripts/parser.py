"""
parser.py
=========
Reads Rainbow Six Siege replay files (.rec) and normalizes them into the
internal schema used by metrics_engine.py.

IMPORTANT ENGINEERING NOTE
---------------------------
The .rec binary format is proprietary and undocumented by Ubisoft, reverse
-engineered by the community and shifting with game patches. This module
shells out to r6-dissect (https://github.com/redraskal/r6-dissect), the
actively maintained Go CLI, rather than re-deriving the byte layout in
Python.

SCHEMA (verified against dissect v0.24.x source -- header.go, feedback.go,
stats.go, match.go -- and the project's own published example output):

Single `.rec` file (one round) -> r6-dissect emits ONE round object at the
JSON root:
    {
      "gameVersion": str, "codeVersion": int, "timestamp": str,
      "matchType": {"name": str, "id": int},
      "map": {"name": str, "id": int},
      "gamemode": {"name": str, "id": int},
      "site": str, "roundNumber": int, "matchID": str,
      "teams": [
        {"name": str, "score": int, "won": bool,
         "winCondition": str, "role": "Attack"|"Defense"},
        {...}
      ],
      "players": [
        {"id": int, "username": str, "teamIndex": 0|1, "profileID": str,   # the Ubisoft account
         "operator": {"name": str, "id": int}, ...}
      ],
      "matchFeedback": [
        {"type": {"name": "Kill"|"Death"|"DefuserPlantStart"|"DefuserPlantComplete"|
                          "DefuserDisableStart"|"DefuserDisableComplete"|
                          "LocateObjective"|"OperatorSwap"|"Battleye"|
                          "PlayerLeave"|"Other", "id": int},
         "username": str, "target": str, "headshot": bool,
         "time": "M:SS", "timeInSeconds": float, "message": str}
      ],
      "stats": [                     # may or may not be present depending
        {"username": str, "score": int, "kills": int, "died": bool,   # on installed r6-dissect version -- treated as optional
         "assists": int, "headshots": int, "headshotPercentage": float,
         "1vX": int}                 # clutch size won this round, omitted if 0
      ]
    }

A whole match FOLDER (multiple .rec files) -> r6-dissect wraps the same
per-round object shape inside a "rounds" list, plus a match-level "stats"
summary:
    {"rounds": [ <round object as above>, ... ], "stats": [ PlayerMatchStats, ... ]}

Notably: `map`, `matchType`, `gamemode`, and each matchFeedback `type` are
OBJECTS ({"name","id"}), not plain strings -- a naive `.get("map")` used as
a display string will render the whole dict. This module extracts
`.get("name")` from all four.

`matchFeedback` is consumed in array order, which is r6-dissect's own
chronological append order. The in-game clock (`timeInSeconds`) counts
down and resets when the defuser is planted, so each normalized event also
gets a monotonic `elapsed` (seconds since the round's first event), which
metrics_engine.py uses for trade windows.

Per-round `stats` are only used for assists (read from the scoreboard,
which the kill feed can't provide); everything else is derived from
`matchFeedback` so team kills and the round winner are handled one way.

Plant/defuse events name the player. Y11S3 replays don't say who it was
directly, so r6-dissect works it out (see dissect/defuse.go); if it can't,
the event arrives with no username and metrics_engine.py credits it only
when exactly one player on the acting side was alive.

`parse_match` takes the round files of one match; `collect_rec_files` and
`group_by_match` turn a folder, a .zip, or a whole MatchReplay directory
into per-match lists of round files first.

Falls back to a bundled synthetic sample match (sample_data.py) if the CLI
isn't installed, so the dashboard is runnable/demoable without it.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections import defaultdict
from pathlib import Path, PurePosixPath
from typing import Any

from file_guard import ReplayRejected, ReplayScanner


class ReplayParseError(Exception):
    pass


def _find_r6_dissect() -> str | None:
    """Locate the CLI: $R6_DISSECT_BIN, then PATH, then the binary built at
    this repo's root (`go build`), then `go install`'s default dir."""
    exe = "r6-dissect.exe" if sys.platform == "win32" else "r6-dissect"
    repo_root = Path(__file__).resolve().parent.parent
    candidates = [
        os.environ.get("R6_DISSECT_BIN"),
        shutil.which("r6-dissect"),
        str(repo_root / exe),
        str(Path.home() / "go" / "bin" / exe),
    ]
    for c in candidates:
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            return c
    return None


R6_DISSECT_BIN = _find_r6_dissect()

_ANSI = re.compile(r"\x1b\[[0-9;]*m")  # r6-dissect's log output is colorized

# a full match is ~6-14 MB per round; allow generous time per round file
_SECONDS_PER_ROUND = 60

# r6-dissect is a console program. Started from the Windows app, which has no console,
# Windows would open (and close) a console window for every parse; this runs it hidden.
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def r6_dissect_available() -> bool:
    return R6_DISSECT_BIN is not None


def _run_r6_dissect(rec_path: Path, num_rounds: int = 1, positions: bool = False) -> dict[str, Any]:
    """Shell out to the r6-dissect CLI and return its parsed JSON. `rec_path`
    may be a single .rec file or a folder of them (a whole match). With
    `positions`, each round also says where every player was (--positions)."""
    if not r6_dissect_available():
        raise ReplayParseError(
            "r6-dissect executable not found. Build it at the repo root with "
            "`go build`, put it on PATH, or set R6_DISSECT_BIN to its path "
            "(see README) -- or run the app in demo mode."
        )
    with tempfile.TemporaryDirectory() as td:
        out_path = Path(td) / "out.json"
        cmd = [R6_DISSECT_BIN, str(rec_path), "-o", str(out_path)] + (["--positions"] if positions else [])
        timeout = 60 + _SECONDS_PER_ROUND * num_rounds
        try:
            proc = subprocess.run(
                cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=timeout, creationflags=_NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            raise ReplayParseError(f"r6-dissect timed out after {timeout}s on {rec_path.name}.") from None
        except OSError as e:  # e.g. the exe was deleted or quarantined by antivirus
            raise ReplayParseError(f"Couldn't run r6-dissect ({R6_DISSECT_BIN}): {e}") from e
        if proc.returncode != 0:
            if positions and "--positions" in proc.stderr:
                raise PositionsUnsupported(
                    "This r6-dissect is older than the replay viewer, so it can't read where players went. "
                    "Build it again at the repo root with `go build`, or update the app.")
            label = rec_path.name if rec_path.is_file() else "the match folder"
            raise ReplayParseError(f"r6-dissect failed on {label}: {_ANSI.sub('', proc.stderr).strip()}")
        if not out_path.exists():
            raise ReplayParseError("r6-dissect produced no output file.")
        try:
            return json.loads(out_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:  # ValueError: invalid JSON or text
            raise ReplayParseError(f"r6-dissect's output couldn't be read: {e}") from e


def _extract_name(field: Any, default: str = "") -> str:
    """map / matchType / gamemode all serialize as {"name": ..., "id": ...}."""
    if isinstance(field, dict):
        return field.get("name", default) or default
    if isinstance(field, str) and field:
        return field
    return default


# r6-dissect's match types, as the game names them ("Standard" was Unranked's name until Y10S2)
_MATCH_TYPES = {"Ranked": "Ranked", "Unranked": "Unranked", "Standard": "Unranked", "QuickMatch": "Quick Match",
                "CustomGameOnline": "Custom game", "CustomGameLocal": "Custom game"}


def _match_type(field: Any) -> str | None:
    """"Ranked", "Unranked", "Quick Match" or "Custom game"; None for one r6-dissect doesn't know."""
    name = _extract_name(field)
    return _MATCH_TYPES.get(name, None if name.startswith("MatchType(") else name or None)


def _display_map_name(name: str) -> str:
    """r6-dissect names reworked maps with a season suffix and no spaces
    ("VillaY10", "KafeDostoyevsky") -> "Villa", "Kafe Dostoyevsky"."""
    if name.startswith("Map("):  # unknown map id, newer than the r6-dissect build
        return name
    name = re.sub(r"Y\d+$", "", name)
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)


_OPERATOR_DISPLAY = {"Capitao": "Capitão", "Jager": "Jäger", "Nokk": "Nøkk", "Tubarao": "Tubarão"}


def _operator_name(player: dict[str, Any]) -> str:
    """A player's operator, as shown in the game: "SolidSnake" -> "Solid Snake", "Jager" -> "Jäger".
    An operator newer than the r6-dissect build ("Operator(4567...)") falls back to the name the
    replay stores for the player's role ("NOOR" -> "Noor")."""
    name = _extract_name(player.get("operator"))
    role = player.get("roleName")
    if name.startswith("Operator(") and isinstance(role, str) and role.isascii() and role.strip():
        return role.strip().title()
    return _OPERATOR_DISPLAY.get(name) or re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)


def _normalize_round(rs: dict[str, Any], idx: int) -> dict[str, Any]:
    teams = (rs.get("teams") or [])[:2]
    winner_team = None
    win_condition = "unknown"
    attack_team = None
    for i, t in enumerate(teams):
        if t.get("won") and winner_team is None:
            winner_team = i
            win_condition = t.get("winCondition") or "unknown"
        if t.get("role") == "Attack":
            attack_team = i

    # The in-game clock counts down and resets when the defuser is planted, so
    # derive a monotonic "elapsed" (seconds since the first event) for trade windows.
    events: list[dict[str, Any]] = []
    elapsed, prev_clock = 0.0, None

    def add(etype: str, clock: float, actor: str | None, **extra: Any) -> None:
        events.append({"type": etype, "time": clock, "elapsed": elapsed, "actor": actor, **extra})

    for fb in rs.get("matchFeedback") or []:
        ftype = _extract_name(fb.get("type"))  # serialized as {"name": ..., "id": ...}
        clock = float(fb.get("timeInSeconds") or 0.0)
        if prev_clock is not None and clock <= prev_clock:
            elapsed += prev_clock - clock
        prev_clock = clock
        actor = fb.get("username") or None
        if ftype == "Kill":
            victim = fb.get("target")
            if actor:
                add("kill", clock, actor, target=victim, headshot=bool(fb.get("headshot")))
            if victim:
                add("death", clock, victim, killed_by=actor)
        elif ftype == "Death" and actor:
            # no attributed killer: fall damage, own gadget, bleed-out...
            add("death", clock, actor, killed_by=None)
        elif ftype == "DefuserPlantComplete":
            add("plant", clock, actor)  # actor is None when the replay doesn't say who
        elif ftype == "DefuserDisableComplete":
            add("defuse", clock, actor)
        # OperatorSwap / Battleye / PlayerLeave / LocateObjective / Other: not needed for metrics

    round_stats = {
        s["username"]: {"assists": s.get("assists", 0)}
        for s in rs.get("stats") or [] if s.get("username")
    }

    return {
        "round_num": rs.get("roundNumber", idx + 1),  # season_stats' dedupe key: keep as-is
        # who was actually in this round -- players leave/rejoin in long matches
        "players": [p["username"] for p in (rs.get("players") or []) if p.get("username")],
        "operators": {
            p["username"]: operator
            for p in (rs.get("players") or [])
            if p.get("username") and (operator := _operator_name(p))
        },
        "winner_team": winner_team,  # None if the replay doesn't record a winner
        "win_condition": win_condition,
        "attack_team": attack_team,
        "site": rs.get("site", ""),
        "events": events,                    # matchFeedback array order == chronological
        "round_stats": round_stats or None,  # r6-dissect's scoreboard assists, if present
    }


def normalize_from_r6_dissect(raw: dict[str, Any]) -> dict[str, Any]:
    """Adapt r6-dissect's JSON into our internal MatchData schema. Handles
    both the multi-round ("rounds": [...]) folder output and the flattened
    single-round-file output (see module docstring)."""
    if isinstance(raw.get("rounds"), list) and raw["rounds"]:
        round_sources = raw["rounds"]
    else:
        round_sources = [raw]

    team_of: dict[str, int] = {}
    operator_histories: dict[str, list[str]] = {}
    accounts: dict[str, str] = {}  # each player's Ubisoft account: theirs whatever name they play under
    team_names = ["Team A", "Team B"]
    for rs in round_sources:
        for i, t in enumerate((rs.get("teams") or [])[:2]):
            name = t.get("name")
            if name:
                team_names[i] = name
        for p in rs.get("players") or []:
            uname = p.get("username")
            if uname and uname not in team_of:
                team_of[uname] = p.get("teamIndex", 0)
            if uname and p.get("profileID"):
                accounts.setdefault(uname, str(p["profileID"]))
            operator = _operator_name(p)
            if uname and operator:
                operator_histories.setdefault(uname, []).append(operator)

    players = [
        {"name": n, "team": t, "operator_history": operator_histories.get(n, []), "profile_id": accounts.get(n, "")}
        for n, t in team_of.items()
    ]
    rounds = [_normalize_round(rs, idx) for idx, rs in enumerate(round_sources)]

    last_teams = (round_sources[-1].get("teams") or [{}, {}]) if round_sources else [{}, {}]
    score = [
        last_teams[0].get("score", 0) if len(last_teams) > 0 else 0,
        last_teams[1].get("score", 0) if len(last_teams) > 1 else 0,
    ]
    if score == [0, 0] and rounds:
        # fallback if the "score" field is absent on this r6-dissect version:
        # count rounds won directly from our own winner_team detection above.
        score = [
            sum(1 for r in rounds if r["winner_team"] == 0),
            sum(1 for r in rounds if r["winner_team"] == 1),
        ]

    first = round_sources[0] if round_sources else {}
    map_name = _display_map_name(_extract_name(first.get("map"), "Unknown Map"))

    return {
        "map": map_name,
        "match_id": first.get("matchID", "unknown"),
        "team_names": team_names,
        "final_score": score,
        "players": players,
        "rounds": rounds,
        "played_at": _played_at(first.get("timestamp")),  # "YYYY-MM-DD HH:MM:SS", or None
        "match_type": _match_type(first.get("matchType")),  # "Ranked", "Unranked", ...
        "recording_player": _recording_player(round_sources),  # whose replay this is: "you"
        "regulation": _regulation(round_sources),  # rounds before overtime: 6 in Ranked, 12 when first to 7
    }


def _regulation(round_sources: list[dict[str, Any]]) -> int | None:
    """The rounds a match has before overtime, as its replay says (roundsPerMatch: 6 in Ranked, overtime at 3–3; 12
    in a match that's first to 7), or None when it doesn't (an older replay)."""
    counts = (rs.get("roundsPerMatch") for rs in round_sources)
    return next((n for n in counts if _count(n) and n), None)


def _played_at(timestamp: Any) -> str | None:
    """The replay's start time, "2026-09-25T22:56:08Z" -> "2026-09-25 22:56:08". The game
    writes the PC's local time (despite the "Z"), matching the match folder's name."""
    if isinstance(timestamp, str):
        found = re.match(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})", timestamp)
        if found:
            return f"{found.group(1)} {found.group(2)}"
    return None


def _recording_player(round_sources: list[dict[str, Any]]) -> str | None:
    """The username of the player who recorded the replay, from its recording profile
    (or player) ID; None if the replay doesn't say."""
    for rs in round_sources:
        players = rs.get("players") or []
        profile, player_id = rs.get("recordingProfileID"), rs.get("recordingPlayerID")
        for p in players:
            if p.get("username") and ((profile and p.get("profileID") == profile)
                                      or (player_id and p.get("id") == player_id)):
                return p["username"]
    return None


def _stage_match_folder(paths: list[Path], folder: Path) -> Path:
    """r6-dissect reads a whole match from one folder. Use the rounds' own
    folder when it holds exactly these files; otherwise hard-link (or copy)
    them into `folder`. Symlinks need admin rights on Windows, so they're avoided."""
    parent = paths[0].parent
    if all(p.parent == parent for p in paths) and {p.name for p in parent.glob("*.rec")} == {p.name for p in paths}:
        return parent
    for p in paths:
        dest = folder / p.name
        if dest.exists():
            continue  # the same round twice: keep the first, and never write through a hard link
        try:
            os.link(p, dest)
        except OSError:
            shutil.copyfile(p, dest)
    return folder


class PositionsUnsupported(ReplayParseError):
    """The r6-dissect program here was built before it could read positions (--positions)."""


def _match_paths(rec_paths: list[str]) -> list[Path]:
    """A match's round files in the order r6-dissect reads them (R01, R02, ...); all of them must be there."""
    paths = sorted((Path(p) for p in rec_paths), key=lambda p: p.name)
    if not paths:
        raise ReplayParseError("No .rec files to parse.")
    missing = [str(p) for p in paths if not p.exists()]
    if missing:
        raise ReplayParseError(f"File(s) not found: {', '.join(missing)}")
    return paths


def _read_match(rec_paths: list[str], positions: bool = False) -> tuple[dict[str, Any], list[str]]:
    """r6-dissect's JSON for a whole match (one .rec per round) and warnings. The files are handed to
    r6-dissect as one folder, which it reads in filename order. If a single corrupt/unsupported round
    makes that fail, each round is read on its own instead and the bad ones are skipped, so one broken
    file doesn't lose the whole match. With `positions`, each round also says where every player was;
    an r6-dissect too old for that says so once (PositionsUnsupported), not once a round."""
    paths = _match_paths(rec_paths)
    if len(paths) == 1:
        return _run_r6_dissect(paths[0], positions=positions), []
    warnings: list[str] = []
    with tempfile.TemporaryDirectory() as td:
        try:
            return _run_r6_dissect(_stage_match_folder(paths, Path(td)), len(paths), positions=positions), warnings
        except PositionsUnsupported:
            raise
        except (ReplayParseError, json.JSONDecodeError) as e:
            warnings.append(f"Whole-match parse failed, parsing rounds individually. ({e})")
    rounds = []
    for p in paths:
        try:
            rounds.append(_run_r6_dissect(p, positions=positions))
        except PositionsUnsupported:
            raise
        except (ReplayParseError, json.JSONDecodeError) as e:
            warnings.append(f"Skipped {p.name}: {e}")
    if not rounds:
        raise ReplayParseError("Every round failed to parse:\n" + "\n".join(warnings))
    return {"rounds": rounds}, warnings


def parse_match(rec_paths: list[str]) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Parse a whole match (one .rec per round) -> (MatchData, raw JSON, warnings); see _read_match."""
    raw, warnings = _read_match(rec_paths)
    return normalize_from_r6_dissect(raw), raw, warnings + missing_rounds(rec_paths, raw, warnings)


def _round_list(numbers: list[int]) -> str:
    """Round numbers as a person says them: [1, 2, 3, 7] -> "rounds 1–3 and 7", [4, 6] -> "rounds 4 and 6",
    [5] -> "round 5"."""
    runs: list[list[int]] = []
    for n in sorted(numbers):
        if runs and n == runs[-1][-1] + 1:
            runs[-1].append(n)
        else:
            runs.append([n])
    said = [s for r in runs for s in ([f"{r[0]}–{r[-1]}"] if len(r) > 2 else map(str, r))]
    text = ", ".join(said[:-1]) + " and " + said[-1] if len(said) > 1 else said[0]
    return ("round " if len(numbers) == 1 else "rounds ") + text


def _count(n: Any) -> bool:
    """Whether n is a count r6-dissect writes (a round number, a score): a whole number, not below 0."""
    return isinstance(n, int) and not isinstance(n, bool) and n >= 0


def _unfinished(rounds: list[dict[str, Any]]) -> str:
    """What the replay's last round says when the match wasn't over after it: the score then (each team's score after
    it, which counts any rounds played before the recording began too) with neither team at the win, more than half
    the match's roundsPerMatch rounds, and not tied after all of them (overtime). "" when it was over, or the replay
    doesn't say: no roundsPerMatch, or a score that isn't one round won for each round played (an older replay's,
    or a round cut short when a match was abandoned, which ended it there)."""
    last = max(rounds, key=lambda r: r["roundNumber"])
    played, per_match, teams = last["roundNumber"] + 1, last.get("roundsPerMatch"), last.get("teams")
    scores = [t.get("score") for t in teams] if isinstance(teams, list) and len(teams) == 2 and all(
        isinstance(t, dict) for t in teams) else []
    if not scores or not all(map(_count, [per_match, *scores])) or sum(scores) != played:
        return ""
    win = per_match // 2 + 1
    if max(scores) >= win or played >= per_match:
        return ""
    return (f"This replay ends after round {played}, at {scores[0]}–{scores[1]}, before either team won the "
            f"match (first to {win} rounds). If the match went on, its later rounds aren't in this replay, so the "
            "stats leave them out.")


def missing_rounds(rec_paths: list[str], raw: dict[str, Any], warnings: list[str] = ()) -> list[str]:
    """What a match's replay is missing, from the number each round has in the match (r6-dissect's roundNumber,
    counted from 0): rounds whose file isn't with the others (a download in parts with only some of them unzipped,
    say), a recording that started partway through the match, or rounds after its last one when the score then says
    the match wasn't over (see _unfinished)."""
    rounds = [r for r in (raw.get("rounds") if isinstance(raw.get("rounds"), list) else [raw]) if isinstance(r, dict)]
    have = {r.get("roundNumber") for r in rounds}
    if not have or not all(map(_count, have)):
        return []  # an r6-dissect that doesn't number rounds: nothing to go by
    missing = [n + 1 for n in range(max(have)) if n not in have]  # as people count them, from 1
    said = []
    first = min(have)
    skipped = any(w.startswith("Skipped ") for w in warnings)  # a round file that couldn't be read
    named = sorted(Path(p).name.upper() for p in rec_paths)
    if first and not skipped and named and named[0].endswith("-R01.REC"):  # its round 1 isn't the match's: recorded partway
        late, missing = [n for n in missing if n <= first], [n for n in missing if n > first]
        it = "it" if len(late) == 1 else "them"
        said.append(f"This replay starts at round {first + 1}: {_round_list(late)} "
                    f"{'was' if len(late) == 1 else 'were'} played before it began recording, so the stats leave "
                    f"{it} out. If the game saved {it} as a replay of its own, that shows here as a separate match.")
    if missing:
        said.append(f"{_round_list(missing).capitalize()} of this match {'isn' if len(missing) == 1 else 'aren'}'t "
                    f"in its replay, so the stats leave {'it' if len(missing) == 1 else 'them'} out.")
    if ended := _unfinished(rounds):
        said.append(ended)
    if (missing or ended) and not skipped:  # once, after the last thing missing
        said[-1] += (" If you downloaded these replays in parts (Google Drive splits a big download into several zip "
                     "files), unzip every part into the same folder.")
    return said


def viewer_rounds(raw: dict[str, Any]) -> dict[str, Any]:
    """r6-dissect's JSON with positions, cut down to what the replay viewer (viewer/replay-viewer.js)
    draws: each round's map, site, number, place, teams, players (name, team, operator) and positions; and
    `ours`, the team of the player who recorded the replay (0 or 1; None if the replay doesn't say). A round's
    place is where it is in the match, from 1, as the stats count them (the Coach's "Round 2"): the game's number
    for it is more in a replay begun partway through a match, or one with a round missing."""
    rounds = raw.get("rounds") if isinstance(raw.get("rounds"), list) else [raw]
    placed = [(place, r) for place, r in enumerate(rounds, 1)
              if isinstance(r, dict) and isinstance(r.get("positions"), dict)]
    recorder = _recording_player([r for _, r in placed])
    ours = None
    out = []
    for place, r in placed:
        players = [p for p in r.get("players") or [] if isinstance(p, dict)]
        for p in players:
            if recorder and p.get("username") == recorder and p.get("teamIndex") in (0, 1):
                ours = p["teamIndex"]
        game_map = r.get("map")
        out.append({"map": {"name": game_map.get("name")} if isinstance(game_map, dict) else game_map,
                    "site": r.get("site"), "roundNumber": r.get("roundNumber"), "place": place,
                    "teams": r.get("teams"), "positions": r["positions"],
                    "players": [{"username": p.get("username"), "teamIndex": p.get("teamIndex"),
                                 "operator": {"name": _operator_name(p)}} for p in players]})
    return {"rounds": out, "ours": ours}


def parse_replay(rec_file_path: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """One round's .rec file -> (normalized MatchData, raw JSON). The raw JSON is returned too so the
    UI can offer a debug view if the normalized result ever looks wrong again."""
    match, raw, _ = parse_match([rec_file_path])
    return match, raw


def parse_positions(rec_paths: list[str]) -> tuple[dict[str, Any], list[str]]:
    """Where every player was in each round of a match (r6-dissect --positions; Year 11 replays and
    newer), for the replay viewer: (viewer_rounds JSON, warnings). Read like parse_match."""
    raw, warnings = _read_match(rec_paths, positions=True)
    return viewer_rounds(raw), warnings


def without_positions(raw: dict[str, Any]) -> dict[str, Any]:
    """r6-dissect's JSON read with --positions as it would have been without: the same, round for round."""
    rounds = raw.get("rounds") if isinstance(raw.get("rounds"), list) else None
    strip = (lambda r: {k: v for k, v in r.items() if k != "positions"} if isinstance(r, dict) else r)
    return {**raw, "rounds": [strip(r) for r in rounds]} if rounds is not None else strip(raw)


def parse_match_and_positions(rec_paths: list[str]) -> tuple[tuple[dict[str, Any], dict[str, Any], list[str]],
                                                             tuple[dict[str, Any], list[str]] | ReplayParseError]:
    """parse_match and parse_positions from one r6-dissect run, which takes about half again as long
    as the match alone instead of twice as long. With an r6-dissect too old for positions the match is
    still read, and the positions are its PositionsUnsupported error."""
    try:
        raw, warnings = _read_match(rec_paths, positions=True)
    except PositionsUnsupported as e:
        return parse_match(rec_paths), e
    stats = without_positions(raw)
    return ((normalize_from_r6_dissect(stats), stats, warnings + missing_rounds(rec_paths, stats, warnings)),
            (viewer_rounds(raw), list(warnings)))


# ------------------------------------------------------ replay file input --

_ROUND_SUFFIX = re.compile(r"-R\d+$", re.IGNORECASE)


@contextlib.contextmanager
def _batch_checks():
    """Report a batch the scanner refuses as a ReplayParseError."""
    try:
        yield
    except ReplayRejected as e:
        raise ReplayParseError(str(e)) from e


# Names Windows keeps for devices, whatever comes after a dot: "con.rec" isn't a file there.
_DEVICE_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"{port}{n}" for port in ("COM", "LPT") for n in range(1, 10))}


def _plain_name(name: str, default: str) -> str:
    """A zip member's file or folder name as one that stays where it's put, on Windows too: not "..", no drive
    ("C:x.rec" is a file in drive C's current folder there), no other folder, no device."""
    plain = re.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", name).strip(" .")
    if not plain:
        return default
    return f"_{plain}" if plain.split(".")[0].upper() in _DEVICE_NAMES else plain


class _Unreadable(Exception):
    """A zip member that can't be unpacked."""


class _Member:
    """A zip member opened for reading, whose opening and reads raise only _Unreadable. A damaged or made-up zip
    makes each unpacker raise its own errors (zlib's, bz2's OSError, lzma's, BadZipFile for a wrong checksum,
    RuntimeError for a password, NotImplementedError for a method Python lacks, ValueError for an offset that
    isn't in the file); writing the copy somewhere is outside this, so a full disk is still said as one."""

    def __init__(self, zf: zipfile.ZipFile, member: zipfile.ZipInfo) -> None:
        try:
            self._stream = zf.open(member)
        except Exception as e:  # see above
            raise _Unreadable from e

    def read(self, size: int = -1) -> bytes:
        try:
            return self._stream.read(size)
        except Exception as e:  # see above
            raise _Unreadable from e

    def __enter__(self) -> "_Member":
        return self

    def __exit__(self, *_) -> None:
        self._stream.close()


def extract_zip_recs(zf: zipfile.ZipFile, dest_dir: Path, scanner: ReplayScanner | None = None) -> list[str]:
    """Extract only the replays that pass `scanner`, keeping each one's parent folder
    name so a zip holding several match folders doesn't mix their R01, R02, ... up.
    A replay that can't be unpacked is skipped, with the reason. A name already unpacked (the same round in a copy of
    its match folder) keeps the first copy, which group_by_match would keep only once anyway."""
    scanner = scanner or ReplayScanner()
    members = [m for m in zf.infolist() if not m.is_dir()]
    with _batch_checks():
        scanner.check_batch(len(members), sum(m.file_size for m in members))
    paths: set[str] = set()
    for member in members:
        src = PurePosixPath(member.filename.replace("\\", "/"))
        dest = dest_dir / _plain_name(src.parent.name, "match") / _plain_name(src.name, "round.rec")
        if str(dest) in paths:  # a set, as a zip can hold thousands
            continue
        try:
            if not scanner.check(member.filename, member.file_size, lambda m=member: _Member(zf, m)):
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with _Member(zf, member) as fsrc, open(dest, "wb") as out:
                shutil.copyfileobj(fsrc, out)
        except _Unreadable:
            dest.unlink(missing_ok=True)
            scanner.skip(member.filename, "couldn't be unpacked: the zip is damaged or has a password")
            continue
        paths.add(str(dest))
    return sorted(paths)


def _open_zip(source, name: str) -> zipfile.ZipFile:
    """The zip; ReplayParseError if it's damaged or made up (BadZipFile, ValueError for a directory pointing outside
    the file, NotImplementedError for a zip version Python can't read)."""
    try:
        return zipfile.ZipFile(source)
    except (zipfile.BadZipFile, ValueError, EOFError, NotImplementedError) as e:
        raise ReplayParseError(f"{name} is not a valid zip file ({e}).") from e


def save_uploads(uploaded, workdir: Path, scanner: ReplayScanner | None = None) -> list[str]:
    """.rec paths from uploaded files (Streamlit's UploadedFile, or any BytesIO with
    a .name): zips are extracted like collect_rec_files does, replays are saved.
    Anything that doesn't pass `scanner` is skipped."""
    scanner = scanner or ReplayScanner()
    with _batch_checks():
        scanner.check_batch(len(uploaded), sum(len(up.getbuffer()) for up in uploaded))
    paths = []
    for up in uploaded:
        name = Path(up.name).name
        if name.lower().endswith(".zip"):
            with _open_zip(up, name) as zf:
                paths += extract_zip_recs(zf, workdir / Path(name).stem, scanner)
            continue
        data = up.getbuffer()
        if scanner.check(name, len(data), lambda d=data: io.BytesIO(d)):
            dest = workdir / "uploaded" / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            paths.append(str(dest))
    return paths


def collect_rec_files(path: str | Path, workdir: Path, scanner: ReplayScanner | None = None) -> list[str]:
    """.rec paths from a match folder (searched recursively), a .zip of one or
    more match folders (extracted into `workdir`), or a single .rec file.
    Anything that doesn't pass `scanner` is skipped."""
    scanner = scanner or ReplayScanner()
    p = Path(path)
    if not p.exists():
        raise ReplayParseError(f"Not found: {p}")
    if p.suffix.lower() == ".zip" and p.is_file():
        with _open_zip(p, p.name) as zf:
            return extract_zip_recs(zf, workdir, scanner)
    candidates = [f for f in p.rglob("*.[rR][eE][cC]") if f.is_file()] if p.is_dir() else [p]
    with _batch_checks():
        scanner.check_batch(len(candidates), sum(f.stat().st_size for f in candidates))
    found = sorted(str(f) for f in candidates if scanner.check(f.name, f.stat().st_size, lambda f=f: open(f, "rb")))
    if not found and not p.is_dir():
        raise ReplayParseError(f"{p.name} isn't a Siege replay, a .zip, or a match folder.")
    return found


def group_by_match(rec_paths: list[str]) -> dict[str, list[str]]:
    """Split .rec paths into matches: {"Match-2026-09-23_19-19-11-23660": [R01, R02, ...]}.
    Round files are named <match>-R01.rec; anything else is grouped by its folder. A round
    found twice (a copy of the match folder inside another one) is kept once, from the
    shallowest folder, so it's neither parsed nor counted twice."""
    groups: dict[str, dict[str, str]] = defaultdict(dict)
    for rp in sorted(rec_paths, key=lambda x: (len(Path(x).parts), x)):
        p = Path(rp)
        key = _ROUND_SUFFIX.sub("", p.stem)
        if key == p.stem:  # not a round file name: fall back to the folder
            key = p.parent.name or p.stem
        groups[key].setdefault(p.name, rp)
    return {k: [v[name] for name in sorted(v)] for k, v in sorted(groups.items())}


def replay_source_version(path: Path) -> tuple[float, float]:
    """Changes whenever a replay is added under `path`, so a cached list of its matches can
    be refreshed: its own modified time and, for a folder, that of its newest subfolder
    (a new round in an existing match folder only changes that match's folder, not the
    MatchReplay folder above it)."""
    newest = 0.0
    if path.is_dir():
        for child in path.iterdir():
            with contextlib.suppress(OSError):
                if child.is_dir():
                    newest = max(newest, child.stat().st_mtime)
    return path.stat().st_mtime, newest


_SIEGE_REPLAYS = Path("Tom Clancy's Rainbow Six Siege") / "MatchReplay"


def find_replay_folders() -> list[Path]:
    """MatchReplay folders of Siege installs on this PC: every Steam library
    (from Steam's libraryfolders.vdf) and Ubisoft Connect's default games folder."""
    if sys.platform != "win32":
        return []
    candidates = []
    for program_files in dict.fromkeys(filter(None, (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")))):
        steam = Path(program_files) / "Steam"
        libraries = [steam]
        vdf = steam / "steamapps" / "libraryfolders.vdf"
        if vdf.is_file():
            text = vdf.read_text(encoding="utf-8", errors="ignore")
            libraries += [Path(p.replace("\\\\", "\\")) for p in re.findall(r'"path"\s+"([^"]+)"', text)]
        candidates += [lib / "steamapps" / "common" / _SIEGE_REPLAYS for lib in libraries]
        candidates.append(Path(program_files) / "Ubisoft" / "Ubisoft Game Launcher" / "games" / _SIEGE_REPLAYS)
    found: list[Path] = []
    for c in candidates:
        if c.is_dir() and not any(c.samefile(f) for f in found):
            found.append(c)

    def latest_match(folder: Path) -> float:
        return max((p.stat().st_mtime for p in folder.iterdir() if p.is_dir()), default=0.0)

    return sorted(found, key=latest_match, reverse=True)  # most recently played first


def load_demo_match() -> dict[str, Any]:
    """Loads the bundled synthetic sample match (see sample_data.py)."""
    from sample_data import SAMPLE_MATCH
    return SAMPLE_MATCH


def raw_shape_preview(raw: dict[str, Any], max_items: int = 3) -> dict[str, Any]:
    """Small, safe-to-render summary of the raw parser JSON for a debug
    panel -- top-level keys plus a peek at the first round's shape, so a
    schema mismatch can be diagnosed from the UI instead of a screenshot."""
    is_multi = bool(isinstance(raw.get("rounds"), list) and raw["rounds"])
    first_round = raw["rounds"][0] if is_multi else raw
    if not isinstance(first_round, dict):
        first_round = {}
    # r6-dissect can emit null for list fields, so `or []` rather than a .get() default
    players = first_round.get("players") or []
    feedback = first_round.get("matchFeedback") or []
    return {
        "top_level_keys": sorted(raw.keys()),
        "shape": "multi-round (folder)" if is_multi else "single-round (file)",
        "num_rounds": len(raw["rounds"]) if is_multi else 1,
        "first_round_keys": sorted(first_round.keys()),
        "map_field": first_round.get("map"),
        "num_players": len(players),
        "num_matchFeedback": len(feedback),
        "sample_matchFeedback": feedback[:max_items],
        "has_stats": bool(first_round.get("stats")),
    }
