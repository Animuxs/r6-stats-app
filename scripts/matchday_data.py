"""Portable match-day planning data; no network requests or inferred availability."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from html import escape
from zoneinfo import ZoneInfo

from metrics_engine import chat_safe
from scouting import every_meeting, meeting_row, meetings, record
from stats_db import nice_day

AVAILABILITY = ("Unconfirmed", "Confirmed", "Unavailable")
KINDS = ("League · BO3", "League · BO5", "League · BO1", "Practice · BO3", "Tournament", "Other")
MATCH_HOURS = 2  # a fixture's length in a calendar, without a better guess: about a BO3
YEARS = range(2000, 2101)  # a fixture's year: the date picker offers ten years either side of today
# the time zone labels people type, as the zones they mean (any IANA name, like "Europe/Berlin", works too)
ZONES = {**dict.fromkeys(("eastern", "eastern time", "et", "est", "edt", "us eastern"), "America/New_York"),
         **dict.fromkeys(("central", "central time", "ct", "cst", "cdt", "us central"), "America/Chicago"),
         **dict.fromkeys(("mountain", "mountain time", "mt", "mst", "mdt", "us mountain"), "America/Denver"),
         **dict.fromkeys(("pacific", "pacific time", "pt", "pst", "pdt", "us pacific"), "America/Los_Angeles"),
         **dict.fromkeys(("uk", "uk time", "london", "bst", "british time"), "Europe/London"),
         **dict.fromkeys(("cet", "cest", "central european time", "central europe"), "Europe/Berlin"),
         **dict.fromkeys(("utc", "gmt", "z"), "UTC")}


@dataclass
class MatchdayWorkspace:
    fixtures: list[dict] = field(default_factory=list)
    availability: dict[str, str] = field(default_factory=dict)
    notes: str = ""

    @classmethod
    def from_dict(cls, value: dict) -> "MatchdayWorkspace":
        if not isinstance(value, dict):
            raise ValueError("Choose a match-day workspace JSON object.")
        fixtures, availability = value.get("fixtures", []), value.get("availability", {})
        notes = value.get("notes", "")
        if not isinstance(fixtures, list) or len(fixtures) > 200 or not isinstance(availability, dict):
            raise ValueError("Invalid match-day fixtures or availability.")
        clean, seen = [], set()
        for fixture in fixtures:
            if not isinstance(fixture, dict):
                raise ValueError("A fixture is incomplete.")
            fields = {key: fixture.get(key, "") for key in ("id", "opponent", "when", "timezone", "kind", "team")}
            if any(not isinstance(v, str) or len(v) > 180 for v in fields.values()):
                raise ValueError("Fixture fields must be text of at most 180 characters.")
            if not fields["id"] or fields["id"] in seen or not fields["opponent"].strip():
                raise ValueError("Every fixture needs a unique ID and an opponent.")
            try:
                when = datetime.fromisoformat(fields["when"]).replace(tzinfo=None)  # the clock time: its label says where
            except ValueError as exc:
                raise ValueError("A fixture has an invalid date or time.") from exc
            if when.year not in YEARS:  # no match is planned that far off, and a calendar couldn't hold it: left out,
                continue                # so a backup or team schedule an older version saved still opens
            fields["when"] = when.isoformat(timespec="seconds")  # one form, so the fixtures sort by it
            seen.add(fields["id"])
            clean.append(fields)
        if len(availability) > 200 or any(not isinstance(n, str) or len(n) > 180 or s not in AVAILABILITY
                                         for n, s in availability.items()):
            raise ValueError("Invalid roster availability.")
        if not isinstance(notes, str) or len(notes) > 10000:
            raise ValueError("Keep preparation notes under 10,000 characters.")
        return cls(clean, dict(availability), notes)

    def to_dict(self) -> dict:
        return {"version": 1, "fixtures": self.fixtures, "availability": self.availability, "notes": self.notes}

    def upcoming(self, today: date | None = None) -> list[dict]:
        today = today or date.today()
        return sorted((f for f in self.fixtures if datetime.fromisoformat(f["when"]).date() >= today),
                      key=lambda f: f["when"][:19])


def demo_workspace(today: date | None = None) -> MatchdayWorkspace:
    today = today or date.today()
    return MatchdayWorkspace([
        {"id": f"demo-{i}", "opponent": opponent, "team": "Lakeside Varsity", "kind": kind,
         "when": f"{today + timedelta(days=days)}T19:00:00", "timezone": "Central Time"}
        for i, (days, opponent, kind) in enumerate(((2, "Metro Tech", "League · BO3"),
                                                  (4, "Northgate Esports", "Practice · BO3"),
                                                  (7, "Harbor State", "League · BO3")))
    ], {"Fabian": "Confirmed", "Kanto": "Confirmed", "Sens": "Unconfirmed", "Sacri": "Confirmed", "BC": "Confirmed"},
       "Example preparation notes: review retakes and confirm the map veto before match time.")


def head_to_head(db, opponent: str, before: str | None = None, leave_out: str | None = None) -> str | None:
    """Your record against a team, by the name the replays give it, and how the last meeting went:
    "Your record: 1–1 · last met Oct 9, lost 5–7"; with `before` (a played_at), only the matches before
    then, and never the match `leave_out` (its id: the one on screen, whose saved time can be a little
    earlier than the replay's). None when there's no name or it's not known who you are."""
    if not db.me() or not opponent.strip():
        return None
    return _record_line(meetings(db, opponent, before, leave_out))  # the same meetings as Match day's scouting report


def head_to_heads(db, opponents: Iterable[str]) -> dict[str, str | None]:
    """head_to_head for each of `opponents` (by its name in lower case), from one read of your matches: the
    match-day panel shows a line for each upcoming one on every page."""
    if not db.me():
        return {o.casefold(): None for o in opponents}
    among = every_meeting(db)
    return {o.casefold(): _record_line(meetings(db, o, among=among)) if o.strip() else None for o in opponents}


def _record_line(games: list[dict]) -> str:
    if not games:
        return "First meeting in your stats"
    wins, losses, draws = record(games)
    last = meeting_row(games[0])
    when = f" {last['When']}" if last["When"] else ""
    return (f"Your record: {wins}–{losses}" + (f"–{draws}" if draws else "")
            + f" · last met{when}, {last['Result'].lower()} {last['Score']}")


def fixture_when(fixture: dict, zone: bool = True) -> str:
    """When a fixture is, the same everywhere: "Mon, Oct 19 · 19:00 · Central Time"."""
    when = f"{datetime.fromisoformat(fixture['when']):%a, %b %d · %H:%M}"
    return when + (f" · {fixture['timezone']}" if zone and fixture.get("timezone") else "")


def fixture_detail(fixture: dict) -> str:
    """Whose match and what kind, leaving out what wasn't entered: "Lakeside Varsity · League · BO3"."""
    return " · ".join(part for part in (fixture.get("team"), fixture.get("kind")) if part)


_STATUS_WORDS = {"Confirmed": "In", "Unconfirmed": "Not confirmed yet", "Unavailable": "Out"}


def team_post(workspace: MatchdayWorkspace, roster: list[str], limit: int, today: date | None = None,
              veto: str = "") -> str:
    """The plan as one message for Discord or a team chat, at most `limit` characters: the next match and the two
    after it, the map veto plan (`veto`, scouting.Scout.veto_advice), who's in, who's out and who hasn't said, then
    the preparation notes (cut short to fit)."""
    lines = []
    upcoming = workspace.upcoming(today)
    if upcoming:
        first = upcoming[0]
        team = f"{first['team'].strip()} " if first["team"].strip() else ""
        lines.append(f"**{team}vs {first['opponent']}**: {fixture_when(first)}" + (f" · {first['kind']}" if first["kind"] else ""))
        lines += [f"Then vs {f['opponent']}: {fixture_when(f)}" for f in upcoming[1:3]]
        if veto:
            lines.append(f"Map veto: {veto}")
    else:
        lines.append("**No upcoming matches planned yet.**")
    said = {status: [p for p in roster if workspace.availability.get(p, "Unconfirmed") == status] for status in AVAILABILITY}
    lines += [f"{_STATUS_WORDS[status]}: {', '.join(said[status])}" for status in ("Confirmed", "Unavailable", "Unconfirmed")
              if said[status]]
    text = chat_safe("\n".join(lines))[:limit]
    notes = chat_safe(workspace.notes.strip())
    room = limit - len(text) - len("\n\n")
    if notes and room > 1:
        text += "\n\n" + (notes if len(notes) <= room else notes[:room - 1].rstrip() + "…")
    return text


def fixture_zone(label: str) -> ZoneInfo | None:
    """The time zone a fixture's label means ("Central Time", "CST", "Europe/Berlin"), None if it names none this
    computer knows (Windows has no time zone database of its own: the app brings one)."""
    name = " ".join(str(label).split())
    try:
        return ZoneInfo(ZONES.get(name.casefold(), name)) if name else None
    except (KeyError, ValueError, OSError):  # not a zone (ZoneInfoNotFoundError is a KeyError), or a path
        return None


def _ics_text(value: str) -> str:
    """Text as a calendar file holds it (RFC 5545): backslashes, commas, semicolons and line breaks escaped, and
    other control characters left out."""
    escaped = value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return "\\n".join("".join(c for c in line if c >= " " or c == "\t") for line in escaped.splitlines())


def _ics_line(line: str) -> list[str]:
    """One content line, folded to at most 75 bytes a line as RFC 5545 asks: each line after the first starts with a
    space, and no character is split."""
    parts, current = [], ""
    for char in line:
        if len((current + char).encode("utf-8")) > 75:
            parts.append(current)
            current = " "
        current += char
    return [*parts, current]


def calendar_file(fixtures: list[dict], now: datetime | None = None) -> str:
    """The fixtures as an iCalendar file, for Google Calendar, Outlook or Apple Calendar: one event each, at the time
    its zone gives (in UTC), or at that clock time wherever it's opened when its label names no zone."""
    stamp = f"{(now or datetime.now(timezone.utc)).astimezone(timezone.utc):%Y%m%dT%H%M%SZ}"
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//R6 Match Stats//Match day//EN", "CALSCALE:GREGORIAN"]
    for f in fixtures:
        start = datetime.fromisoformat(f["when"]).replace(tzinfo=None)
        zone = fixture_zone(f.get("timezone", ""))
        if zone:
            begins = start.replace(tzinfo=zone).astimezone(timezone.utc)
            when = [f"DTSTART:{begins:%Y%m%dT%H%M%SZ}", f"DTEND:{begins + timedelta(hours=MATCH_HOURS):%Y%m%dT%H%M%SZ}"]
        else:  # "floating": the same clock time in every zone
            when = [f"DTSTART:{start:%Y%m%dT%H%M%S}", f"DTEND:{start + timedelta(hours=MATCH_HOURS):%Y%m%dT%H%M%S}"]
        team = f.get("team", "").strip()
        about = [f.get("kind", ""), f"{start:%H:%M} {f.get('timezone', '')}".strip(), "Planned in R6 Match Stats"]
        lines += ["BEGIN:VEVENT", f"UID:{_ics_text(f['id'])}@r6-match-stats", f"DTSTAMP:{stamp}", *when,
                  f"SUMMARY:{_ics_text((team + ' vs ' if team else 'vs ') + f['opponent'])}",
                  f"DESCRIPTION:{_ics_text(chr(10).join(a for a in about if a))}", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(part for line in lines for part in _ics_line(line)) + "\r\n"


def _esc(value) -> str:
    """A value as text in the panel's HTML."""
    return escape(str(value), quote=True)


def recent_form_html(recent: list[dict]) -> str:
    """The match-day panel's Recent form: the last five matches (StatsDB.match_list rows, newest first), each
    won or lost, its map and day, and the score from your side. The browser edition shows the same (bridge.py)."""
    form = []
    for match in recent[:5]:
        result, outcome = {1: ("W", " md-win"), 0: ("L", " md-loss")}.get(match.get("won"), ("—", ""))
        own, other = ((match.get("score1"), match.get("score0")) if match.get("team") == 1
                      else (match.get("score0"), match.get("score1")))
        form.append(f'<div class="md-recent"><b class="md-result{outcome}">{result}</b>'
                    f'<span class="md-map">{_esc(match.get("map") or "Unknown map")}'
                    f'<small>{_esc(nice_day(match.get("played_at")))}</small></span>'
                    f'<span>{_esc("—" if own is None else own)}–{_esc("—" if other is None else other)}</span></div>')
    return ''.join(form) or '<p class="md-empty">Confirm matches to see recent form.</p>'


def panel_html(workspace: MatchdayWorkspace, recent: list[dict], roster: list[str], demo: bool = False,
               records: dict[str, str] | None = None, today: date | None = None) -> str:
    """The match-day panel. `records` is each upcoming opponent's head-to-head line (see head_to_head); `today`
    is the viewer's (Session.today)."""
    label = "Example schedule · demo only" if demo else "Manually entered schedule"
    cards = []
    for fixture in workspace.upcoming(today)[:3]:
        record = (records or {}).get(fixture["opponent"].casefold())
        record_html = f'<small class="md-record">{_esc(record)}</small>' if record else ""
        detail = fixture_detail(fixture)
        detail_html = f'<small>{_esc(detail)}</small>' if detail else ""
        cards.append(f'<article class="md-fixture"><small>{_esc(fixture_when(fixture))}</small>'
                     f'<b>vs {_esc(fixture["opponent"])}</b>{detail_html}{record_html}</article>')
    upcoming = ''.join(cards) or '<p class="md-empty">No upcoming matches entered.</p>'
    recent_html = recent_form_html(recent)
    people = ''.join(f'<div class="md-person"><span>{_esc(name)}</span><small>{_esc(workspace.availability.get(name, "Unconfirmed"))}</small></div>'
                     for name in roster[:10]) or '<p class="md-empty">Save a team to see its roster.</p>'
    notes = _esc(workspace.notes).replace('\n', '<br>') if workspace.notes else 'No preparation notes saved.'
    return (f'<aside class="matchday-panel"><section><h3>Upcoming matches</h3><p class="md-label">{label}</p>{upcoming}</section>'
            f'<section><h3>Recent form</h3><p class="md-label">{"Made-up demo results" if demo else "Confirmed matches"}</p>{recent_html}</section>'
            f'<section><h3>Roster availability</h3><p class="md-label">{"Sample availability" if demo else "Manual confirmations · never inferred"}</p>{people}</section>'
            f'<section><h3>Match prep</h3><p class="md-notes">{notes}</p></section></aside>')
