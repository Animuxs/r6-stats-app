"""The browser edition's bridge to the app's own Python: it runs in the page (Pyodide) next to
scripts/parser.py and scripts/metrics_engine.py, so a replay read in the browser gets exactly the
numbers the Windows app shows. browser/build.py also runs it once to bake in the demo match."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import shutil
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import metrics_engine as me
import parser as replay_parser


def report(match: dict, warnings: list[str] | tuple = ()) -> dict:
    """Everything the page shows for a match: the scorecard, both scoreboards (the 12 Pro League
    columns), the matchups (killer, victim, kills), every round, and the plain-text and CSV exports."""
    stats = me.compute_match_metrics(match)
    rows = me.pro_league_rows(stats)
    top = max(stats.values(), key=lambda p: (p.eps, p.kills), default=None)
    names = list(match.get("team_names") or ["Team 1", "Team 2"])[:2]
    return {
        "match": {"map": match.get("map") or "", "match_type": match.get("match_type") or "",
                  "match_id": match.get("match_id") or "", "team_names": names,
                  "final_score": list(match.get("final_score") or [0, 0])[:2], "rounds": len(match.get("rounds") or [])},
        "rows": rows,
        "rounds": me.round_rows(match, stats),
        "top": {"name": top.name, "eps": top.eps} if top else None,
        "any_kills": any(s.kills for s in stats.values()),
        "scoreboard_text": me.scoreboard_text(match, rows),
        "rounds_text": me.rounds_text(match, stats),
        "matchups": [[killer, victim, n] for (killer, victim), n in me.kills_between(stats).items()],
        "csv": me.rows_csv(rows),
        "warnings": list(warnings),
        "data": match,
        "player_details": {name: {"EPS": s.eps, "rounds": [
            dict(asdict(r), highlights=r.highlights()) for r in s.round_breakdown
        ]} for name, s in stats.items()},
    }


def analyze(raw_json: str, warnings_json: str = "[]", files_json: str = "[]") -> str:
    """r6-dissect's JSON for a match (from the WebAssembly parser) and the names of the round files it read -> the
    page's report, as JSON, which says too which of the match's rounds aren't in them (parser.missing_rounds)."""
    raw, warnings = json.loads(raw_json), json.loads(warnings_json)
    match = replay_parser.normalize_from_r6_dissect(raw)
    warnings += replay_parser.missing_rounds(json.loads(files_json), raw, warnings)
    return json.dumps(report(match, warnings), ensure_ascii=False)


def demo() -> str:
    return json.dumps(report(replay_parser.load_demo_match()), ensure_ascii=False)


def match_operators(match_json: str) -> str:
    from operator_stats import match_operator_rows
    rows, sites = match_operator_rows(json.loads(match_json))
    return json.dumps({"operators": rows, "sites": sites}, ensure_ascii=False)


def match_workbook(match_json: str) -> str:
    """A match as an Excel workbook (the scoreboard, the rounds and each player's rounds), in base64 for the page
    to save: the same sheets as the Windows app's."""
    from spreadsheet import workbook

    match = json.loads(match_json)
    return base64.b64encode(workbook(me.match_sheets(match, me.compute_match_metrics(match)))).decode("ascii")


# The years the page's own date fields take: a clock outside them (a computer's that was never set) isn't the
# viewer's, and "this week" from year 1 would be out of range.
_YEARS = range(2000, 2101)


def _viewers_day(today) -> date:
    """The viewer's own date, as the page sends it ("YYYY-MM-DD"), or the date here when it isn't one."""
    try:
        day = date.fromisoformat(today) if isinstance(today, str) and len(today) <= 10 else None
    except ValueError:
        day = None
    return day if day is not None and day.year in _YEARS else date.today()


