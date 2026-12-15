"""Planning must stay explicit, portable, escaped and isolated from demo data."""
import json
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import streamlit as st

from matchday_data import (MatchdayWorkspace, calendar_file, demo_workspace, fixture_detail, fixture_zone, head_to_head,
                           head_to_heads, panel_html, team_post)
from session import Session


class TestMatchday(unittest.TestCase):
    def test_fixture_dates_filter_and_sort_without_inventing_matches(self):
        workspace = demo_workspace(date(2026, 10, 16))
        self.assertEqual(len(workspace.upcoming(date(2026, 10, 19))), 2)
        self.assertEqual(workspace.upcoming(date(2026, 10, 19))[0]["opponent"], "Northgate Esports")
        self.assertEqual(MatchdayWorkspace().upcoming(), [])

    def test_backup_round_trip_preserves_every_planning_field(self):
        original = demo_workspace()
        restored = MatchdayWorkspace.from_dict(json.loads(json.dumps(original.to_dict())))
        self.assertEqual(restored.to_dict(), original.to_dict())

    def test_bad_backups_are_rejected(self):
        for value in ({"fixtures": "oops"}, {"notes": 1}, {"availability": {"Player": "guessed"}},
                      {"fixtures": [{"id": "x", "opponent": "Opponent", "when": "invalid"}]}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                MatchdayWorkspace.from_dict(value)
        value = demo_workspace().to_dict()
        value["fixtures"].append(value["fixtures"][0])
        with self.assertRaises(ValueError):
            MatchdayWorkspace.from_dict(value)

    def test_any_spelling_of_a_time_sorts_the_same(self):
        written = {"basic": "20261220T190000", "offset": "2026-12-18T19:00:00+05:00", "day": "2026-12-16",
                   "app": "2026-12-17T19:00:00"}
        workspace = MatchdayWorkspace.from_dict({"fixtures": [{"id": key, "opponent": key, "when": when}
                                                              for key, when in written.items()]})
        self.assertEqual([f["id"] for f in workspace.upcoming(date(2026, 12, 13))], ["day", "app", "offset", "basic"])
        self.assertEqual([f["when"] for f in workspace.fixtures],  # the clock time, its label saying where
                         ["2026-12-20T19:00:00", "2026-12-18T19:00:00", "2026-12-16T00:00:00", "2026-12-17T19:00:00"])
        self.assertTrue(calendar_file(workspace.fixtures).startswith("BEGIN:VCALENDAR"))
        far = MatchdayWorkspace.from_dict({"fixtures": [  # years a calendar can't hold: left out, the rest kept
            {"id": "far", "opponent": "x", "when": "9999-12-31T23:30:00"}, {"id": "past", "opponent": "x", "when": "0001-01-01"},
            {"id": "ok", "opponent": "x", "when": "2026-12-15T19:00:00"}]})
        self.assertEqual([f["id"] for f in far.fixtures], ["ok"])

    def test_the_fixtures_as_a_calendar_file(self):
        fixtures = demo_workspace(date(2026, 12, 13)).upcoming(date(2026, 12, 13))
        ics = calendar_file(fixtures, datetime(2026, 12, 13, 7, tzinfo=timezone.utc))
        lines = ics.split("\r\n")
        self.assertEqual((lines[0], lines[-2], lines[-1]), ("BEGIN:VCALENDAR", "END:VCALENDAR", ""))
        self.assertEqual(ics.count("BEGIN:VEVENT"), 3)
        # 19:00 Central Time on Dec 15 (CST, UTC-6) is 01:00 UTC on the 16th, for two hours
        self.assertIn("DTSTART:20261216T010000Z\r\nDTEND:20261216T030000Z", ics)
        self.assertIn("SUMMARY:Lakeside Varsity vs Metro Tech", ics)
        self.assertIn("DESCRIPTION:League · BO3\\n19:00 Central Time\\nPlanned in R6 Match Stats", ics)
        summer = dict(fixtures[0], when="2026-07-01T19:00:00", timezone="pacific")  # PDT, UTC-7
        self.assertIn("DTSTART:20260702T020000Z", calendar_file([summer]))

    def test_a_calendar_file_holds_any_name(self):
        odd = {"id": "x", "opponent": "Comma, Semi; Back\\slash\nNew line\x00" + "é" * 80, "team": "",
               "when": "2026-12-15T19:00:00", "timezone": "somewhere", "kind": "Other"}
        ics = calendar_file([odd])
        self.assertIn("DTSTART:20261215T190000\r\n", ics)  # no zone it knows: that clock time anywhere
        self.assertIn("SUMMARY:vs Comma\\, Semi\\; Back\\\\slash\\nNew line", ics)
        self.assertNotIn("\x00", ics)
        for line in ics.split("\r\n"):
            self.assertLessEqual(len(line.encode("utf-8")), 75)  # folded, never inside a character
        unfolded = ics.replace("\r\n ", "")
        self.assertIn("é" * 80, unfolded)

    def test_the_plan_posted_to_the_team(self):
        today = date(2026, 12, 13)
        workspace = demo_workspace(today)
        workspace.notes = "Warm up at 6:30. @everyone and @Here, be on time."
        post = team_post(workspace, ["Fabian", "Kanto", "Sens", "Sacri", "BC", "New player"], 2000, today)
        self.assertEqual(post.split("\n"), [
            "**Lakeside Varsity vs Metro Tech**: Tue, Dec 15 · 19:00 · Central Time · League · BO3",
            "Then vs Northgate Esports: Thu, Dec 17 · 19:00 · Central Time",
            "Then vs Harbor State: Sun, Dec 20 · 19:00 · Central Time",
            "In: Fabian, Kanto, Sacri, BC",
            "Not confirmed yet: Sens, New player",  # nobody's availability is guessed
            "",
            "Warm up at 6:30. @\u200beveryone and @\u200bHere, be on time.",  # pings nobody
        ])
        workspace.availability["Kanto"] = "Unavailable"
        self.assertIn("\nOut: Kanto\n", team_post(workspace, ["Fabian", "Kanto"], 2000, today))
        workspace.notes = "x" * 5000
        long = team_post(workspace, ["Fabian"], 2000, today)
        self.assertEqual(len(long), 2000)  # one Discord message
        self.assertTrue(long.endswith("x…"))
        self.assertEqual(team_post(MatchdayWorkspace(), [], 2000, today), "**No upcoming matches planned yet.**")
        veto = "Pick Bank: 64% of rounds won over 2 maps. Ban Border: 18% over 2 maps."
        self.assertEqual(team_post(workspace, [], 2000, today, veto).split("\n")[3], f"Map veto: {veto}")
        self.assertNotIn("Map veto", team_post(MatchdayWorkspace(), [], 2000, today, veto))  # no match to plan for

    def test_time_zone_labels(self):
        for label, zone in (("Central Time", "America/Chicago"), ("  EST ", "America/New_York"), ("PDT", "America/Los_Angeles"),
                            ("UK time", "Europe/London"), ("CET", "Europe/Berlin"), ("utc", "UTC"),
                            ("Asia/Tokyo", "Asia/Tokyo")):
            with self.subTest(label=label):
                self.assertEqual(str(fixture_zone(label)), zone)
        for label in ("", "   ", "somewhere", "America", "../../etc/passwd", "/etc/passwd", "a" * 180):
            with self.subTest(label=label):
                self.assertIsNone(fixture_zone(label))

    def test_panel_escapes_names_and_notes_and_does_not_guess_availability(self):
        workspace = MatchdayWorkspace(notes='<script>alert("bad")</script>')
        html = panel_html(workspace, [], ["<Player>"], demo=False)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;Player&gt;", html)
        self.assertIn("Unconfirmed", html)
        self.assertIn("No upcoming matches entered", html)

    def test_a_fixture_leaves_out_what_was_not_entered(self):
        workspace = MatchdayWorkspace(fixtures=[{"id": "a", "opponent": "Owls", "team": "", "when": "2030-03-02T19:00:00",
                                                 "timezone": "", "kind": "League · BO3"}])
        html = panel_html(workspace, [], [], today=date(2030, 3, 1))
        self.assertIn("<small>Sat, Mar 02 · 19:00</small><b>vs Owls</b><small>League · BO3</small>", html)
        self.assertEqual(fixture_detail({"team": "Lakeside", "kind": ""}), "Lakeside")
        self.assertEqual(fixture_detail({}), "")

    def test_demo_edits_never_touch_desktop_planning_file(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch("app_info.desktop_data_dir", return_value=Path(folder)), \
                mock.patch("app_info.is_windows_app", return_value=True), \
                mock.patch("sources.demo_active", return_value=False) as demo:
            state = {}
            session = Session(state)
            session.save_matchday(MatchdayWorkspace(notes="real notes"))
            demo.return_value = True
            example = session.matchday
            self.assertEqual(len(example.fixtures), 3)
            example.notes = "changed demo notes"
            session.save_matchday(example)
            self.assertEqual(json.loads((Path(folder) / "matchday.json").read_text(encoding="utf-8"))["notes"], "real notes")
            demo.return_value = False
            self.assertEqual(session.matchday.notes, "real notes")
            self.assertEqual(Session({}).matchday.notes, "real notes")

    def test_hosted_sessions_do_not_share_planning(self):
        with mock.patch("app_info.is_windows_app", return_value=False), mock.patch("sources.demo_active", return_value=False):
            first, second = Session({}), Session({})
            first.save_matchday(MatchdayWorkspace(notes="private session"))
            self.assertEqual(second.matchday.notes, "")


class TestTheViewersDay(unittest.TestCase):
    """The schedule goes by the viewer's date, from their browser's time zone, not the server's."""

    def today_in(self, zone):
        with mock.patch.object(type(st.context), "timezone", new_callable=mock.PropertyMock, return_value=zone):
            return Session({}).today

    def test_by_the_browsers_time_zone(self):
        ahead, behind = self.today_in("Pacific/Kiritimati"), self.today_in("Pacific/Pago_Pago")  # UTC+14, UTC-11
        self.assertEqual(ahead, datetime.now(ZoneInfo("Pacific/Kiritimati")).date())
        self.assertEqual(behind, datetime.now(ZoneInfo("Pacific/Pago_Pago")).date())
        self.assertGreater(ahead, behind)  # 25 hours apart: never the same day

    def test_the_computers_own_date_when_the_browser_doesnt_say(self):
        # a folder of zones and a name too long for a file are errors of their own (OSError), not "not found"
        for zone in (None, "", "Not/A_Zone", "../../etc/passwd", "America", "x" * 300):
            with self.subTest(zone=zone):
                self.assertEqual(self.today_in(zone), date.today())

    def test_tonights_match_stays_on_the_schedule(self):
        """At 7 pm in Chicago it's already tomorrow in UTC: the match at 19:00 is still upcoming there."""
        workspace = MatchdayWorkspace([{"id": "a", "opponent": "Owls", "when": "2030-03-02T19:00:00",
                                        "timezone": "Central Time", "kind": "Other", "team": ""}])
        html = panel_html(workspace, [], [], today=date(2030, 3, 2))
        self.assertIn("vs Owls", html)
        self.assertNotIn("vs Owls", panel_html(workspace, [], [], today=date(2030, 3, 3)))


class TestHeadToHead(unittest.TestCase):
    """Each upcoming opponent's record against you, from the matches in your stats."""

    @classmethod
    def setUpClass(cls):
        import demo_season
        from stats_db import StatsDB

        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def test_record_and_last_meeting(self):
        rows = self.db.query("SELECT mp.won, m.played_at, m.score0, m.score1 FROM match_players mp JOIN matches m "
                             "ON m.match_id = mp.match_id WHERE mp.player_key = ? AND m.team1 = 'Metro Tech' "
                             "ORDER BY m.played_at DESC", [self.db.me().casefold()])
        wins, losses = sum(r["won"] == 1 for r in rows), sum(r["won"] == 0 for r in rows)
        last = rows[0]
        line = head_to_head(self.db, "  metro   TECH ")  # however it was typed in the fixture
        self.assertTrue(line.startswith(f"Your record: {wins}–{losses} · last met "))
        self.assertTrue(line.endswith(f"{'won' if last['won'] else 'lost'} {last['score0']}–{last['score1']}"))
        self.assertEqual(head_to_head(self.db, "A team never played"), "First meeting in your stats")
        self.assertIsNone(head_to_head(self.db, " "))
        # before a match: only the meetings before it
        self.assertEqual(head_to_head(self.db, "Metro Tech", before=last["played_at"]).split(" · ")[0],
                         f"Your record: {wins - (last['won'] == 1)}–{losses - (last['won'] == 0)}")
        self.assertEqual(head_to_head(self.db, "Metro Tech", before="2000-01-01 00:00:00"), "First meeting in your stats")

    def test_it_agrees_with_the_scouting_report_without_making_one(self):
        """The panel on every page shows it for each upcoming match, so it reads only the meetings."""
        import scouting
        for opponent in ("Metro Tech", "Harbor State", "A team never played"):
            report = scouting.scout(self.db, opponent)
            with mock.patch.object(scouting, "_players", side_effect=AssertionError("a whole report")), \
                    mock.patch.object(scouting, "_tendencies", side_effect=AssertionError("a whole report")):
                line = head_to_head(self.db, opponent)
            if report.meetings:
                wins, losses, draws = report.record
                last = report.meetings[0]
                self.assertTrue(line.startswith(f"Your record: {wins}–{losses}" + (f"–{draws}" if draws else "")))
                self.assertTrue(line.endswith(f"{last['Result'].lower()} {last['Score']}"))
            else:
                self.assertEqual(line, "First meeting in your stats")

    def test_every_upcoming_opponent_at_once_from_one_read_of_your_matches(self):
        opponents = ["Metro Tech", "  harbor STATE", "A team never played", " "]
        asked = []
        self.db._conn.set_trace_callback(lambda sql: asked.append(sql) if "AS name" in sql else None)
        self.addCleanup(self.db._conn.set_trace_callback, None)
        records = head_to_heads(self.db, opponents)
        self.assertEqual(len(asked), 1)
        self.assertEqual(records, {o.casefold(): head_to_head(self.db, o) for o in opponents})
        with mock.patch.object(self.db, "me", return_value=None):  # not known who you are yet
            self.assertEqual(head_to_heads(self.db, opponents), {o.casefold(): None for o in opponents})

    def test_every_demo_fixture_has_a_record(self):
        for fixture in demo_workspace(date(2026, 10, 16)).upcoming(date(2026, 10, 16)):
            self.assertTrue(head_to_head(self.db, fixture["opponent"]).startswith("Your record: "))

    def test_the_panel_shows_it_and_the_score_from_your_side(self):
        workspace = demo_workspace(date(2026, 10, 16))
        records = {f["opponent"].casefold(): f"Your record vs {f['opponent']}" for f in workspace.upcoming(date(2026, 10, 16))}
        with mock.patch("matchday_data.MatchdayWorkspace.upcoming", return_value=workspace.upcoming(date(2026, 10, 16))):
            html = panel_html(workspace, [{"won": 1, "map": "Bank", "played_at": "2026-10-01", "team": 1,
                                           "score0": 4, "score1": 7}], [], records=records)
        self.assertIn('<small class="md-record">Your record vs Metro Tech</small>', html)
        self.assertIn("<span>7–4</span>", html)  # won 7-4 from team 1's side, not "4–7"
        # a win, said in words and in its colour, on the day written as everywhere else
        self.assertIn('<b class="md-result md-win">W</b><span class="md-map">Bank<small>Oct 1', html)
