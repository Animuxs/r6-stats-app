"""
stats_db.py
===========
A database of the matches you've confirmed: one row per match, per player per
match, and per player per round (Ask, Match History and Build a team read from
it), and the teams built on the Team page, so questions can name them.

Nothing goes in on its own. A match is only added when you confirm it on the
Dashboard, and only the players you pick in it are kept: in Ranked, or a scrim
with someone filling in, a stranger can be on your team, and their numbers would
otherwise count for your team.

Tables (SQLite, in the same file as the season tracker's tables):

    matches        one per match (the replay's matchID): when, map, match type, teams, score,
                   and who recorded the replay ("you")
    match_players  one per player per match: the scoreboard's numbers, EPS rating, won or lost, and the
                   player's Ubisoft account, so a player who changes their name is still one player
    round_players  one per player per round: operator, side, site, kills, died, round won, and the
                   clutch they played as their team's last one alive (won or not)
    team_rounds    one per team per round: side, round won, bomb planted, who won the opening duel,
                   whether the team was ever two or more players down, and whether it then got back
                   to even numbers. Every round of a match counts for both
                   teams, so a player who disconnected doesn't take rounds away from their team.
    rosters        the teams built on the Team page: team name -> players
    player_links   the names you said are one player on Players (a second account, or a name changed before
                   replays said whose account it was)
    match_types    what kind of match each is (Game day, Scrim, Practice...), its stage of the season and
                   the league or tournament it was for, when you've said
    match_notes    what you wrote about a match on Match History:
                   a note and a link to its video. Adding the match again keeps them.
    review_*       copies of the four match tables, for the matches an earlier version added on
                   its own with every player in them. They don't count until you check them on
                   Match History: keep the players you track, or remove the match.
    sync_stamps    when each match, note, type, team, player's goals and player link last changed or was removed,
                   so merging another PC's library (library_sync.py) keeps the newest of each and
                   never brings back what was removed

Every number comes from metrics_engine.compute_match_metrics, exactly what the
scoreboards show. A player's EPS is still worked out against everyone in the
match, picked or not. Adding a match again replaces it (with the players picked
this time), so nothing is ever counted twice.

A player is counted under one key (player_key) wherever they played: the newest of the names they've had,
casefolded. Every name a Ubisoft account played under, and every name linked to one of them, are the same
player, shown by the name they played their latest match under (each match still names them as it did).
"""

from __future__ import annotations

import json

import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator
from urllib.parse import urlsplit

import season_stats
from metrics_engine import compute_match_metrics

SCHEMA = """
CREATE TABLE IF NOT EXISTS matches (
    match_id    TEXT PRIMARY KEY,
    source      TEXT NOT NULL,     -- the replay folder, e.g. Match-2026-09-25_22-55-04-8956
    files       INTEGER NOT NULL,  -- round files it was read from (a match being played gains more)
    played_at   TEXT,              -- local time, "YYYY-MM-DD HH:MM:SS"
    map         TEXT,
    match_type  TEXT,
    team0       TEXT,
    team1       TEXT,
    score0      INTEGER,
    score1      INTEGER,
    rounds      INTEGER NOT NULL,
    recorder    TEXT,              -- who recorded the replay: "you"
    imported_at TEXT NOT NULL,
    regulation  INTEGER            -- rounds before overtime (12 when it's first to 7); 0: the replay doesn't say
);
CREATE INDEX IF NOT EXISTS matches_played_at ON matches (played_at);
CREATE INDEX IF NOT EXISTS matches_source ON matches (source);

CREATE TABLE IF NOT EXISTS match_players (
    match_id        TEXT NOT NULL,
    player_key      TEXT NOT NULL,  -- the player's newest username, casefolded (the module's docstring)
    player          TEXT NOT NULL,  -- their username in this match
    team            INTEGER NOT NULL,
    won             INTEGER,        -- 1 won, 0 lost, NULL a draw
    rounds          INTEGER NOT NULL,
    kills           INTEGER NOT NULL,
    deaths          INTEGER NOT NULL,
    assists         INTEGER NOT NULL,
    headshots       INTEGER NOT NULL,
    entry_kills     INTEGER NOT NULL,
    entry_deaths    INTEGER NOT NULL,
    kost_rounds     INTEGER NOT NULL,
    rounds_survived INTEGER NOT NULL,
    clutches        INTEGER NOT NULL,
    multikills      INTEGER NOT NULL,
    trade_kills     INTEGER NOT NULL,
    traded          INTEGER NOT NULL,  -- deaths a teammate avenged ("dead for trade kill")
    plants          INTEGER NOT NULL,
    defuses         INTEGER NOT NULL,
    rating          REAL NOT NULL,     -- EPS / 100, relative to this match's players
    profile_id      TEXT,              -- their Ubisoft account; '' if the replay doesn't say, NULL if the match
                                       -- was added before data version 8
    PRIMARY KEY (match_id, player_key)
);
CREATE INDEX IF NOT EXISTS match_players_player ON match_players (player_key);

CREATE TABLE IF NOT EXISTS round_players (
    match_id    TEXT NOT NULL,
    round       INTEGER NOT NULL,  -- 1, 2, ... in play order
    player_key  TEXT NOT NULL,
    player      TEXT NOT NULL,
    team        INTEGER NOT NULL,
    side        TEXT,              -- 'attack' or 'defense'
    operator    TEXT,
    site        TEXT,
    won         INTEGER,           -- 1 round won, 0 lost
    kills       INTEGER NOT NULL,
    died        INTEGER NOT NULL,
    headshots   INTEGER NOT NULL,
    assists     INTEGER NOT NULL,
    entry_kill  INTEGER NOT NULL,
    entry_death INTEGER NOT NULL,
    traded      INTEGER NOT NULL,
    trade_kills INTEGER NOT NULL,
    planted     INTEGER NOT NULL,
    defused     INTEGER NOT NULL,
    kost        INTEGER NOT NULL,
    clutch      INTEGER,           -- size of a clutch won (1 = 1v1, ...), NULL if none
    clutch_attempt INTEGER,        -- size of the clutch played, won or lost (1 = 1v1, ...), 0 if none; NULL if
                                   -- the match was added before data version 6
    PRIMARY KEY (match_id, round, player_key)
);
CREATE INDEX IF NOT EXISTS round_players_player ON round_players (player_key);

CREATE TABLE IF NOT EXISTS team_rounds (
    match_id TEXT NOT NULL,
    round    INTEGER NOT NULL,  -- 1, 2, ... in play order
    team     INTEGER NOT NULL,
    side     TEXT,              -- 'attack' or 'defense'
    won      INTEGER,           -- 1 round won, 0 lost, NULL if the replay doesn't say
    planted  INTEGER NOT NULL,  -- the defuser was planted this round (by the attackers)
    man_down INTEGER NOT NULL,  -- this team was two or more players down at some point
    back_to_even INTEGER NOT NULL,  -- ...and then got back to the same number alive as the other team
    opening  INTEGER,           -- the round's first death: 1 the other team's, 0 this team's; NULL no one died
                                -- (or the match was added before data version 5)
    PRIMARY KEY (match_id, round, team)
);

CREATE TABLE IF NOT EXISTS rosters (
    team       TEXT NOT NULL COLLATE NOCASE,
    player     TEXT NOT NULL,
    player_key TEXT NOT NULL,
    PRIMARY KEY (team, player_key)
);

CREATE TABLE IF NOT EXISTS player_links (
    name    TEXT NOT NULL,  -- two usernames counted as one player, casefolded, the first before the second
    same_as TEXT NOT NULL,
    PRIMARY KEY (name, same_as)
);

CREATE TABLE IF NOT EXISTS match_types (
    match_id TEXT PRIMARY KEY,
    type     TEXT NOT NULL DEFAULT '',  -- one of MATCH_TYPES or a team's own; '' for what the replay says
    stage    TEXT NOT NULL DEFAULT '',  -- of the season: one of STAGES or a team's own; '' for none
    event    TEXT NOT NULL DEFAULT ''   -- the league or tournament it was for: never guessed from the date
);

CREATE TABLE IF NOT EXISTS match_notes (
    match_id   TEXT PRIMARY KEY,
    tag        TEXT NOT NULL DEFAULT '',  -- what match_types holds now (before data version 4)
    note       TEXT NOT NULL DEFAULT '',
    vod        TEXT NOT NULL DEFAULT '',  -- a link (http or https) to the match's video
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stats_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS sync_stamps (
    kind    TEXT NOT NULL,              -- one of SYNCED
    key     TEXT NOT NULL,              -- the match id, the team or player casefolded, or a link's two names
    stamp   TEXT NOT NULL,              -- when it last changed, on whichever PC: UTC, sync_time()
    removed INTEGER NOT NULL DEFAULT 0, -- 1: it was taken out then, so a merge doesn't bring it back
    PRIMARY KEY (kind, key)
);
"""