def matchday_files(matchday_json: str, roster_json: str = "[]", today: str = "", veto: str = "") -> str:
    """Match day's Add to calendar file and Post the plan message, from the page's planning data, as the Windows
    app makes them (matchday_data): {"calendar": iCalendar text ("" with no match coming up), "post": the message,
    "unknownZones": the time zone labels it can't place, "zones": whether any time zone loaded (Pyodide's time zone
    database is a separate package the page loads for a calendar, and a copy of the page can lack it)}.
    `today` is the page's own "YYYY-MM-DD" (Python's clock here is UTC, a day ahead of America each evening);
    `veto` is the scouted map veto plan, for the message."""
    from matchday_data import MatchdayWorkspace, calendar_file, fixture_zone, team_post

    workspace = MatchdayWorkspace.from_dict(json.loads(matchday_json))
    names = json.loads(roster_json)
    roster = [name for name in names if isinstance(name, str)][:200] if isinstance(names, list) else []
    day = _viewers_day(today)
    upcoming = workspace.upcoming(day)
    return json.dumps({"calendar": calendar_file(upcoming) if upcoming else "",
                       "post": team_post(workspace, roster, me.DISCORD_LIMIT, day, str(veto)[:500]),
                       "unknownZones": sorted({f["timezone"] for f in upcoming if not fixture_zone(f["timezone"])}),
                       "zones": fixture_zone("UTC") is not None},
                      ensure_ascii=False)


def _scout(db, planned, teams: dict, args: dict) -> dict:
    """The scouting report on the opponent asked for (else the next fixture's, else the first team you've played),
    for the team asked for (else just you): {"choices", "opponent", "headline", "vetoAdvice", "sheets": its tables,
    "discord": the gist as one Discord message, "file" and "vetoFile": the names the workbook and the veto picture get, "xlsx": the tables as a workbook (base64), only when asked}."""
    from scouting import opponent_choices, scout
    from spreadsheet import workbook
    from table_text import chat_message, file_name

    day = _viewers_day(args.get("today"))
    choices = opponent_choices(db, planned.upcoming(day) if planned else [])
    if not choices:
        return {"choices": []}
    picked = args.get("opponent") if args.get("opponent") in choices else choices[0]
    team = args.get("team") if isinstance(args.get("team"), str) else ""
    players = teams.get(team) or ([db.me()] if db.me() else [])
    report = scout(db, picked, team=players)
    sheets = report.sheets()
    words = "\n".join(filter(None, [f"**Scouting {report.opponent}**", report.headline, report.veto_advice]))
    result = {"choices": choices, "opponent": picked, "headline": report.headline, "vetoAdvice": report.veto_advice,
              "sheets": sheets, "discord": chat_message(words, sheets), "file": file_name(f"scouting {report.opponent}"),
              "vetoFile": file_name(f"map veto {report.opponent}")}
    if args.get("xlsx"):
        result["xlsx"] = base64.b64encode(workbook(sheets)).decode("ascii")
    return result


def question_report(argument: str) -> str:
    """Ask's Report button: GitHub's new-issue page, filled in with the question, what it answered and what was
    expected (question_reports, as the Windows app's). The page opens it in a new tab, where the user can edit it
    and nothing is sent unless they press GitHub's own button. It never holds the stats."""
    from question_reports import issue_url, new_report

    args = json.loads(argument)
    text = {k: args.get(k) if isinstance(args.get(k), str) else "" for k in ("question", "answer", "understood",
                                                                         "comment", "version", "repo")}
    if not text["question"].strip() or not re.fullmatch(r"[\w.-]{1,100}/[\w.-]{1,100}", text["repo"]):
        raise ValueError("There's nothing to report.")
    report = new_report(text["question"], answer=text["answer"], understood=text["understood"], where="Ask",
                        page="the browser edition", comment=text["comment"], version=text["version"][:40])
    return json.dumps({"url": issue_url(report, text["repo"])})


def normalized(match_json: str) -> str:
    """Reopen a confirmed match without parsing its replay a second time."""
    return json.dumps(report(json.loads(match_json)), ensure_ascii=False)


