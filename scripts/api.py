"""Local REST API shared by the React web client and Unity desktop client."""

from __future__ import annotations

import io
import json
import os
import re
import sqlite3
import tempfile
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

import events
from necc_data import MAX_CATALOG_BYTES, bundled_school_catalog, fetch_school_catalog, normalize_school_catalog
from file_guard import ReplayScanner, json_value
from parser import ReplayParseError, collect_rec_files, group_by_match, parse_match, r6_dissect_available, save_uploads
from season_stats import DEFAULT_DB_PATH, GENERIC_TEAM_NAMES, StatsError, StatsManager
from stats_db import NotAdded, StatsDB

PARALLEL_MATCHES = 4  # r6-dissect runs as its own process; each can use a few hundred MB


def _host_name(value: str) -> str:
    """The host a Host header names ("127.0.0.1:8000", "[::1]", "localhost"), lowercased, without brackets or port;
    "" when it names none or can't be read."""
    try:
        return urlsplit(f"//{value}").hostname or ""
    except ValueError:  # "[::1" and the like
        return ""


# The hosts the API answers to. It runs on this computer only, so a request naming any other host is a web page
# reaching it through DNS rebinding (a site whose name it points at 127.0.0.1): refused. R6_API_HOSTS adds names,
# comma-separated (an IPv6 address in brackets, as in a URL), for a deployment that serves the API under its own.
ALLOWED_HOSTS = frozenset(_host_name(h.strip()) for h in ["127.0.0.1", "localhost", "[::1]",
                                                           *os.environ.get("R6_API_HOSTS", "").split(",")]) - {""}
# the web client's pages when it's run on its own (npm run dev), calling the API at 127.0.0.1:8000
WEB_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")


class LocalOnly:
    """Answers only requests addressed to one of `hosts`. Takes a change only as JSON (or as a form, to upload
    replays), and not from a page on another site unless it's one of `origins`. A browser sends a form, or a POST
    typed as something else or as nothing (which FastAPI before 0.132 read as JSON), from another site without
    asking the API first (CORS): so a change is refused from another site by what the browser says of where it's
    from (Sec-Fetch-Site), and one typed as neither from anywhere, whichever FastAPI this runs on. It doesn't go by
    the page's Origin alone, so the web client works wherever it's opened from (through a Codespaces port, say:
    Vite passes its requests on, from the same site)."""

    SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
    BODY_TYPES = frozenset({"application/json", "multipart/form-data"})

    def __init__(self, app: ASGIApp, hosts: Iterable[str], origins: Iterable[str] = ()):
        self.app, self.hosts, self.origins = app, frozenset(hosts), frozenset(origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            headers = Headers(scope=scope)
            refused = None
            if _host_name(headers.get("host", "")) not in self.hosts:
                refused = PlainTextResponse("Invalid host header", status_code=400)
            elif scope.get("method", "GET") not in self.SAFE_METHODS:
                refused = self._refused_change(headers)
            if refused is not None:
                await refused(scope, receive, send)
                return
        await self.app(scope, receive, send)

    def _refused_change(self, headers: Headers) -> PlainTextResponse | None:
        """Why a change (a POST) isn't taken, or None if it is."""
        if headers.get("sec-fetch-site") == "cross-site" and headers.get("origin") not in self.origins:
            return PlainTextResponse("A page on another site can't change anything here", status_code=403)
        if headers.get("content-type", "").partition(";")[0].strip().lower() not in self.BODY_TYPES:
            return PlainTextResponse("Send it as JSON (or replays as a form upload)", status_code=415)
        return None


app = FastAPI(title="R6 Match Intelligence API", version="1.0.0")
app.add_middleware(LocalOnly, hosts=ALLOWED_HOSTS, origins=WEB_ORIGINS)
# added last, so it's the outermost: what LocalOnly refuses says so to the web client too
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(WEB_ORIGINS),
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)


class MatchLogRequest(BaseModel):
    match: dict[str, Any]
    # team name -> the players confirmed for this match: only they are logged
    rosters: dict[str, list[str]] = Field(default_factory=dict)


class RosterRequest(BaseModel):
    team: str
    players: list[str]


class ReplayPathRequest(BaseModel):
    path: str


class _MemoryUpload(io.BytesIO):
    """An uploaded file as save_uploads takes one: its bytes, readable and seekable as a zip needs, and its name."""

    def __init__(self, name: str, data: bytes):
        super().__init__(data)
        self.name = name


def _season_or_400(season: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9 _.-]{1,40}", season):
        raise HTTPException(status_code=400, detail="Invalid season name.")
    return season.strip()