def _insert(table: str, columns: str) -> str:
    """An INSERT naming its columns, so a database made by an earlier version (with a column
    since dropped) still takes new rows."""
    names = columns.split()
    return f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})"


_INSERT_MATCH = _insert("matches", "match_id source files played_at map match_type team0 team1 score0 score1 "
                                   "rounds recorder imported_at regulation")
_INSERT_PLAYER = _insert("match_players", "match_id player_key player team won rounds kills deaths assists "
                                          "headshots entry_kills entry_deaths kost_rounds rounds_survived clutches "
                                          "multikills trade_kills traded plants defuses rating profile_id")
_INSERT_ROUND = _insert("round_players", "match_id round player_key player team side operator site won kills "
                                         "died headshots assists entry_kill entry_death traded trade_kills "
                                         "planted defused kost clutch clutch_attempt")
_INSERT_TEAM_ROUND = _insert("team_rounds", "match_id round team side won planted man_down back_to_even opening")
# 2: team_rounds. 3: only confirmed matches and players; what an earlier version added on its own waits in review_*.
# 4: match_types, filled from the notes' tags. 5: team_rounds.opening (the matches added before have none).
# 6: round_players.clutch_attempt (the same). 7: matches.regulation (NULL in the matches added before).
# 8: match_players.profile_id (the same) and player_links
DATA_VERSION = 8
MATCH_TABLES = ("matches", "match_players", "round_players", "team_rounds")
_PLAYER_TABLES = {"match_players", "round_players"}
# how a round ends once the defuser is down, even when the kill feed missed the plant itself
_PLANTED_ENDINGS = {"DefusedBomb", "DisabledDefuser", "bomb_detonated"}  # the last: the demo match's name
_MATCH_FOLDER_TIME = re.compile(r"Match-(\d{4})-(\d{2})-(\d{2})_(\d{2})-(\d{2})-(\d{2})")


# what kind of match one can be, and which stage of a season it's in (Ask understands them: "my K/D in scrims",
# "our record in playoffs"). A team can type its own of either.
MATCH_TYPES = ("Game day", "Scrim", "Practice", "Ranked", "Casual")
STAGES = ("Preseason", "Regular season", "Group stage", "Round robin", "Swiss stage", "Play-ins", "Playoffs",
          "Playoffs: Round of 16", "Playoffs: Quarterfinals", "Playoffs: Semifinals", "Playoffs: Third place",
          "Playoffs: Finals")
MAX_TYPE = 60
EVENT = "League or tournament"  # what a match's event is called everywhere
# a match's type (what its replay says until you've said), stage and event (or NULL), where `m` is its row in matches
TYPE_SQL = "COALESCE(NULLIF((SELECT type FROM match_types WHERE match_id = m.match_id), ''), m.match_type)"
STAGE_SQL = "NULLIF((SELECT stage FROM match_types WHERE match_id = m.match_id), '')"
EVENT_SQL = "NULLIF((SELECT event FROM match_types WHERE match_id = m.match_id), '')"
MAX_NOTE = 2000  # characters
MAX_VOD = 500
# what a library holds (library() and merge_library()), each with the fields its value has
SYNCED = {"match": (), "note": ("note", "vod"), "type": ("type", "stage", "event"), "team": ("team", "players"),
          "goals": ("goals",), "link": ("names",)}


class NotAdded(ValueError):
    """A match that can't be added, and why (in words to show as they are)."""


class BadLink(ValueError):
    """Two names that can't be counted as one player, and why (in words to show as they are)."""


class BadNote(ValueError):
    """A match note that can't be saved, and why (in words to show as they are)."""


def clean_vod(link: str) -> str:
    """A video link as it's kept: http or https, with a host and no spaces ("" for none). Raises
    BadNote for anything else, so a note never holds a javascript: or file: link to click."""
    link = (link or "").strip()
    if not link:
        return ""
    if not link.lower().startswith(("http://", "https://")):
        link = "https://" + link  # "youtu.be/abc" as people paste it
    try:
        parts = urlsplit(link)
    except ValueError:
        parts = None
    if (parts is None or parts.scheme.lower() not in ("http", "https") or not parts.hostname or "." not in parts.hostname
            or any(c.isspace() for c in link) or len(link) > MAX_VOD):
        raise BadNote("The video link must be a web address, like https://youtu.be/... or https://twitch.tv/....")
    return link


def sync_time() -> str:
    """Now, as a sync stamp: UTC to the microsecond, so stamps from any PC sort in the order they were made."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def default_path() -> Path:
    """The database file: next to the season tracker's (read at call time, so tests can move it)."""
    return Path(season_stats.DEFAULT_DB_PATH)


def played_at_from_folder(source: str) -> str | None:
    """"Match-2026-09-25_22-55-04-8956" -> "2026-09-25 22:55:04" (the game names folders by local time)."""
    found = _MATCH_FOLDER_TIME.search(source)
    if not found:
        return None
    y, mo, d, h, mi, s = found.groups()
    return f"{y}-{mo}-{d} {h}:{mi}:{s}"