def _player(db, args: dict) -> dict:
    """Players, as the Windows app's page: one player's profile, or two side by side, from the same Python
    (player_profile). A pick that isn't a player is the first one (you, once you've said who you are)."""
    from ask_engine import METRICS
    from player_profile import (HEADLINE, TREND, comparison, comparison_table, form_trend, player_choices, profile,
                                profile_sheets, shared, side_line, streak_line, verdict)
    from spreadsheet import workbook
    from table_text import chat_message, file_name

    choices = player_choices(db)
    if not choices:
        return {"choices": []}
    keys = [k for k, _ in choices]
    first, vs = (str(args.get(name) or "").casefold() for name in ("player", "vs"))
    first = first if first in keys else keys[0]
    p = profile(db, first)
    rounds = p.stats.get("rounds") or 0
    matches, rounds = f"{p.matches} match{'es' if p.matches != 1 else ''}", f"{rounds} round{'s' if rounds != 1 else ''}"
    result = {"choices": [list(c) for c in choices], "player": first, "name": p.name, "matches": p.matches,
              "about": f"{p.name} over {matches} and {rounds}"}
    if vs in keys and vs != first:
        b, both = profile(db, vs), shared(db, first, vs)
        rows = comparison(p, b)
        a_won, b_won = both.against_record
        together = [f"Matches as teammates: {len(both.together)}"] + ([both.together_line] if both.together else [])
        against = [f"Matches against each other: {len(both.against)}"] + (
            [f"{p.name} won {a_won}, {b.name} won {b_won}"] if both.against else [])
        result.update(vs=vs, vsName=b.name, verdict=verdict(p, b, rows), table=comparison_table(p, b, rows),
                      record=together + against if both.together or both.against else
                      [f"{p.name} and {b.name} haven't been in a match together yet."],
                      maps={p.name: p.maps[:3], b.name: b.maps[:3]})
        return result
    sheets = profile_sheets(p)
    result.update(headline=[{"label": METRICS[k].label, "value": p.show(k)} for k in HEADLINE],
                  trend=TREND.get(form_trend(p.form) or "", ""), sides={s: side_line(n) for s, n in p.sides.items()},
                  bests=[{"label": x["label"], "value": x["value"],
                          "where": " · ".join(w for w in (x["when"], x["map"]) if w)} for x in p.bests],
                  streak=streak_line(p.name, p.streak) if p.streak else "", sheets=sheets,
                  file=file_name(f"{p.name} profile"), card=f"{matches} · {rounds}",
                  cardFile=file_name(f"{p.key}_player_card"),
                  discord=chat_message(f"**{result['about']}**",
                                       {"Profile": sheets["Profile"], "Maps": sheets.get("Maps", [])}))
    if args.get("xlsx"):
        result["xlsx"] = base64.b64encode(workbook(sheets)).decode("ascii")
    return result


def _count(value, default: int, low: int, high: int) -> int:
    """A number field's value, whole and between low and high; default when it isn't a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return default
    return max(low, min(high, int(value)))


def _viewers_now(args: dict) -> datetime | None:
    """The viewer's own clock, as the page sends it ("2026-12-14T21:30:00", their local time with no zone), so
    "this week" and "tonight" are theirs, as on the Windows app. None (the clock here) when it isn't one."""
    now = args.get("now")
    try:
        when = datetime.fromisoformat(now) if isinstance(now, str) and len(now) <= 32 else None
    except ValueError:
        return None
    return when if when is not None and when.tzinfo is None and when.year in _YEARS else None


# The Windows app's pages (tab.PAGES) the assistant links to, as this page's tabs; the rest aren't here.
_TABS = {"dashboard": "report", "ask": "ask", "charts": "charts", "players": "players", "history": "history",
         "teams": "teams", "operators": "operators", "matchday": "matchday", "team": "team-hub",
         "league": "league", "theme": "theme", "replay": "replays", "heatmaps": "replays"}
# What a task the page can't carry out says instead (assistant_tasks.read's "do"), and where it points, if anywhere
_INSTEAD = {"display": ("How this page looks is on its **Theme** tab, and your browser's zoom makes the text bigger.",
                        ("theme", "Theme")),
            "updates": ("New versions are on the app's GitHub releases page: this page doesn't check by itself.", None)}
