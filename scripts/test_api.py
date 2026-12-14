"""Tests for api.py, the REST API of the web and Unity clients (needs requirements-api.txt).
Run from the repo root:  python -m unittest discover -s scripts"""

from __future__ import annotations

import copy
import functools
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from fastapi.testclient import TestClient

    import api
except ImportError:  # the API's packages aren't installed (they're only in requirements-api.txt)
    api = None

import season_stats
from sample_data import SAMPLE_MATCH, TEAM0


@unittest.skipIf(api is None, "FastAPI isn't installed (pip install -r scripts/requirements-api.txt)")
class TestApi(unittest.TestCase):
    def setUp(self):
        folder = Path(tempfile.mkdtemp())
        db = folder / "season_stats.db"
        self.addCleanup(lambda: [p.unlink() for p in folder.iterdir()] and folder.rmdir())
        for patch in (mock.patch.object(api, "StatsManager", functools.partial(season_stats.StatsManager, db)),
                      mock.patch.object(api, "DEFAULT_DB_PATH", db)):
            patch.start()
            self.addCleanup(patch.stop)
        self.db = db
        self.client = TestClient(api.app, base_url="http://127.0.0.1:8000")  # the address the API runs at

    def test_bundled_necc_directory_without_configuration(self):
        with mock.patch.dict("os.environ", {"NECC_R6_DATA_URL": ""}):
            response = self.client.get("/api/v1/schools")
        self.assertEqual(response.status_code, 200)
        schools = response.json()["schools"]
        self.assertEqual(sum(len(school["teams"]) for school in schools), 123)

    def test_leagues_and_tournaments(self):
        with mock.patch.object(season_stats, "DEFAULT_DB_PATH", api.DEFAULT_DB_PATH):  # no catalog fetched here
            body = self.client.get("/api/v1/events").json()
            s_tier = self.client.get("/api/v1/events", params={"tier": "s"}).json()["events"]
            collegiate = self.client.get("/api/v1/events", params={"q": "collegiater6"}).json()["events"]
        self.assertGreater(len(body["events"]), len(s_tier))
        self.assertTrue(s_tier and all(e["tier"] == "S" for e in s_tier))
        self.assertTrue(collegiate and all("collegiater6" in (e["name"] + e["organizer"]).casefold() for e in collegiate))
        self.assertEqual([e["division"] for e in body["necc"] if e["division"]], ["I", "II", "III", "IV", "V", "VI"])
        self.assertIn("Liquipedia", body["attribution"])

    def test_health_and_bad_season(self):
        self.assertEqual(self.client.get("/api/v1/health").json()["status"], "ok")
        self.assertEqual(self.client.get("/api/v1/seasons/bad!season/summary").status_code, 400)

    def test_logging_never_pins_a_replays_generic_team_label(self):
        body = {"match": SAMPLE_MATCH, "rosters": {"YOUR TEAM": TEAM0[:2], "Team Liquid": TEAM0[2:3]}}
        response = self.client.post("/api/v1/seasons/S1/matches/log", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        tracked = self.client.get("/api/v1/seasons/S1/summary").json()["tracked_players"]
        self.assertEqual(tracked, {TEAM0[0]: None, TEAM0[1]: None, TEAM0[2]: "Team Liquid"})
        players = self.client.get("/api/v1/seasons/S1/summary").json()["players"]
        self.assertTrue(all(p["eps"] is not None for p in players))

    def test_only_the_players_picked_for_the_match_are_logged(self):
        # tracked earlier, but not picked for this match (a stranger's teammate in Ranked, say)
        self.client.post("/api/v1/seasons/S1/rosters", json={"team": "Varsity", "players": TEAM0})
        body = {"match": SAMPLE_MATCH, "rosters": {"Varsity": TEAM0[:2]}}
        response = self.client.post("/api/v1/seasons/S1/matches/log", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["players_logged"], sorted(TEAM0[:2]))
        players = self.client.get("/api/v1/seasons/S1/summary").json()["players"]
        self.assertEqual(sorted(p["username"] for p in players), sorted(TEAM0[:2]))

    def test_a_match_saved_without_picking_players_is_a_400(self):
        self.client.post("/api/v1/seasons/S1/rosters", json={"team": "Varsity", "players": TEAM0})
        for rosters in ({}, {"Varsity": [" "]}):
            response = self.client.post("/api/v1/seasons/S1/matches/log", json={"match": SAMPLE_MATCH, "rosters": rosters})
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get("/api/v1/seasons/S1/summary").json()["players"], [])

    def test_a_malformed_match_is_a_400(self):
        broken = copy.deepcopy(SAMPLE_MATCH)
        del broken["rounds"]
        response = self.client.post("/api/v1/seasons/S1/matches/log", json={"match": broken, "rosters": {"T": TEAM0}})
        self.assertEqual(response.status_code, 400)

    def test_upload_that_is_not_a_replay(self):
        response = self.client.post("/api/v1/replays/parse", files=[("files", ("notes.txt", b"hello", "text/plain"))])
        self.assertEqual(response.status_code, 503 if not api.r6_dissect_available() else 400)

    def test_uploads_are_parsed_off_the_event_loop_and_in_order(self):
        rec = b"dissect\x00" + bytes(2000)
        parsed = (SAMPLE_MATCH, {}, [])
        with mock.patch.object(api, "r6_dissect_available", return_value=True), \
                mock.patch.object(api, "parse_match", return_value=parsed) as parse:
            response = self.client.post("/api/v1/replays/parse", files=[
                ("files", ("Match-B-R01.rec", rec, "application/octet-stream")),
                ("files", ("Match-A-R01.rec", rec, "application/octet-stream")),
            ])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([m["name"] for m in response.json()["matches"]], ["Match-A", "Match-B"])
        self.assertEqual(parse.call_count, 2)

    def test_school_catalog_keeps_non_ascii_names(self):
        catalog = {"schools": [{"name": "Université Laval", "teams": [{"name": "R6", "roster": ["Émile"]}]}]}
        response = self.client.post("/api/v1/schools/catalog", content=json.dumps(catalog),
                                    headers={"Content-Type": "application/json; charset=utf-8"})
        self.assertEqual(response.status_code, 200, response.text)
        schools = self.client.get("/api/v1/schools").json()["schools"]
        self.assertEqual(schools[0]["name"], "Université Laval")
        self.assertEqual(schools[0]["teams"][0]["roster"], ["Émile"])

    def test_another_sites_request_is_refused(self):
        """A web page can send a request without the browser asking the API first (CORS) when it isn't JSON, and
        can reach it under its own name by pointing that name at 127.0.0.1 (DNS rebinding). Neither gets in."""
        catalog = json.dumps({"schools": [{"name": "Planted School", "teams": []}]})
        for content_type in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x", ""):
            with self.subTest(content_type=content_type):
                response = self.client.post("/api/v1/schools/catalog", content=catalog,
                                            headers={"Content-Type": content_type, "Origin": "https://evil.example"})
                self.assertEqual(response.status_code, 415)
        self.assertFalse(api._catalog_path().exists())  # nothing saved
        for host in ("rebind.evil.example", "rebind.evil.example:8000", "127.0.0.1.evil.example"):
            with self.subTest(host=host):
                self.assertEqual(self.client.get("/api/v1/seasons", headers={"Host": host}).status_code, 400)
        for host in ("127.0.0.1:8000", "localhost:8000", "localhost"):
            with self.subTest(host=host):
                self.assertEqual(self.client.get("/api/v1/health", headers={"Host": host}).status_code, 200)

    def test_a_catalogs_logos_and_colors_are_checked(self):
        catalog = {"schools": [{"name": "North", "logo_url": "http://tracker.example/pixel.png", "color": "red;}",
                                "teams": [{"name": "R6", "logo_url": "https://cdn.example/r6.png",
                                           "primary_color": "#1A2b3C", "roster": ["Ash"]}]},
                               {"name": "South", "logo_url": "https://user:pw@cdn.example/s.png",
                                "teams": [{"name": "R6", "logo_url": "javascript:alert(1)", "roster": ["Ash"]}]}]}
        response = self.client.post("/api/v1/schools/catalog", json=catalog)
        self.assertEqual(response.status_code, 200, response.text)
        north, south = response.json()["schools"]
        self.assertEqual((north["logo_url"], north["primary_color"]), (None, None))
        self.assertEqual((north["teams"][0]["logo_url"], north["teams"][0]["primary_color"]),
                         ("https://cdn.example/r6.png", "#1A2b3C"))
        self.assertEqual((south["logo_url"], south["teams"][0]["logo_url"]), (None, None))

    def test_one_unreadable_logo_doesnt_turn_the_catalog_away(self):
        """"https://[" makes Python's URL parser raise: that logo is dropped, and the rest of the catalog kept."""
        catalog = {"schools": [{"name": "East", "logo_url": "https://[bad",
                                "teams": [{"name": "R6", "logo_url": "https://cdn.example/e.png", "roster": ["Ash"]}]}]}
        response = self.client.post("/api/v1/schools/catalog", json=catalog)
        self.assertEqual(response.status_code, 200, response.text)
        east = response.json()["schools"][0]
        self.assertEqual((east["logo_url"], east["teams"][0]["logo_url"]), (None, "https://cdn.example/e.png"))

    def test_a_logged_match_counts_on_every_page(self):
        """A match saved from the web or Unity client goes into the stats database too (Players, the Coach, Ask,
        Team Analytics, Match History), with only the players picked, as confirming it in the app does."""
        from stats_db import StatsDB
        body = {"match": SAMPLE_MATCH, "rosters": {"Varsity": TEAM0[:2]}, "source": "Match-2026-10-01_20-00-00-1"}
        response = self.client.post("/api/v1/seasons/S1/matches/log", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        with StatsDB(self.db) as db:
            self.assertEqual(db._conn.execute("SELECT match_id, source FROM matches").fetchall()[0][:],
                             (response.json()["stats_match_id"], "Match-2026-10-01_20-00-00-1"))
            kept = {r[0] for r in db._conn.execute("SELECT player FROM match_players")}
        self.assertEqual(kept, set(TEAM0[:2]))
        again = self.client.post("/api/v1/seasons/S1/matches/log", json=body)  # saving it twice keeps one
        self.assertEqual(again.status_code, 200, again.text)
        with StatsDB(self.db) as db:
            self.assertEqual(db._conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0], 1)

    def test_a_fuller_copy_already_in_the_stats_is_kept(self):
        """The season counts the match; the stats keep the copy from the folder that holds more of it, not a 400."""
        from stats_db import StatsDB
        with StatsDB(self.db) as db:
            db.import_match("Full-folder", SAMPLE_MATCH, players=TEAM0)
        short = copy.deepcopy(SAMPLE_MATCH)
        short["rounds"] = short["rounds"][:1]
        response = self.client.post("/api/v1/seasons/S1/matches/log",
                                    json={"match": short, "rosters": {"Varsity": TEAM0[:2]}, "source": "Part"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["stats_match_id"])
        self.assertIn("Full-folder", response.json()["stats_note"])
        self.assertGreater(response.json()["rounds_logged"], 0)
        with StatsDB(self.db) as db:
            self.assertEqual([r[0] for r in db._conn.execute("SELECT source FROM matches")], ["Full-folder"])

    def test_a_match_the_app_added_keeps_its_replay_folder(self):
        """Saved again from a client that doesn't say where it read it, the match stays tied to its folder (Match
        History reads it again from there), with the players picked now."""
        from stats_db import StatsDB
        with StatsDB(self.db) as db:
            db.import_match("Match-2026-10-01_20-00-00-1", SAMPLE_MATCH, players=TEAM0)
        response = self.client.post("/api/v1/seasons/S1/matches/log",
                                    json={"match": SAMPLE_MATCH, "rosters": {"Varsity": TEAM0[:2]}})
        self.assertEqual(response.status_code, 200, response.text)
        with StatsDB(self.db) as db:
            self.assertEqual([r[0] for r in db._conn.execute("SELECT source FROM matches")],
                             ["Match-2026-10-01_20-00-00-1"])
            self.assertEqual({r[0] for r in db._conn.execute("SELECT player FROM match_players")}, set(TEAM0[:2]))

    def test_picked_players_who_didnt_play_are_a_400(self):
        response = self.client.post("/api/v1/seasons/S1/matches/log",
                                    json={"match": SAMPLE_MATCH, "rosters": {"Varsity": ["Nobody Here"]}})
        self.assertEqual(response.status_code, 400)
        self.assertIn("None of the players you picked", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