def nice_time(stamp: str | None) -> str:
    """"2026-09-25 22:55:04" -> "Sep 25, 10:55 PM" (with the year when it isn't this year)."""
    try:
        d = datetime.strptime(stamp or "", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return stamp or ""
    return f"{nice_day(stamp)}, {d.hour % 12 or 12}:{d:%M} {'AM' if d.hour < 12 else 'PM'}"


def only_matches(alias: str, match_ids: list[str] | None) -> tuple[str, list[str]]:
    """What keeps a query to match_ids: the " AND ... IN (...)" for its WHERE, on the table called `alias`, and its
    parameters. Nothing for None (every match), and no match at all for none."""
    if match_ids is None:
        return "", []
    return f" AND {alias}.match_id IN ({', '.join('?' * len(match_ids)) or 'NULL'})", list(match_ids)


def match_result(row: dict) -> str:
    """"Won 7–5" for a match_players row joined to its match (team, won, score0, score1): the player's own
    result, as every page says it, with the score from their side when there is one."""
    result = {1: "Won", 0: "Lost"}.get(row["won"], "Draw")
    mine, theirs = (row["score0"], row["score1"]) if row["team"] == 0 else (row["score1"], row["score0"])
    return f"{result} {mine}–{theirs}" if mine is not None and theirs is not None else result


def nice_day(stamp: str | None) -> str:
    """"2026-09-25..." -> "Sep 25" (with the year when it isn't this year); "2026-09" -> "Sep 2026"."""
    text = stamp or ""
    try:
        if len(text) == 7:
            return f"{datetime.strptime(text, '%Y-%m'):%b %Y}"
        d = datetime.strptime(text[:10], "%Y-%m-%d")
    except ValueError:
        return text
    return f"{d:%b} {d.day}" + (f", {d.year}" if d.year != datetime.now().year else "")


def _player_rounds(rounds: list[dict[str, Any]], team_of: dict[str, int],
                   stats: dict[str, Any]) -> Iterator[tuple[int, dict[str, Any], str, Any]]:
    """Each player's breakdown of each round they were in, lined up with its round: (its number from 1, the round,
    the player, the breakdown). compute_match_metrics (`stats`) gives each player one per round they were in, in
    play order: the rounds are walked the same way."""
    breakdowns = {name: iter(s.round_breakdown) for name, s in stats.items()}
    for index, rnd in enumerate(rounds, 1):
        for name in [n for n in (rnd.get("players") or team_of) if n in team_of]:
            if (rb := next(breakdowns[name], None)) is not None:
                yield index, rnd, name, rb


def _clutch_size(label: str | None) -> int | None:
    """A clutch's size from its label ("1v3": 3), or None for none."""
    return int(label[-1]) if label else None


def _clutch_attempt(rb: Any) -> int:
    """The size of the clutch a player's round breakdown played, won or lost, or 0 for none."""
    return _clutch_size(rb.clutch_attempt or rb.clutch) or 0


def _none_of(table: str, column: str) -> str:
    """Whether a match (`m`, its row in matches) has rows in `table`, none with `column`: a column a later data
    version added, which its rows were saved without."""
    return (f"(EXISTS (SELECT 1 FROM {table} r WHERE r.match_id = m.match_id) AND NOT EXISTS (SELECT 1 FROM {table} r"
            f" WHERE r.match_id = m.match_id AND r.{column} IS NOT NULL))")


def team_rounds(match: dict[str, Any]) -> list[tuple[int, int, str | None, int | None, int, int, int, int | None]]:
    """(round, team, side, won, planted, man_down, back_to_even, opening) for both teams in every
    round of a match. Man down: while both teams still had someone alive, the team had two or more
    fewer players alive than the other one (from the start, if it began a round short). Back to
    even: after that, the two teams had the same number alive again, both still in the round.
    Opening: the round's first death decides the opening duel, as it does a player's entry kill and
    death (metrics_engine): 1 for the team that didn't lose the player, 0 for the team that did (a
    team kill or a fall too: it's that team that's a player down); None for both when no one died."""
    team_of = {p["name"]: p["team"] for p in match.get("players") or []}
    rows = []
    for index, rnd in enumerate(match.get("rounds") or [], 1):
        present = [n for n in (rnd.get("players") or team_of) if n in team_of]
        alive = {side: {n for n in present if team_of[n] == side} for side in (0, 1)}
        down = {0: False, 1: False}
        even = {0: False, 1: False}
        planted = rnd.get("win_condition") in _PLANTED_ENDINGS

        def check() -> None:
            if alive[0] and alive[1]:  # once a team is wiped out the round is over
                for side in (0, 1):
                    even[side] = even[side] or (down[side] and len(alive[side]) == len(alive[1 - side]))
                    down[side] = down[side] or len(alive[side]) <= len(alive[1 - side]) - 2

        check()
        first = None  # the team that lost the round's first player
        for event in rnd.get("events") or []:
            if event.get("type") == "death" and event.get("actor") in alive[0] | alive[1]:
                first = team_of[event["actor"]] if first is None else first
                alive[team_of[event["actor"]]].discard(event["actor"])
                check()
            elif event.get("type") == "plant":
                planted = True
        attack, winner = rnd.get("attack_team"), rnd.get("winner_team")
        for team in (0, 1):
            rows.append((index, team, None if attack not in (0, 1) else ("attack" if team == attack else "defense"),
                         None if winner not in (0, 1) else int(winner == team), int(planted), int(down[team]),
                         int(even[team]), None if first is None else int(first != team)))
    return rows


class StatsDB:
    """The stats database. Use as a context manager, or call close()."""

    def __init__(self, path: str | Path | None = None):
        path = default_path() if path is None else path
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        # Streamlit may run a session's reruns on different threads; each page opens its own
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._columns: dict[str, list[str]] = {}
        self._names_seen: tuple[tuple[int, int] | None, dict[str, tuple[str, str]]] | None = None  # _names()'
        self._me_seen: tuple[tuple[int, int] | None, str | None] | None = None  # me()'s, kept the same way
        self._adding = 0  # adding_many()s open: who's the same player waits for the last to end
        self._relink = False  # ...and something changed it meanwhile
        with self._conn:
            self._conn.executescript(SCHEMA)
            for table in MATCH_TABLES:  # the same columns as the table it holds matches for
                self._conn.execute(f"CREATE TABLE IF NOT EXISTS review_{table} AS SELECT * FROM {table} WHERE 0")
                # CREATE TABLE ... AS copies no keys: without this, every lookup by match scans the table
                self._conn.execute(f"CREATE INDEX IF NOT EXISTS review_{table}_match ON review_{table} (match_id)")
            data = self._conn.execute("SELECT value FROM stats_meta WHERE key = 'data'").fetchone()
            version = int(data[0]) if data else 0
            # 5 added team_rounds.opening, 6 round_players.clutch_attempt, 7 matches.regulation, 8
            # match_players.profile_id (not to the review_ tables: their matches are from before 3, with none of them)
            for added, table, column, kind in ((5, "team_rounds", "opening", "INTEGER"),
                                               (6, "round_players", "clutch_attempt", "INTEGER"),
                                               (7, "matches", "regulation", "INTEGER"),
                                               (8, "match_players", "profile_id", "TEXT")):
                if version < added and column not in self._table_columns(table):
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
                    del self._columns[table]  # kept for _move: read again, with the new column
            if version < 3:  # filled on its own by an earlier version
                self._hold_unconfirmed()
            if version < 4:
                self._conn.execute("INSERT OR IGNORE INTO match_types SELECT match_id, CASE tag WHEN 'Official' THEN "
                                   "'Game day' ELSE tag END, '', '' FROM match_notes WHERE tag != ''")
            if version < DATA_VERSION:  # only then: every page (and the dock) opens the database
                self._conn.execute("INSERT OR REPLACE INTO stats_meta VALUES ('data', ?)", (str(DATA_VERSION),))

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "StatsDB":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ---------------------------------------------------------- importing ----

    def import_match(self, source: str, match: dict[str, Any], files: int = 0,
                     players: Iterable[str] | None = None) -> str:
        """Add (or replace) a parsed match (parser.parse_match's MatchData) read from the replay
        folder `source`, keeping only `players`' stats (usernames, any case; None keeps everyone);
        returns its match id. Raises NotAdded for a recording with no players (an aborted one),
        when none of `players` played in it, or when another folder already added holds more of
        the same match (folders holding the same match keep the fuller one, in either order)."""
        match_id = str(match.get("match_id") or "")
        if not match_id or match_id == "unknown":
            match_id = f"folder:{source}"
        rounds = match.get("rounds") or []
        if not match.get("players"):
            raise NotAdded("This recording has no players in it (the match was left while loading).")
        other = self._conn.execute("SELECT source, files, rounds FROM matches WHERE match_id = ? AND source != ?",
                                   (match_id, source)).fetchone()
        if other and other["rounds"] > len(rounds):
            raise NotAdded(f"This match is already in your stats from {other['source']}, which has more of it.")
        stats = compute_match_metrics(match)  # EPS against everyone in the match, picked or not
        keep = None if players is None else {p.strip().casefold() for p in players if p.strip()}
        if keep is not None and not any(n.casefold() in keep and s.rounds_played for n, s in stats.items()):
            raise NotAdded("None of the players you picked played in this match.")
        score = list(match.get("final_score") or [0, 0]) + [0, 0]
        team_names = list(match.get("team_names") or []) + ["", ""]

        def kept(name: str) -> bool:
            return keep is None or name.casefold() in keep

        account = {p["name"]: p.get("profile_id") or "" for p in match.get("players", [])}
        player_rows = []
        for name, s in stats.items():
            if not s.rounds_played or not kept(name):
                continue
            won = None if score[0] == score[1] else int(score[s.team] > score[1 - s.team])
            player_rows.append((
                match_id, name.casefold(), name, s.team, won, s.rounds_played, s.kills, s.deaths, s.assists,
                s.headshots, s.entry_kills, s.entry_deaths, s.kost_rounds, s.rounds_survived, s.total_clutches,
                s.multikill_rounds, s.trade_kills, s.trades, s.plants, s.defuses, s.rating, account.get(name, ""),
            ))

        team_of = {p["name"]: p["team"] for p in match.get("players", [])}
        # a replay without each round's picks still shows who played one operator all match
        only_operator = {p["name"]: p["operator_history"][0] for p in match.get("players", [])
                         if len(p.get("operator_history") or []) == 1}
        round_rows = []
        for index, rnd, name, rb in _player_rounds(rounds, team_of, stats):
            if not kept(name):
                continue
            attack, winner, team = rnd.get("attack_team"), rnd.get("winner_team"), team_of[name]
            round_rows.append((
                match_id, index, name.casefold(), name, team,
                None if attack not in (0, 1) else ("attack" if team == attack else "defense"),
                (rnd.get("operators") or only_operator).get(name), rnd.get("site") or None,
                None if winner not in (0, 1) else int(winner == team),
                rb.kills, rb.deaths, rb.headshots, rb.assists, int(rb.entry_kill), int(rb.entry_death),
                int(rb.traded), rb.trade_kills, int(rb.planted), int(rb.defused), int(rb.kost),
                _clutch_size(rb.clutch), _clutch_attempt(rb),
            ))

        now = datetime.now().isoformat(timespec="seconds")
        with self._conn:  # one transaction: a match is either fully in or not at all
            # replace this match, and anything added from the same folder under another id (or the
            # other folder with less of this match), checked or still waiting to be
            for prefix in ("", "review_"):
                old = {r[0] for r in self._conn.execute(
                    f"SELECT match_id FROM {prefix}matches WHERE match_id = ? OR source = ?", (match_id, source))}
                for mid in old | {match_id}:
                    for table in MATCH_TABLES:
                        self._conn.execute(f"DELETE FROM {prefix}{table} WHERE match_id = ?", (mid,))
                self._stamp("match", old - {match_id}, removed=True)
            self._conn.execute(_INSERT_MATCH, (
                match_id, source, files, played_at_from_folder(source) or match.get("played_at"), match.get("map"),
                match.get("match_type"), team_names[0], team_names[1], score[0], score[1], len(rounds),
                match.get("recording_player"), now, match.get("regulation") or 0,
            ))
            self._conn.executemany(_INSERT_PLAYER, player_rows)
            self._conn.executemany(_INSERT_ROUND, round_rows)
            self._conn.executemany(_INSERT_TEAM_ROUND, [(match_id, *row) for row in team_rounds(match)])
            self._stamp("match", [match_id])
            self._link_players()
        return match_id

    def to_fill(self) -> list[dict[str, Any]]:
        """The matches added before what's counted from a replay now was: their rounds' opening duels (data version
        5), their players' clutch attempts (6), their rounds before overtime (7) or their players' Ubisoft accounts
        (8), which fill_in counts from the replay read again. Newest first, each with the replay folder (source) it
        was read from, the round files it was read from (files), and openings, clutch_attempts, overtime and
        accounts: 1 when it has none of them."""
        return self.query(
            "SELECT * FROM (SELECT m.match_id, m.source, m.played_at, m.map, m.files,"
            f" {_none_of('team_rounds', 'opening')}"
            f" AS openings, {_none_of('round_players', 'clutch_attempt')} AS clutch_attempts,"
            f" m.regulation IS NULL AS overtime, {_none_of('match_players', 'profile_id')} AS accounts FROM matches m)"
            " WHERE openings OR clutch_attempts OR overtime OR accounts ORDER BY played_at DESC, match_id")

    def fill_in(self, match_id: str, match: dict[str, Any]) -> int:
        """Count what match `match_id`, one of to_fill(), lacks from its replay read again (parser.parse_match's
        MatchData): its rounds' opening duels, its players' clutch attempts, its rounds before overtime and its
        players' Ubisoft accounts. Nothing else changes: its players, picks and numbers stay as they were confirmed.
        Returns how many of its rounds got something, or 1 when only the match did (its rounds before overtime or
        its players' accounts); 0 when `match` is another match, or the replay has more or fewer rounds now than
        when it was added: its rounds wouldn't line up with the ones saved, and reading it whole again, as Match
        History's Update does, counts these too."""
        if str(match.get("match_id") or "") not in (match_id, "", "unknown"):
            return 0
        saved = self._conn.execute("SELECT rounds FROM matches WHERE match_id = ?", (match_id,)).fetchone()
        if not saved or saved[0] != len(match.get("rounds") or []):
            return 0
        filled = set()
        with self._conn:  # one transaction: all of the match or none
            for index, team, *_, opening in team_rounds(match):
                if opening is not None and self._conn.execute(
                        "UPDATE team_rounds SET opening = ? WHERE match_id = ? AND round = ? AND team = ?"
                        " AND opening IS NULL", (opening, match_id, index, team)).rowcount:
                    filled.add(index)
            if self._conn.execute("SELECT 1 FROM round_players WHERE match_id = ? AND clutch_attempt IS NULL"
                                  " LIMIT 1", (match_id,)).fetchone():  # only then: its players' numbers again
                team_of = {p["name"]: p["team"] for p in match.get("players", [])}
                for index, _, name, rb in _player_rounds(match.get("rounds") or [], team_of,
                                                          compute_match_metrics(match)):
                    if self._conn.execute(  # a clutch won was played: the size saved stays
                            "UPDATE round_players SET clutch_attempt = COALESCE(clutch, ?) WHERE match_id = ?"
                            " AND round = ? AND player = ? AND clutch_attempt IS NULL",
                            (_clutch_attempt(rb), match_id, index, name)).rowcount:
                        filled.add(index)
            regulation = self._conn.execute("UPDATE matches SET regulation = ? WHERE match_id = ? AND regulation IS"
                                            " NULL", (match.get("regulation") or 0, match_id)).rowcount
            before = self._conn.total_changes
            self._conn.executemany(  # '' for one the replay doesn't say, so it isn't asked for again
                "UPDATE match_players SET profile_id = ? WHERE match_id = ? AND player = ? AND profile_id IS NULL",
                [(p.get("profile_id") or "", match_id, p["name"]) for p in match.get("players") or []])
            accounts = self._conn.total_changes - before
            if filled or regulation or accounts:
                self._stamp("match", [match_id])
            if accounts:
                self._link_players()
        return len(filled) or int(bool(regulation or accounts))

    def remove_match(self, *match_ids: str) -> None:
        """Take matches out of your stats (or out of the ones waiting to be checked), and their
        types and notes, all at once."""
        ids = [(match_id,) for match_id in match_ids]
        with self._conn:
            for prefix in ("", "review_"):
                for table in MATCH_TABLES:
                    self._conn.executemany(f"DELETE FROM {prefix}{table} WHERE match_id = ?", ids)
            for table in ("match_types", "match_notes"):
                self._conn.executemany(f"DELETE FROM {table} WHERE match_id = ?", ids)
            self._stamp("match", match_ids, removed=True)
            self._link_players()  # a player's newest name may have gone with them

    # -------------------------------------------------------------- types ----

    def set_type(self, match_ids: Iterable[str], kind: str | None = None, stage: str | None = None,
                 event: str | None = None) -> None:
        """Say what kind of match these are ("" for what their replays say), their stage of the season and
        the league or tournament they were for ("" for none); None leaves one as it is. Raises BadNote for
        a name that's too long."""
        match_ids, chosen = list(match_ids), []
        for name, known in ((kind, (*MATCH_TYPES, *self.types())), (stage, (*STAGES, *self.stages())),
                            (event, self.events())):
            if name is None:
                chosen.append(None)
                continue
            name = " ".join(name.split())
            if len(name) > MAX_TYPE:
                raise BadNote(f"Keep a match type, stage, league or tournament to {MAX_TYPE} characters.")
            # "game day" typed again is the same one
            chosen.append(next((k for k in known if k.casefold() == name.casefold()), name))
        with self._conn:
            # named, as each is used twice (numbered ones from a tuple stop working in Python 3.14)
            self._conn.executemany("INSERT INTO match_types VALUES (:id, COALESCE(:type, ''), COALESCE(:stage, ''), "
                                   "COALESCE(:event, '')) ON CONFLICT DO UPDATE SET type = COALESCE(:type, type), "
                                   "stage = COALESCE(:stage, stage), event = COALESCE(:event, event)",
                                   [dict(zip(("type", "stage", "event"), chosen), id=match_id) for match_id in match_ids])
            self._stamp("type", match_ids)

    def _in_use(self, sql: str, order: tuple[str, ...]) -> list[str]:
        found = {r[0] for r in self._conn.execute(f"SELECT DISTINCT {sql} FROM matches m") if r[0]}
        return sorted(found, key=lambda v: (order.index(v) if v in order else len(order), v.casefold()))

    def types(self) -> list[str]:
        """The types your matches have, in MATCH_TYPES' order."""
        return self._in_use(TYPE_SQL, MATCH_TYPES)

    def kind(self, match_id: str) -> list[str]:
        """What you said match `match_id` was: the type, stage and league or tournament set for it, in that order
        (only the ones set; [] for none, or for a match not in your stats)."""
        row = self._conn.execute("SELECT type, stage, event FROM match_types WHERE match_id = ?", (match_id,)).fetchone()
        return [v for v in (row or ()) if v]

    def stages(self) -> list[str]:
        """The stages your matches have, in the order a season plays them."""
        return self._in_use(STAGE_SQL, STAGES)

    def events(self) -> list[str]:
        """The leagues and tournaments your matches were for."""
        return self._in_use(EVENT_SQL, ())

    # -------------------------------------------------------------- notes ----

    def save_note(self, match_id: str, note: str = "", vod: str = "") -> None:
        """Keep a match's note and video link (replacing what it had; both empty clears it). Raises
        BadNote for a match that isn't in your stats, a note that's too long, or a link that isn't a
        web address."""
        note = (note or "").strip()
        if len(note) > MAX_NOTE:
            raise BadNote(f"Keep the note under {MAX_NOTE} characters.")
        vod = clean_vod(vod)
        if not self._conn.execute("SELECT 1 FROM matches WHERE match_id = ?", (match_id,)).fetchone():
            raise BadNote("That match isn't in your stats anymore.")
        with self._conn:
            if note or vod:
                self._conn.execute("INSERT OR REPLACE INTO match_notes VALUES (?, '', ?, ?, ?)",
                                   (match_id, note, vod, datetime.now().isoformat(timespec="seconds")))
            else:
                self._conn.execute("DELETE FROM match_notes WHERE match_id = ?", (match_id,))
            self._stamp("note", [match_id], removed=not (note or vod))

    # -------------------------------------------------------------- goals ----

    def _every_goal(self) -> dict[str, Any]:
        """{casefolded player: {stat key: target}}: every player's goals (kept in stats_meta, like the data
        version), {} for a damaged setting, never a page down over one."""
        row = self._conn.execute("SELECT value FROM stats_meta WHERE key = 'goals'").fetchone()
        try:
            every = json.loads(row["value"]) if row else {}
        except ValueError:
            every = {}
        return every if isinstance(every, dict) else {}

    def _goal_keys(self, key: str) -> list[str]:
        """Where a player's goals can be: under their key, or under another name of theirs (set before it was one)."""
        return [key, *(folded for folded, (_, k) in self._names().items() if k == key and folded != key)]

    def goals(self, player: str) -> dict[str, float]:
        """A player's goals, set under any name they played under: {stat key: target} (Players sets them). For a stat
        with a goal under two names, the one under their key."""
        every, found = self._every_goal(), {}
        for key in reversed(self._goal_keys(self.key_of(player))):
            if isinstance(mine := every.get(key), dict):
                found.update((k, float(v)) for k, v in mine.items() if isinstance(v, (int, float)))
        return found

    def save_goal(self, player: str, stat: str, target: float | None) -> None:
        """Set a player's goal for a stat, or clear it with None. They're kept under the player's key: any set under
        another name of theirs move with them."""
        key, every, mine = self.key_of(player), self._every_goal(), self.goals(player)
        if target is None:
            mine.pop(stat, None)
        else:
            mine[stat] = float(target)
        moved = [k for k in self._goal_keys(key)[1:] if every.pop(k, None) is not None]
        every.pop(key, None)
        if mine:
            every[key] = mine
        with self._conn:
            self._conn.execute("INSERT OR REPLACE INTO stats_meta VALUES ('goals', ?)", (json.dumps(every),))
            self._stamp("goals", [key], removed=not mine)
            self._stamp("goals", moved, removed=True)

    def notes(self) -> dict[str, dict[str, str]]:
        """{match_id: {"note", "vod"}} for every match in your stats with a note."""
        rows = self._conn.execute("SELECT n.match_id, n.note, n.vod FROM match_notes n JOIN matches m "
                                  "ON m.match_id = n.match_id WHERE n.note != '' OR n.vod != ''")
        return {r["match_id"]: {"note": r["note"], "vod": r["vod"]} for r in rows}

    def added(self, source: str) -> dict[str, Any] | None:
        """The match added from the replay folder `source` (its matches row, and the players kept
        in it as "players": [usernames]), or None if it isn't in your stats."""
        row = self._conn.execute("SELECT * FROM matches WHERE source = ?", (source,)).fetchone()
        if not row:
            return None
        found = dict(row)
        found["players"] = [r["player"] for r in self._conn.execute(
            "SELECT player FROM match_players WHERE match_id = ? ORDER BY team, player COLLATE NOCASE",
            (row["match_id"],))]
        return found

    def copy_of(self, match_id: str) -> dict[str, Any] | None:
        """Match `match_id` as your stats hold it, checked or still waiting to be: the replay folder it was added from,
        its round files and rounds, whether it's waiting, and the players counted from it (none while it waits)
        ({"source", "files", "rounds", "waiting", "players"}); None when it isn't in your stats."""
        for prefix in ("", "review_"):
            row = self._conn.execute(f"SELECT source, files, rounds FROM {prefix}matches WHERE match_id = ?",
                                     (match_id,)).fetchone()
            if row:
                players = [] if prefix else [r[0] for r in self._conn.execute(
                    "SELECT player FROM match_players WHERE match_id = ?", (match_id,))]
                return dict(row, waiting=bool(prefix), players=players)
        return None

    def round_files(self) -> list[dict[str, Any]]:
        """Every match's replay folder, the round files it was read from, its rounds and the score its replay ends on,
        newest first: what Match History goes by to find matches missing rounds."""
        return self.query("SELECT match_id, source, files, rounds, score0, score1, played_at, map, team0, team1"
                          " FROM matches ORDER BY played_at DESC, match_id")

    def players_by_match(self) -> dict[str, list[str]]:
        """{match id: the players kept in it}, each match's in team order."""
        found: dict[str, list[str]] = {}
        for r in self._conn.execute("SELECT match_id, player FROM match_players "
                                    "ORDER BY match_id, team, player COLLATE NOCASE"):
            found.setdefault(r["match_id"], []).append(r["player"])
        return found

    # ----------------------------------------------- waiting to be checked ----

    def _table_columns(self, table: str) -> list[str]:
        if table not in self._columns:
            self._columns[table] = [r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})")]
        return self._columns[table]

    def _move(self, match_id: str, to_review: bool, players: set[str] | None = None) -> None:
        """Move a match between the stats and the matches waiting to be checked, with only the
        rows of `players` (casefolded usernames; None: all of them). Call inside a transaction."""
        for table in MATCH_TABLES:
            source, target = (table, f"review_{table}") if to_review else (f"review_{table}", table)
            columns = ", ".join(c for c in self._table_columns(target) if c in self._table_columns(source))
            where, params = "match_id = ?", [match_id]
            if players is not None and table in _PLAYER_TABLES:
                where += f" AND player_key IN ({', '.join('?' * len(players))})"
                params += sorted(players)
            self._conn.execute(f"DELETE FROM {target} WHERE match_id = ?", (match_id,))
            self._conn.execute(f"INSERT INTO {target} ({columns}) SELECT {columns} FROM {source} WHERE {where}",
                               params)
            self._conn.execute(f"DELETE FROM {source} WHERE match_id = ?", (match_id,))

    def _hold_unconfirmed(self) -> None:
        """Once, on opening a database an earlier version filled on its own: its matches have every
        player in them, so they wait to be checked. A match saved to a season was confirmed there:
        it stays, with just the players saved from it."""
        saved: dict[str, set[str]] = {}
        if self._conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'logged_rounds'").fetchone():
            for r in self._conn.execute("SELECT DISTINCT match_id, username FROM logged_rounds"):
                saved.setdefault(r[0], set()).add(r[1].casefold())
        for (match_id,) in self._conn.execute("SELECT match_id FROM matches").fetchall():
            keep = saved.get(match_id, set())
            found = self._conn.execute(
                f"SELECT COUNT(*) FROM match_players WHERE match_id = ? AND player_key IN ({', '.join('?' * len(keep))})",
                (match_id, *keep)).fetchone()[0] if keep else 0
            if not found:
                self._move(match_id, to_review=True)
                continue
            for table in _PLAYER_TABLES:
                self._conn.execute(f"DELETE FROM {table} WHERE match_id = ? AND player_key NOT IN "
                                   f"({', '.join('?' * len(keep))})", (match_id, *keep))

    def to_check(self) -> list[dict[str, Any]]:
        """The matches an earlier version added on its own, newest first, each with its players as
        "players": [(username, team)]. They don't count until they're confirmed or removed."""
        rows = self.query("SELECT * FROM review_matches ORDER BY played_at DESC, match_id")
        players: dict[str, list[tuple[str, int]]] = {}
        for r in self._conn.execute("SELECT match_id, player, team FROM review_match_players "
                                    "ORDER BY team, player COLLATE NOCASE"):
            players.setdefault(r["match_id"], []).append((r["player"], r["team"]))
        for row in rows:
            row["players"] = players.get(row["match_id"], [])
        return rows

    def _checked_keep(self, match_id: str, players: Iterable[str]) -> set[str]:
        """`players` casefolded, if any of them played in a match waiting to be checked; else NotAdded."""
        keep = {p.strip().casefold() for p in players if p.strip()}
        if not keep:
            raise NotAdded("Pick at least one player to keep.")
        found = self._conn.execute(
            f"SELECT COUNT(*) FROM review_match_players WHERE match_id = ? AND player_key IN "
            f"({', '.join('?' * len(keep))})", (match_id, *sorted(keep))).fetchone()[0]
        if not found:
            raise NotAdded("None of those players played in this match.")
        return keep

    def confirm_checked(self, match_id: str, players: Iterable[str]) -> None:
        """Count a match that was waiting to be checked, with only `players`' stats kept."""
        keep = self._checked_keep(match_id, players)
        with self._conn:
            self._move(match_id, to_review=False, players=keep)
            self._stamp("match", [match_id])
            self._link_players()

    def keep_recorders(self) -> tuple[int, int]:
        """Count every match waiting to be checked with just the player who recorded it (you), all
        at once; returns (kept, left), left being the ones you weren't in, still waiting."""
        kept = left = 0
        with self._conn:
            for row in self._conn.execute("SELECT match_id, recorder FROM review_matches").fetchall():
                try:
                    keep = self._checked_keep(row["match_id"], [row["recorder"] or ""])
                except NotAdded:
                    left += 1
                    continue
                self._move(row["match_id"], to_review=False, players=keep)
                self._stamp("match", [row["match_id"]])
                kept += 1
            if kept:
                self._link_players()
        return kept, left

    # ------------------------------------------------------------ rosters ----

    def save_roster(self, team: str, players: list[str]) -> None:
        """Keep a team built on the Team page (replacing an earlier one with the same name)."""
        team = team.strip()
        with self._conn:
            self._conn.execute("DELETE FROM rosters WHERE team = ?", (team,))
            self._conn.executemany("INSERT OR IGNORE INTO rosters VALUES (?, ?, ?)",
                                   [(team, p.strip(), p.strip().casefold()) for p in players if p.strip()])
            self._stamp("team", [team.casefold()])

    def delete_roster(self, team: str) -> None:
        with self._conn:
            self._conn.execute("DELETE FROM rosters WHERE team = ?", (team,))
            self._stamp("team", [team.strip().casefold()], removed=True)

    def _saved_rosters(self) -> dict[str, list[str]]:
        """{team: [players]} as they were saved."""
        found: dict[str, list[str]] = {}
        for r in self._conn.execute("SELECT team, player FROM rosters ORDER BY team COLLATE NOCASE, rowid"):
            found.setdefault(r["team"], []).append(r["player"])
        return found

    def rosters(self) -> dict[str, list[str]]:
        """{team: [players]} in the order they were saved, a player who has changed their name since by their
        newest one."""
        return {team: list(dict.fromkeys(map(self.shown_name, players)))
                for team, players in self._saved_rosters().items()}

    # ------------------------------------------------------------ syncing ----

    def _stamp(self, kind: str, keys: Iterable[str], removed: bool = False) -> None:
        """Note that these records of `kind` (one of SYNCED) changed, or were removed, now: what merging a library
        goes by. Call inside the change's transaction."""
        stamp = sync_time()
        self._conn.executemany("INSERT OR REPLACE INTO sync_stamps VALUES (?, ?, ?, ?)",
                               [(kind, key, stamp, int(removed)) for key in keys])

    def last_change(self) -> str:
        """The stamp of the latest change to anything a library holds ("" for none since syncing came)."""
        return self._conn.execute("SELECT COALESCE(MAX(stamp), '') FROM sync_stamps").fetchone()[0]

    def _records(self) -> dict[str, dict[str, dict[str, Any]]]:
        """{kind: {key: value}} for what's here now: a match's value is {"rounds", "players"} (its players as its
        replay names them, sorted: the same on every PC, whatever each counts them as), the others' their SYNCED
        fields."""
        found: dict[str, dict[str, dict[str, Any]]] = {kind: {} for kind in SYNCED}
        for r in self._conn.execute("SELECT m.match_id, m.rounds, (SELECT group_concat(player, ',') FROM"
                                    " (SELECT player FROM match_players p WHERE p.match_id = m.match_id"
                                    " ORDER BY player)) AS players FROM matches m"):
            found["match"][r["match_id"]] = {"rounds": r["rounds"], "players": r["players"] or ""}
        for r in self._conn.execute("SELECT match_id, note, vod FROM match_notes WHERE note != '' OR vod != ''"):
            found["note"][r["match_id"]] = {"note": r["note"], "vod": r["vod"]}
        for r in self._conn.execute("SELECT match_id, type, stage, event FROM match_types"):
            found["type"][r["match_id"]] = {"type": r["type"], "stage": r["stage"], "event": r["event"]}
        for team, players in self._saved_rosters().items():
            found["team"][team.casefold()] = {"team": team, "players": players}
        for player, goals in self._every_goal().items():
            if isinstance(goals, dict) and goals:
                found["goals"][player] = {"goals": goals}
        for pair in self.links():
            found["link"]["\n".join(pair)] = {"names": list(pair)}
        return found

    def _versions(self) -> dict[str, dict[str, dict[str, Any]]]:
        """{kind: {key: {"stamp", "removed", **value}}}: what's here (stamped "" if it's from before syncing came),
        and what was removed and when."""
        versions = {kind: {key: {"stamp": "", "removed": False, **value} for key, value in records.items()}
                    for kind, records in self._records().items()}
        for r in self._conn.execute("SELECT kind, key, stamp, removed FROM sync_stamps"):
            if r["kind"] not in versions:
                continue
            if r["key"] in versions[r["kind"]]:
                versions[r["kind"]][r["key"]]["stamp"] = r["stamp"]
            elif r["removed"]:  # a stamp of something no longer here that wasn't removed: its match was
                versions[r["kind"]][r["key"]] = {"stamp": r["stamp"], "removed": True}
        return versions

    def library(self) -> dict[str, Any]:
        """Everything here that's yours to keep, for another PC to merge (library_sync writes it to a file): each
        kind of SYNCED as {key: {"stamp", "removed", **its fields}}, a match's fields being its rows in each of
        MATCH_TABLES (as lists, in the order of "columns"). The matches waiting to be checked stay here."""
        library: dict[str, Any] = self._versions()
        library["columns"] = {table: self._table_columns(table) for table in MATCH_TABLES}
        matches = library["match"]
        for table in MATCH_TABLES:
            for row in self._conn.execute(f"SELECT * FROM {table}"):
                if row["match_id"] in matches:
                    matches[row["match_id"]].setdefault(table, []).append(list(row))
        for value in matches.values():
            value.pop("rounds", None)
            value.pop("players", None)
        return library

    @staticmethod
    def _newer(mine: dict[str, Any] | None, theirs: dict[str, Any], rank: tuple, their_rank: tuple) -> bool:
        """Whether their version of a record wins over mine (None: I've never had it). Two copies here: the one
        ranked higher; else the one stamped later, removed or not (still here on a tie)."""
        if mine is None:
            return True
        if not mine["removed"] and not theirs["removed"]:
            return their_rank > rank
        return (theirs["stamp"], not theirs["removed"]) > (mine["stamp"], not mine["removed"])

    def merge_library(self, library: dict[str, Any]) -> dict[str, int]:
        """Merge another PC's library (library() there, checked by library_sync.read) into this one, all of it or
        none; returns how many of each kind of SYNCED changed here, and "removed": the matches taken out. Safe to
        repeat, in any order: of two copies of a match the one with more rounds wins (a match being played gains
        them), then the one changed last; of anything else, the one changed last; something removed stays
        removed unless it was added again after. Exact ties go to the copy with more players, then the larger
        value, so every PC that merged the same libraries ends up with the same."""
        mine = self._versions()
        changed = dict.fromkeys(SYNCED, 0) | {"removed": 0}
        theirs_columns = library.get("columns") or {}
        inserts = {}
        for table in MATCH_TABLES:  # only this version's own column names ever reach the SQL
            given = list(theirs_columns.get(table) or [])
            common = [c for c in self._table_columns(table) if c in given and c != "match_id"]
            inserts[table] = (_insert(table, " ".join(["match_id", *common])), [given.index(c) for c in common])

        def match_rank(version: dict[str, Any] | None) -> tuple:
            if version is None or version["removed"]:
                return ()
            players = version["players"]
            return version["rounds"], version["stamp"], players.count(",") + bool(players), players

        player_at = theirs_columns["match_players"].index("player") if "match_players" in theirs_columns else 0
        rounds_at = theirs_columns["matches"].index("rounds") if "matches" in theirs_columns else 0
        with self._conn:
            for match_id, theirs in library.get("match", {}).items():
                here = mine["match"].get(match_id)
                if not theirs["removed"]:  # ranked as mine are: by rounds, then stamp, then players
                    theirs = {**theirs, "rounds": theirs["matches"][0][rounds_at], "players": ",".join(
                        sorted(str(r[player_at]) for r in theirs.get("match_players", [])))}
                if not self._newer(here, theirs, match_rank(here), match_rank(theirs)):
                    continue
                for prefix in ("", "review_"):
                    for table in MATCH_TABLES:
                        self._conn.execute(f"DELETE FROM {prefix}{table} WHERE match_id = ?", (match_id,))
                if theirs["removed"]:
                    for table in ("match_types", "match_notes"):
                        self._conn.execute(f"DELETE FROM {table} WHERE match_id = ?", (match_id,))
                    changed["removed"] += bool(here and not here["removed"])
                else:
                    for table in MATCH_TABLES:
                        sql, at = inserts[table]
                        self._conn.executemany(sql, [(match_id, *(row[i] for i in at)) for row in theirs.get(table, [])])
                    changed["match"] += 1
                self._conn.execute("INSERT OR REPLACE INTO sync_stamps VALUES ('match', ?, ?, ?)",
                                   (match_id, theirs["stamp"], int(theirs["removed"])))
            present = {r[0] for r in self._conn.execute("SELECT match_id FROM matches")}
            goals = None
            for kind in ("note", "type", "team", "goals", "link"):

                def rank(version: dict[str, Any] | None, fields: tuple[str, ...] = SYNCED[kind]) -> tuple:
                    if version is None or version["removed"]:
                        return ()
                    return version["stamp"], json.dumps([version.get(f) for f in fields], sort_keys=True)

                for key, theirs in library.get(kind, {}).items():
                    here = mine[kind].get(key)
                    if kind in ("note", "type") and key not in present:
                        continue  # its match isn't here (removed, or kept out): neither is what was said of it
                    if not self._newer(here, theirs, rank(here), rank(theirs)):
                        continue
                    if kind == "goals":
                        goals = self._every_goal() if goals is None else goals
                        goals.pop(key, None)
                        if not theirs["removed"]:
                            goals[key] = theirs["goals"]
                    elif kind == "team":
                        # by its name here as well: NOCASE only matches A-Z in either case, not "É" with "é"
                        self._conn.execute("DELETE FROM rosters WHERE team IN (?, ?)",
                                           (key, (here or {}).get("team") or key))
                        if not theirs["removed"]:
                            self._conn.executemany("INSERT OR IGNORE INTO rosters VALUES (?, ?, ?)",
                                                   [(theirs["team"], p, p.casefold()) for p in theirs["players"]])
                    elif kind == "link":
                        self._conn.execute("DELETE FROM player_links WHERE name = ? AND same_as = ?", key.split("\n"))
                        if not theirs["removed"]:
                            self._conn.execute("INSERT INTO player_links VALUES (?, ?)", key.split("\n"))
                    elif theirs["removed"]:
                        self._conn.execute(f"DELETE FROM match_{kind}s WHERE match_id = ?", (key,))
                    elif kind == "note":
                        self._conn.execute("INSERT OR REPLACE INTO match_notes VALUES (?, '', ?, ?, ?)",
                                           (key, theirs["note"], theirs["vod"],
                                            datetime.now().isoformat(timespec="seconds")))
                    else:
                        self._conn.execute("INSERT OR REPLACE INTO match_types VALUES (?, ?, ?, ?)",
                                           (key, theirs["type"], theirs["stage"], theirs["event"]))
                    self._conn.execute("INSERT OR REPLACE INTO sync_stamps VALUES (?, ?, ?, ?)",
                                       (kind, key, theirs["stamp"], int(theirs["removed"])))
                    changed[kind] += 1
            if goals is not None:
                self._conn.execute("INSERT OR REPLACE INTO stats_meta VALUES ('goals', ?)", (json.dumps(goals),))
            if changed["match"] or changed["removed"] or changed["link"]:
                self._link_players()
        return changed

    # ------------------------------------------------------------ reading ----

    def query(self, sql: str, params: tuple | list | dict = ()) -> list[dict[str, Any]]:
        return [dict(r) for r in self._conn.execute(sql, params)]

    def summary(self) -> dict[str, Any]:
        """How much is in the database: matches, players, and the first and last match."""
        row = self._conn.execute(
            "SELECT COUNT(*) AS matches, MIN(played_at) AS first, MAX(played_at) AS last FROM matches"
        ).fetchone()
        players = self._conn.execute("SELECT COUNT(DISTINCT player_key) FROM match_players").fetchone()[0]
        return {"matches": row["matches"], "players": players, "first": row["first"], "last": row["last"]}

    def me(self) -> str | None:
        """The player who recorded most of the replays (by any name they've had): the app's user, by their newest
        name."""
        if getattr(self, 'viewer', None):
            # A selected team profile changes the viewing perspective, never replay ownership.
            return self.shown_name(self.viewer)
        changed = self._version()  # every page asks, some for each upcoming opponent: worked out once a change
        if changed is None or self._me_seen is None or self._me_seen[0] != changed:
            recorded: dict[str, tuple[int, str, str]] = {}  # player key: (replays, the last one's time, a name)
            for r in self._conn.execute("SELECT recorder, COUNT(*) AS n, MAX(COALESCE(played_at, '')) AS last"
                                        " FROM matches WHERE recorder IS NOT NULL GROUP BY recorder"):
                n, last, name = recorded.get(key := self.key_of(r["recorder"]), (0, "", r["recorder"]))
                recorded[key] = (n + r["n"], max(last, r["last"]), name)
            self._me_seen = (changed, self.shown_name(max(recorded.values())[2]) if recorded else None)
        return self._me_seen[1]

    def players(self) -> dict[str, str]:
        """{player_key: username as last seen} for everyone in the database: a player's newest name."""
        found: dict[str, str] = {}
        for r in self._conn.execute("SELECT mp.player_key, mp.player FROM match_players mp JOIN matches m"
                                    " USING (match_id) ORDER BY m.played_at"):
            # later matches overwrite earlier spellings; a name they had before, only until there's one of the newest
            if r["player"].casefold() == r["player_key"] or r["player_key"] not in found:
                found[r["player_key"]] = r["player"]
        return found

    # ----------------------------------------------------- who's who ----

    def _version(self) -> tuple[int, int] | None:
        """Changes whenever the database does, on this connection or another one. None during a change not yet
        saved: undoing it leaves both counts as they were, so nothing read meanwhile may be kept."""
        if self._conn.in_transaction:
            return None
        return self._conn.execute("PRAGMA data_version").fetchone()[0], self._conn.total_changes

    def _names(self) -> dict[str, tuple[str, str]]:
        """{every username played under, casefolded: (that name as last seen, the key of the player it's counted
        for)}. Kept until the database changes, here or on another connection to it."""
        changed = self._version()
        if changed is None or self._names_seen is None or self._names_seen[0] != changed:
            found = {r["player"].casefold(): (r["player"], r["player_key"]) for r in self._conn.execute(
                "SELECT mp.player, mp.player_key, MAX(COALESCE(m.played_at, '')) AS last FROM match_players mp"
                " JOIN matches m USING (match_id) GROUP BY mp.player, mp.player_key ORDER BY last")}
            self._names_seen = (changed, found)
        return self._names_seen[1]

    def key_of(self, name: str) -> str:
        """The player key a username (any case, any name the player has had) is counted under; a name that isn't in
        your stats, casefolded."""
        folded = name.strip().casefold()
        return self._names().get(folded, ("", folded))[1]

    def keys_of(self, names: Iterable[str]) -> list[str]:
        """key_of each of these usernames, once each, in order (blank ones left out)."""
        return list(dict.fromkeys(self.key_of(n) for n in names if n and n.strip()))

    def shown_name(self, name: str) -> str:
        """The name a player (by any name they've had, any case) is shown by: their newest, as last seen; a name
        that isn't in your stats as it is."""
        names, key = self._names(), self.key_of(name)
        return names[key][0] if key in names else name.strip()

    def as_seen(self, name: str) -> str:
        """A username (any case) as it was last seen in a match, whoever it's counted for; one that isn't in your stats
        as it is."""
        return self._names().get(name.strip().casefold(), (name.strip(), ""))[0]

    def names_of(self, player: str) -> list[str]:
        """Every name a player (by any of them, any case) played under: the one they're shown by first, then the
        others from the last played."""
        key = self.key_of(player)
        others = [name for folded, (name, k) in reversed(self._names().items()) if k == key and folded != key]
        return [self.shown_name(player), *others]

    def other_names(self) -> dict[str, str]:
        """{name: player key} for every name a player played under that isn't the one they're shown by: one they
        changed, or one said to be theirs on Players."""
        return {name: key for folded, (name, key) in self._names().items() if folded != key}

    def accounts(self, profile_ids: Iterable[str]) -> dict[str, str]:
        """{Ubisoft account: the key of the player it's counted for} for those of these accounts in your stats."""
        ids = sorted({i for i in profile_ids if i})
        if not ids:
            return {}
        return {r[0]: r[1] for r in self._conn.execute(
            f"SELECT profile_id, player_key FROM match_players WHERE profile_id IN ({', '.join('?' * len(ids))})"
            " GROUP BY profile_id", ids)}

    def links(self) -> list[tuple[str, str]]:
        """The usernames said to be one player on Players, each pair casefolded, in order."""
        return [(r[0], r[1]) for r in self._conn.execute("SELECT name, same_as FROM player_links ORDER BY 1, 2")]

    def link_players(self, name: str, same_as: str) -> None:
        """Count two usernames as one player (a second account, or a name changed before replays said whose
        account it was), with every name either has had, shown by the newest. Raises BadLink for a name that isn't
        in your stats, two names counted as one already, or two that played in the same match."""
        names = self._names()
        a, b = sorted((name.strip().casefold(), same_as.strip().casefold()))
        if a not in names or b not in names:
            raise BadLink("Pick two players in your stats.")
        (first, a_key), (second, b_key) = names[a], names[b]
        if a_key == b_key:
            raise BadLink(f"{first} and {second} are already counted as one player.")
        if self._conn.execute("SELECT 1 FROM match_players x JOIN match_players y USING (match_id)"
                              " WHERE x.player_key = ? AND y.player_key = ? LIMIT 1", (a_key, b_key)).fetchone():
            raise BadLink(f"{first} and {second} played in the same match, so they're two players.")
        with self._conn:
            self._conn.execute("INSERT OR IGNORE INTO player_links VALUES (?, ?)", (a, b))
            self._stamp("link", [f"{a}\n{b}"])
            self._link_players()

    def unlink_players(self, name: str, same_as: str) -> None:
        """Stop counting two usernames linked by link_players as one player (whatever else links them stays)."""
        a, b = sorted((name.strip().casefold(), same_as.strip().casefold()))
        with self._conn:
            if self._conn.execute("DELETE FROM player_links WHERE name = ? AND same_as = ?", (a, b)).rowcount:
                self._stamp("link", [f"{a}\n{b}"], removed=True)
                self._link_players()

    @contextmanager
    def adding_many(self) -> Iterator[None]:
        """Add or update many matches in a row (import_match in a loop): who's the same player is worked out once,
        when the last of them is in, not after each."""
        self._adding += 1
        try:
            yield
        finally:
            self._adding -= 1
            if not self._adding and self._relink:
                with self._conn:
                    self._link_players()

    def _link_players(self) -> None:
        """Count every name a Ubisoft account played under, and every name linked to one of them, as one player:
        each of their rows keyed by the name they played their latest match under (by the name, on a tie),
        casefolded. Two accounts that played under the same name are one player, as before accounts were counted.
        Call inside the change's transaction; in adding_many(), it waits for the last one to end."""
        if self._adding:
            self._relink = True
            return
        self._relink = False
        rows = self._conn.execute(
            "SELECT mp.player, mp.player_key, mp.profile_id, MAX(COALESCE(m.played_at, '')) AS last FROM match_players"
            " mp JOIN matches m USING (match_id) GROUP BY mp.player, mp.player_key, mp.profile_id").fetchall()
        head: dict[str, str] = {}  # each name (casefolded) -> another of the same player's, up to the one for them all

        def find(name: str) -> str:
            while (up := head.setdefault(name, name)) != name:
                head[name] = name = head.setdefault(up, up)
            return name

        last: dict[str, str] = {}
        first_name: dict[str, str] = {}  # each account -> a name it played under
        for r in rows:
            name = r["player"].casefold()
            last[name] = max(last.get(name, ""), r["last"])
            find(name)
            if r["profile_id"]:
                head[find(name)] = find(first_name.setdefault(r["profile_id"], name))
        for a, b in self.links():
            if a in last and b in last:
                head[find(a)] = find(b)
        newest: dict[str, str] = {}
        for name in last:
            group = find(name)
            if group not in newest or (last[name], name) > (last[newest[group]], newest[group]):
                newest[group] = name
        moves = sorted({(newest[find(r["player"].casefold())], r["player"]) for r in rows
                        if r["player_key"] != newest[find(r["player"].casefold())]})
        for table in _PLAYER_TABLES:  # OR IGNORE: two names linked by hand that both played in a match stay two there
            self._conn.executemany(f"UPDATE OR IGNORE {table} SET player_key = ? WHERE player = ?", moves)

    def distinct(self, column: str) -> list[str]:
        """Every value of matches.map / matches.match_type / round_players.operator / .site in the data."""
        table = {"map": "matches", "match_type": "matches",
                 "operator": "round_players", "site": "round_players"}[column]
        rows = self._conn.execute(f"SELECT DISTINCT {column} FROM {table} WHERE {column} IS NOT NULL ORDER BY 1")
        return [r[0] for r in rows]

    def most_played(self, column: str, limit: int = 8) -> list[str]:
        """The values of matches.map / round_players.operator / .site seen most often, most first."""
        table = {"map": "matches", "operator": "round_players", "site": "round_players"}[column]
        rows = self._conn.execute(f"SELECT {column} FROM {table} WHERE {column} IS NOT NULL GROUP BY {column} "
                                  "ORDER BY COUNT(*) DESC LIMIT ?", (limit,))
        return [r[0] for r in rows]

    def count_in_stats(self, match_ids: list[str]) -> int:
        """How many of `match_ids` are in your stats."""
        if not match_ids:
            return 0
        return self._conn.execute(f"SELECT COUNT(*) FROM matches WHERE match_id IN ({', '.join('?' * len(match_ids))})",
                                  match_ids).fetchone()[0]

    def round_results(self, match_id: str, player: str | None = None) -> list[dict[str, Any]]:
        """Each round of a match in order: "round", "side" and "won" (1, 0, or None), for `player`
        (any case) or, without one, for the team of whoever recorded it (team 0)."""
        if player is None:
            return self.query("SELECT round, side, won FROM team_rounds WHERE match_id = ? AND team = 0 "
                              "ORDER BY round", (match_id,))
        return self.query("SELECT round, side, won FROM round_players WHERE match_id = ? AND player_key = ? "
                          "ORDER BY round", (match_id, self.key_of(player)))

    def player_line(self, match_id: str, player: str) -> dict[str, Any] | None:
        """`player`'s kills, deaths, assists, rounds, kost_rounds and rating in a match (None if they
        weren't in it)."""
        rows = self.query("SELECT kills, deaths, assists, rounds, kost_rounds, rating FROM match_players "
                          "WHERE match_id = ? AND player_key = ?", (match_id, self.key_of(player)))
        return rows[0] if rows else None

    def operator_picks(self, player: str, match_id: str | None = None) -> list[dict[str, Any]]:
        """How many rounds `player` (any case) picked each operator on each side ("operator", "side",
        "n"), most first: in one match, or in all of them."""
        where, params = "player_key = ?", [self.key_of(player)]
        if match_id is not None:
            where += " AND match_id = ?"
            params.append(match_id)
        return self.query(f"SELECT operator, side, COUNT(*) AS n FROM round_players WHERE {where} "
                          "AND operator IS NOT NULL GROUP BY operator, side ORDER BY n DESC, operator", params)

    def teammates(self, player: str, limit: int = 4) -> list[tuple[str, int]]:
        """The players who were on `player`'s team most often: [(username, matches together)]."""
        rows = self._conn.execute(
            """SELECT o.player_key, COUNT(*) AS n FROM match_players me
               JOIN match_players o ON o.match_id = me.match_id AND o.team = me.team AND o.player_key != me.player_key
               WHERE me.player_key = ? GROUP BY o.player_key ORDER BY n DESC, o.player_key LIMIT ?""",
            (self.key_of(player), limit),
        )
        names = self.players()
        return [(names.get(r["player_key"], r["player_key"]), r["n"]) for r in rows]

    def match_list(self, player: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        """Matches, newest first, with `player`'s result and numbers (if given and in them)."""
        sql = f"""SELECT m.match_id, m.source, m.played_at, m.map, m.match_type, {TYPE_SQL} AS type,
                        {STAGE_SQL} AS stage, {EVENT_SQL} AS event, m.team0, m.team1, m.score0,
                        m.score1, m.rounds, mp.player, mp.team, mp.won, mp.kills, mp.deaths, mp.assists,
                        mp.rounds AS player_rounds, mp.rating
                 FROM matches m LEFT JOIN match_players mp ON mp.match_id = m.match_id AND mp.player_key = ?
                 ORDER BY m.played_at DESC, m.match_id"""
        params: list[Any] = [self.key_of(player or "")]
        if limit:
            sql += " LIMIT ?"
            params.append(limit)
        return self.query(sql, params)

    def team_matches(self, players: list[str], min_players: int = 1) -> list[dict[str, Any]]:
        """The matches where at least min_players of `players` were on one side (the side with the
        most of them), newest first: the match, that side ("team") and its result ("won": 1, 0, or
        None for a draw), and which of them played ("players", "n" of them)."""
        keys = self.keys_of(players)
        if not keys:
            return []
        return self.query(
            f"""SELECT m.match_id, m.source, m.played_at, m.map, m.match_type, {TYPE_SQL} AS type,
                       {STAGE_SQL} AS stage, {EVENT_SQL} AS event, m.team0, m.team1, m.score0, m.score1, s.team, s.n, s.players,
                       CASE WHEN m.score0 = m.score1 THEN NULL
                            WHEN s.team = 0 THEN m.score0 > m.score1 ELSE m.score1 > m.score0 END AS won
                FROM (SELECT match_id, team, COUNT(*) AS n, GROUP_CONCAT(player, ', ') AS players,
                      ROW_NUMBER() OVER (PARTITION BY match_id ORDER BY COUNT(*) DESC, team) AS pick
                      FROM match_players WHERE player_key IN ({', '.join('?' * len(keys))}) GROUP BY match_id, team) s
                JOIN matches m ON m.match_id = s.match_id
                WHERE s.pick = 1 AND s.n >= ? ORDER BY m.played_at DESC, m.match_id""",
            keys + [max(1, min_players)])