_NOT_HERE = ("That's one for the Windows app: this page can't do it yet. Everything you ask about your stats, "
             "it answers here too.", None)


def _link(link: tuple) -> list:
    """An assistant's link, (page, label[, query parameters]), as [tab, label], and for Players the player or two
    it opens on: [tab, label, {"player": key, "vs": key}], as the Windows app's link does."""
    params = link[2] if len(link) > 2 and isinstance(link[2], dict) else {}
    pick = {k: v for k, v in params.items() if k in ("player", "vs") and isinstance(v, str)}
    return [_TABS[link[0]], link[1], *([pick] if pick and link[0] == "players" else [])]


def _assistant(db, planned, args: dict) -> dict:
    """Ask, as the Windows app's Ask page: the assistant's answer (assistant.answer_anything), with the viewer's
    clock and Match day's fixtures. Its links become this page's tabs. Of its tasks, the page opens a tab or a match
    ("open": the match's key) when its button is pressed; the rest ("mark my last match as a scrim") say what to
    do instead, so nothing is changed from Ask."""
    from ask_engine import LONGEST_QUESTION
    from assistant import answer_anything

    question = args.get("question")
    question = question.strip()[:LONGEST_QUESTION] if isinstance(question, str) else ""
    reply = answer_anything(question, db, page="ask", now=_viewers_now(args),
                            fixtures=lambda: planned.fixtures if planned else [])
    answer = reply.answer if reply.kind == "stats" and reply.answer is not None else None
    links = [_link(link) for link in reply.links  # a chart has its own button: Change it on Charts
             if link[0] in _TABS and not (link[0] == "charts" and reply.chart is not None)]
    task, text, opens = reply.task or {}, reply.text, None
    if task.get("do") == "go":
        if task.get("page") in _TABS:
            links.insert(0, [_TABS[task["page"]], task.get("label") or "Open it"])
        else:
            text += "\n\nThat page is the Windows app's: this one doesn't have it."
    elif task.get("do") == "open_match":
        opens = task.get("source")
    elif reply.kind == "task" and task:
        text, link = _INSTEAD.get(task.get("do"), _NOT_HERE)
        links = [link] if link else []
    columns, rows, formats = reply.table
    return {"question": reply.question, "kind": reply.kind, "answered": reply.answered, "text": text,
            "answer": None if answer is None else {"ok": answer.ok, "understood": answer.understood,
                                                   "headline": answer.headline, "notes": list(answer.notes),
                                                   "chart": answer.chart},
            "columns": columns, "rows": rows, "formats": formats,
            "chart": _drawn(reply.chart, reply.question) if reply.chart is not None else None,
            "links": [link for i, link in enumerate(links) if link[0] != "ask"
                      and (link[0], link[1]) not in {(l[0], l[1]) for l in links[:i]}],  # each once, in order
            "suggestions": reply.next_questions()[:3], "open": opens,
            "summary": reply.summary()}


def _chart(db, args: dict) -> dict:
    """Charts, as the Windows app's page: a request in plain English, read and drawn from the same Python
    (chart_engine). The page draws the rows; the table, the Discord message and the workbook come from here."""
    from ask_engine import Vocab
    from chart_engine import ADVANCED_EXAMPLES, EXAMPLES, build, parse
    from spreadsheet import workbook

    result: dict[str, Any] = {"examples": EXAMPLES + ADVANCED_EXAMPLES}
    request = args.get("request")
    request = " ".join(request.split())[:300] if isinstance(request, str) else ""
    if not request:
        return result
    vocab, now = Vocab.from_db(db), _viewers_now(args)
    spec = parse(request, vocab, now)
    result.update(_drawn(build(spec, db, vocab, now), request))
    if args.get("xlsx"):
        result["xlsx"] = base64.b64encode(workbook({"Chart": result["table"]})).decode("ascii")
    return result