def _parse_source(collect) -> dict[str, Any]:
    """Parse every match that collect(workdir, scanner) finds (a few at once, in order).
    Blocking: call it from a sync route or through run_in_threadpool."""
    scanner = ReplayScanner()
    try:
        with tempfile.TemporaryDirectory(prefix="r6-api-") as workdir:
            groups = group_by_match(collect(Path(workdir), scanner))
            if not groups:
                raise HTTPException(status_code=400, detail=scanner.summary() or "No Siege replay files found.")
            with ThreadPoolExecutor(max_workers=PARALLEL_MATCHES) as pool:
                parsed = list(pool.map(parse_match, groups.values()))
    except ReplayParseError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except OSError as error:
        raise HTTPException(status_code=400, detail=f"Cannot read the replays: {error}") from error
    matches = [{"name": name, "match": match, "match_json": json.dumps(match, ensure_ascii=False), "warnings": warnings}
               for name, (match, _raw, warnings) in zip(groups, parsed)]
    return {"matches": matches, "skipped": scanner.summary()}


def _catalog_path() -> Path:
    return Path(DEFAULT_DB_PATH).parent / "necc_r6_catalog.json"


@app.get("/api/v1/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "r6-match-intelligence"}


@app.get("/api/v1/seasons")
def seasons() -> dict[str, list[str]]:
    with StatsManager() as manager:
        return {"seasons": manager.seasons()}


@app.get("/api/v1/seasons/{season}/summary")
def season_summary(season: str) -> dict[str, Any]:
    with StatsManager(season=_season_or_400(season)) as manager:
        return manager.export_json()


@app.get("/api/v1/seasons/{season}/matches")
def season_matches(season: str) -> dict[str, Any]:
    season = _season_or_400(season)
    with StatsManager(season=season) as manager:
        return {"season": season, "matches": manager.match_history()}


@app.post("/api/v1/seasons/{season}/rosters")
def track_roster(season: str, payload: RosterRequest) -> dict[str, Any]:
    team = payload.team.strip()
    players = list(dict.fromkeys(player.strip() for player in payload.players if player.strip()))
    if not team or not players or len(players) > 100:
        raise HTTPException(status_code=400, detail="Provide a team name and between 1 and 100 player names.")
    with StatsManager(season=_season_or_400(season)) as manager:
        manager.add_players(players, team=team)
        return {"team": team, "tracked_players": manager.tracked_players()}


@app.post("/api/v1/replays/parse")
async def parse_replays(files: list[UploadFile] = File(...)) -> dict[str, Any]:
    if not r6_dissect_available():
        raise HTTPException(status_code=503, detail="The r6-dissect replay parser is not available.")
    uploads = []
    total_bytes = 0
    max_bytes = 512 * 1024 * 1024
    for upload in files:
        data = await upload.read(max_bytes - total_bytes + 1)
        total_bytes += len(data)
        if total_bytes > max_bytes:
            raise HTTPException(status_code=413, detail="Replay uploads are limited to 512 MB per request.")
        uploads.append(_MemoryUpload(upload.filename or "replay.rec", data))
    # parsing takes seconds: run it off the event loop so other requests aren't blocked
    return await run_in_threadpool(_parse_source, lambda workdir, scanner: save_uploads(uploads, workdir, scanner))


@app.post("/api/v1/replays/parse-path")
def parse_replay_path(payload: ReplayPathRequest) -> dict[str, Any]:
    if not r6_dissect_available():
        raise HTTPException(status_code=503, detail="The r6-dissect replay parser is not available.")
    source = Path(payload.path).expanduser()
    return _parse_source(lambda workdir, scanner: collect_rec_files(source, workdir, scanner))


@app.post("/api/v1/seasons/{season}/matches/log")
def log_match(season: str, payload: MatchLogRequest) -> dict[str, Any]:
    # only the players picked for this match are logged, never every tracked player who was in it
    picked = [p.strip() for players in payload.rosters.values() for p in players if p.strip()]
    if not picked:
        raise HTTPException(status_code=400, detail="Pick the players to save from this match.")
    with StatsManager(season=_season_or_400(season)) as manager:
        for team, players in payload.rosters.items():
            # a replay's own labels ("YOUR TEAM", ...) would lump every opponent together
            generic = team.strip().upper() in GENERIC_TEAM_NAMES
            manager.add_players([p for p in players if p.strip()], team=None if generic else team.strip())
        stats_note = ""
        try:
            result = manager.log_match(payload.match, players=picked)
            if not (result.players_logged or result.rounds_skipped_duplicate):  # nobody to count on either page
                raise NotAdded("None of the players you picked played in this match.")
            try:
                stats_id = _add_to_stats(payload.match, picked)
            except NotAdded as error:  # the season counted it; the stats keep the fuller copy they hold
                stats_id, stats_note = None, str(error)
        except (StatsError, NotAdded) as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        # a value of the wrong kind somewhere in it: sqlite3 can't store a list, nor a number past 64 bits
        except (KeyError, TypeError, ValueError, AttributeError, IndexError, OverflowError,
                sqlite3.InterfaceError, sqlite3.ProgrammingError) as error:
            raise HTTPException(status_code=400, detail=f"That isn't a parsed match: {error!r}") from error
        except sqlite3.OperationalError as error:  # the database is busy: the app saving at the same moment, say
            raise HTTPException(status_code=503, detail=f"Your stats couldn't be saved just now ({error}). Save the "
                                "match again: the rounds already saved are skipped.") from error
        return {
            "match_id": result.match_id,
            "stats_match_id": stats_id,
            "stats_note": stats_note,
            "rounds_logged": result.rounds_logged,
            "rounds_skipped_duplicate": result.rounds_skipped_duplicate,
            "players_logged": sorted(result.players_logged),
            "untracked_players": sorted(result.untracked_players),
            "warnings": result.warnings,
        }


def _add_to_stats(match: dict[str, Any], players: list[str]) -> str:
    """Add the match to the stats database too, with `players`, as confirming it in the app does, so Players, the
    Coach, Ask, Team Analytics and Match History count it; returns its match id there. A copy already there keeps its
    replay folder and round files (Match History reads it again from there) and the players counted from it, as the
    season does; a copy with more rounds than this one, checked or waiting to be, stays as it is (NotAdded)."""
    match_id, rounds = str(match["match_id"]), len(match.get("rounds") or [])
    with StatsDB(DEFAULT_DB_PATH) as db:
        held = db.copy_of(match_id)
        if held is None:
            return db.import_match(f"api:{match_id}", match, files=rounds, players=players)
        if held["rounds"] > rounds:
            raise NotAdded(f"Your stats already have more of this match, from {held['source']}" + (
                ": it's waiting under Check earlier matches in Match History." if held["waiting"] else "."))
        return db.import_match(held["source"], match, files=max(held["files"], rounds),
                               players=[*held["players"], *players])


@app.get("/api/v1/events")
def list_events(tier: list[str] = Query(default=[]), region: str = "", q: str = "") -> dict[str, Any]:
    """The leagues and tournaments a team can play in: Liquipedia's S- to D-Tier events that are on
    now, coming up or ended in the last six months (filtered by `tier`, `region`, and `q` against
    names, organizers and teams), and NECC's Rainbow Six divisions."""
    catalog = events.current_catalog()
    tiers = {t.strip().upper() for t in tier if t.strip()}
    query = q.strip().casefold()
    found = [e for e in events.current_events(catalog)
             if (not tiers or e["tier"] in tiers) and (not region or e["region"].casefold() == region.strip().casefold())
             and (not query or query in e["name"].casefold() or query in e["organizer"].casefold()
                  or any(query in team.casefold() for team in e["teams"]))]
    return {"events": found, "necc": events.necc_events(), "captured_at": catalog.get("captured_at", ""),
            "necc_captured_at": events.necc_captured_at(), "attribution": events.ATTRIBUTION,
            "license_url": events.LICENSE_URL}


@app.get("/api/v1/schools")
def schools() -> dict[str, Any]:
    if os.environ.get("NECC_R6_DATA_URL"):
        try:
            return {"schools": fetch_school_catalog(), "source": "configured-feed"}
        except (OSError, ValueError) as error:
            raise HTTPException(status_code=503, detail=f"NECC feed unavailable: {error}") from error
    catalog = _catalog_path()
    if catalog.is_file():
        try:
            return {"schools": normalize_school_catalog(json.loads(catalog.read_text(encoding="utf-8"))), "source": "imported"}
        except (OSError, json.JSONDecodeError, ValueError) as error:
            raise HTTPException(status_code=500, detail=f"Saved school catalog is invalid: {error}") from error
    return {"schools": bundled_school_catalog(), "source": "NECC LeagueOS · September 26, 2026 snapshot"}


@app.post("/api/v1/schools/catalog")
async def import_school_catalog(request: Request) -> dict[str, Any]:
    # JSON only: a web page can send any other type here without the browser asking the API first (CORS)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(status_code=415, detail="Send the catalog as application/json.")
    body = await request.body()
    if len(body) > MAX_CATALOG_BYTES:
        raise HTTPException(status_code=413, detail="The catalog exceeds the 2 MB limit.")
    try:
        normalized = normalize_school_catalog(json_value(body))
    except ValueError as error:
        raise HTTPException(status_code=400, detail=f"Invalid school catalog: {error}") from error
    path = _catalog_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schools": normalized}, indent=2), encoding="utf-8")
    return {"schools": normalized, "source": "imported"}