def _drawn(chart, request: str) -> dict:
    """A chart as the page draws it (charts.js): its rows with what each point is called, its labels, and its
    table and Discord message. Charts and Ask's chart replies both send this."""
    from chart_engine import TIME_AXES, describe, nice_x
    from table_text import chat_message, file_name

    spec, table, about = chart.spec, chart.table(), describe(chart)
    # what each point is called: the match's day and map, a nicer day, or the x as it is
    label = (lambda r: r.get("label") or nice_x(r["x"], spec.x)) if spec.x in TIME_AXES else (lambda r: str(r["x"]))
    return dict(request=request, kind=spec.kind, x=spec.x, title=chart.title, about=about, notes=chart.notes,
                xLabel=chart.x_label, yLabel=chart.y_label, y2Label=chart.y2_label, seriesLabel=chart.series_label,
                format=chart.y_format, references=chart.references, trend=spec.trend, zero=spec.zero,
                labels=spec.labels, normalize=spec.normalize, table=table, file=file_name(chart.title.split(" · ")[0])[:80],
                rows=[{**{k: r[k] for k in ("x", "y", "series", "x2", "y2") if k in r},
                       "name": label(r) if spec.kind not in ("scatter", "histogram") else ""} for r in chart.rows],
                discord=chat_message(f"**{chart.title}**\n{about}", {"The numbers": table}))


_BUILT: dict[str, Any] = {}  # the last stats database made: {"digest", "folder", "path"}


def _database(digest: str, entries: list[dict], teams: dict[str, list[str]]) -> Path:
    """The stats database of the page's confirmed matches and saved teams. It's made again only when `digest` (what
    those hash to) changed since the last call, so asking another question, picking another player or team, scouting
    another opponent or saving a match-day note doesn't import every match again."""
    from stats_db import StatsDB

    if _BUILT.get("digest") == digest:
        return _BUILT["path"]
    if _BUILT:
        _BUILT.pop("folder").cleanup()
        _BUILT.clear()
    folder = TemporaryDirectory(prefix="r6-browser-")
    path = Path(folder.name) / "stats.db"
    try:
        with StatsDB(path) as db, db.adding_many():
            for entry in entries:
                # An explicit empty selection never silently turns into "all players".
                if entry.get("players"):
                    db.import_match(entry["key"], entry["data"], players=entry["players"],
                                    files=len(entry["data"].get("rounds", [])))
            for name, players in teams.items():
                db.save_roster(name, players)
    except BaseException:
        folder.cleanup()
        raise
    _BUILT.update(digest=digest, folder=folder, path=path)
    return path


def workspace(payload: str, action: str = "overview", argument: str = "{}") -> str:
    """Use the desktop's SQLite engines on confirmed browser matches, never browser SQL.

    The page persists its portable workspace in IndexedDB. Rebuilding this isolated database
    makes edits/removals and season inclusion idempotent, and keeps demo data out of real stats.
    The rebuild happens only when the workspace changed (_database); a season is worked out on a copy.
    """
    from stats_db import StatsDB
    from season_stats import StatsManager
    from ask_engine import operator_side_table, situation_table, team_report, team_summary
    from team_tables import match_rows, player_table, season_player_table

    state, args = json.loads(payload), json.loads(argument)
    from matchday_data import MatchdayWorkspace
    planned = MatchdayWorkspace.from_dict(state["matchday"]) if state.get("matchday") is not None else None  # checked
    entries = state.get("matches", [])
    teams = state.get("teams", {})
    # The page hashes the matches and teams (all the database holds) as databaseKey; without one, the whole payload.
    key = state.get("databaseKey")
    digest = key if isinstance(key, str) and re.fullmatch(r"[0-9a-f]{64}", key) else \
        hashlib.sha256(payload.encode("utf-8")).hexdigest()
    built = _database(digest, entries, teams)
    with TemporaryDirectory(prefix="r6-browser-") as folder:
        path = built
        if action == "season":  # it adds the season's teams and matches: to a copy, so the next call starts clean
            path = Path(folder) / "stats.db"
            shutil.copyfile(built, path)
        with StatsDB(path) as db:
            if not state.get("demo") and isinstance(state.get("viewer"), str):
                db.viewer = state["viewer"][:100]
            if action == "export":  # the season as an Excel workbook, the sheets asked for (all the usual ones)
                from season_export import SHEETS, SeasonExport
                from spreadsheet import workbook

                asked = args.get("sheets")
                names = asked if isinstance(asked, list) and asked else [s.name for s in SHEETS if s.usual]
                sheets = SeasonExport(db, None, db.me()).sheets([str(n) for n in names][:len(SHEETS)])
                result = {"xlsx": base64.b64encode(workbook(sheets)).decode("ascii")}
            elif action == "scout":  # Match day's Scout an opponent, as the Windows app's (scouting.scout)
                result = _scout(db, planned, teams, args)
            elif action == "player":  # Players: a profile, or two players compared (player_profile)
                result = _player(db, args)
            elif action == "chart":  # Charts: a request in plain English, drawn by the page (chart_engine)
                result = _chart(db, args)
            elif action == "ask":  # Ask: the assistant, as the Windows app's Ask page answers
                result = _assistant(db, planned, args)
            elif action == "team":
                team, need = str(args.get("team", "")), _count(args.get("minimum"), 3, 1, 5)
                result = team_report(db, team, min_players=need)
                roster = db.rosters().get(team, [])
                result["matches"] = match_rows(db.team_matches(roster, min(need, len(roster))))  # as the Windows app lists them
                result["table"] = player_table(result["players"])
                result["situations"] = situation_table(result["summary"])
            elif action == "operators":
                result = operator_side_table(db, str(args.get("player") or db.me() or ""))
            elif action == "season":
                season = str(args.get("season") or "current")[:180]
                with StatsManager(path, season=season) as manager:
                    for name, players in state.get("seasonTeams", teams).items():
                        manager.add_players(players, team=name)
                    rosters = state.get("seasonTeams", teams)
                    choices = state.get("seasonTeamMatches", {}).get(season, {})
                    if not state.get("demo"):
                        for entry in entries:
                            if season in entry.get("seasons", [entry.get("season")]) and entry.get("players"):
                                match_id = entry["data"].get("match_id")
                                allowed = {p.casefold() for name, roster in rosters.items()
                                           if name not in choices or match_id in choices[name] for p in roster}
                                manager.log_match(entry["data"], players=[p for p in entry["players"] if p.casefold() in allowed])
                    for name in state.get("removedSeasonTeams", {}).get(season, []):
                        manager.delete_team(name)
                    result = manager.export_json()
                    result["rosters"] = manager.tracked_teams()
                    result["tables"] = {name: season_player_table(db, manager, name) for name in manager.teams()}
                    result["summaries"] = {name: team_summary(db, players, 1,
                        [m["match_id"] for m in manager.match_history(players)])
                        for name, players in manager.tracked_teams().items()}
                    result["situations"] = {name: situation_table(s) for name, s in result["summaries"].items()}
            else:
                from matchday_data import head_to_heads, recent_form_html
                from stats_db import match_result, nice_time

                matches = db.match_list(db.me())
                # Match day's upcoming opponents (the panel's three), each with your record against them
                asked = args.get("opponents") if isinstance(args.get("opponents"), list) else []
                opponents = [str(o)[:180] for o in asked[:3]]
                records = head_to_heads(db, opponents)
                result = {"summary": db.summary(), "me": db.me(), "players": list(db.players().values()),
                          "matches": matches, "teams": db.rosters(), "tracked": db.players_by_match(),
                          "form": recent_form_html(matches),  # Match day's Recent form, as the Windows app's
                          # Match History's list, newest played first, the result from your side when you played
                          "history": [{"source": r["source"], "when": nice_time(r["played_at"]),
                                       "result": match_result(r) if r["player"] else f"{r['score0']}–{r['score1']}"}
                                      for r in matches],
                          "records": [records[o.casefold()] for o in opponents]}
        return json.dumps(result, ensure_ascii=False, allow_nan=False)
