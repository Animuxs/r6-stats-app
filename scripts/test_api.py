"""Tests for api.py, the REST API of the web and Unity clients (needs requirements-api.txt).
Run from the repo root:  python -m unittest discover -s scripts"""

from __future__ import annotations

import copy
import functools
import io
import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

try:
    from fastapi.testclient import TestClient

    import api
except ImportError:  # the API's packages aren't installed (they're only in requirements-api.txt)
    api = None

import season_stats
from sample_data import SAMPLE_MATCH, TEAM0

LOG = "/api/v1/seasons/S1/matches/log"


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

    @staticmethod
    def first_round() -> dict:
        """SAMPLE_MATCH with only its first round: a copy read before the match was over."""
        short = copy.deepcopy(SAMPLE_MATCH)
        short["rounds"] = short["rounds"][:1]
        return short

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

    def test_each_teams_players_have_their_rows_in_the_summary(self):
        # the web client's Team Analytics lists a team's players from the summary's players, by name
        self.client.post("/api/v1/seasons/S1/rosters", json={"team": "Varsity", "players": TEAM0 + ["Bench"]})
        body = {"match": SAMPLE_MATCH, "rosters": {"Varsity": TEAM0[:3]}}
        self.assertEqual(self.client.post("/api/v1/seasons/S1/matches/log", json=body).status_code, 200)
        summary = self.client.get("/api/v1/seasons/S1/summary").json()
        rows = {p["username"]: p for p in summary["players"]}
        [team] = summary["teams"]
        self.assertEqual(sorted(team["players"]), sorted(TEAM0[:3]))
        self.assertTrue(all(rows[name]["team"] == "Varsity" for name in team["players"]))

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

    def test_a_zipped_match_folder_is_parsed(self):  # was a 500: the upload couldn't be read as a zip
        rec = b"dissect\x00" + bytes(2000)
        zipped = io.BytesIO()
        with zipfile.ZipFile(zipped, "w") as zf:
            zf.writestr("Match-A/Match-A-R01.rec", rec)
            zf.writestr("Match-A/Match-A-R02.rec", rec)
            zf.writestr("Match-A/notes.txt", b"hello")
        with mock.patch.object(api, "r6_dissect_available", return_value=True), \
                mock.patch.object(api, "parse_match", return_value=(SAMPLE_MATCH, {}, [])) as parse:
            response = self.client.post("/api/v1/replays/parse", files=[
                ("files", ("Match-A.zip", zipped.getvalue(), "application/zip"))])
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual([m["name"] for m in response.json()["matches"]], ["Match-A"])
            self.assertEqual([Path(p).name for p in parse.call_args.args[0]], ["Match-A-R01.rec", "Match-A-R02.rec"])
            damaged = self.client.post("/api/v1/replays/parse", files=[
                ("files", ("Match-B.zip", zipped.getvalue()[:-30], "application/zip"))])
        self.assertEqual(damaged.status_code, 400, damaged.text)
        self.assertIn("Match-B.zip is not a valid zip file", damaged.json()["detail"])

    def test_school_catalog_keeps_non_ascii_names(self):
        catalog = {"schools": [{"name": "Université Laval", "teams": [{"name": "R6", "roster": ["Émile"]}]}]}
        response = self.client.post("/api/v1/schools/catalog", content=json.dumps(catalog),
                                    headers={"Content-Type": "application/json; charset=utf-8"})
        self.assertEqual(response.status_code, 200, response.text)
        schools = self.client.get("/api/v1/schools").json()["schools"]
        self.assertEqual(schools[0]["name"], "Université Laval")
        self.assertEqual(schools[0]["teams"][0]["roster"], ["Émile"])

    def test_another_sites_request_is_refused(self):
        """A web page can send a POST without the browser asking the API first (CORS) only when it isn't typed as JSON
        (FastAPI before 0.132 read one with no type at all as JSON), and can reach the API under its own name by
        pointing that name at 127.0.0.1 (DNS rebinding). Neither changes anything."""
        roster = json.dumps({"team": "Planted", "players": ["Planted Player"]})
        for content_type, refused in (("text/plain", 415), ("application/x-www-form-urlencoded", 415), ("", 415),
                                      ("multipart/form-data; boundary=x", 422)):  # a form is never read as JSON
            with self.subTest(content_type=content_type):
                headers = {"Origin": "https://evil.example", **({"Content-Type": content_type} if content_type else {})}
                response = self.client.post("/api/v1/seasons/S1/rosters", content=roster, headers=headers)
                self.assertEqual(response.status_code, refused)
        self.assertEqual(self.client.get("/api/v1/seasons/S1/summary").json()["tracked_players"], {})
        # the web client, opened here or through a forwarded port (Vite passes its requests on); Unity and scripts
        for origin in ("http://localhost:5173", "https://example-5173.app.github.dev", ""):
            with self.subTest(origin=origin):
                response = self.client.post("/api/v1/seasons/S1/rosters", json={"team": "Varsity", "players": ["Ash"]},
                                            headers={"Origin": origin} if origin else {})
                self.assertEqual(response.status_code, 200, response.text)
        catalog = json.dumps({"schools": [{"name": "Planted School", "teams": []}]})
        response = self.client.post("/api/v1/schools/catalog", content=catalog,
                                    headers={"Content-Type": "multipart/form-data; boundary=x"})
        self.assertEqual(response.status_code, 415)  # read as it comes, a catalog is only ever taken as JSON
        self.assertFalse(api._catalog_path().exists())  # nothing saved
        for host in ("rebind.evil.example", "rebind.evil.example:8000", "127.0.0.1.evil.example", "[::1"):
            with self.subTest(host=host):
                self.assertEqual(self.client.get("/api/v1/seasons", headers={"Host": host}).status_code, 400)
        for host in ("127.0.0.1:8000", "localhost:8000", "localhost", "[::1]:8000", "[::1]"):
            with self.subTest(host=host):
                self.assertEqual(self.client.get("/api/v1/health", headers={"Host": host}).status_code, 200)

    def test_another_sites_page_cant_send_replays(self):  # was: a form from any site, parsed
        """A browser sends a form from another site without asking the API first, and says it's from another site."""
        upload = {"files": ("round.rec", b"not a replay", "application/octet-stream")}
        reached = mock.patch.object(api, "r6_dissect_available", return_value=False)  # the route answers 503
        with reached:
            for site, origin, status in (("cross-site", "https://evil.example", 403), ("cross-site", "null", 403),
                                         ("cross-site", "http://localhost:5173", 503),  # the web client on its own
                                         ("same-origin", "https://example-5173.app.github.dev", 503),  # through Vite
                                         ("same-site", "http://localhost:8501", 503),  # a page on this computer
                                         ("", "", 503)):  # Unity, scripts, a browser too old to say
                with self.subTest(site=site, origin=origin):
                    headers = {k: v for k, v in (("Sec-Fetch-Site", site), ("Origin", origin)) if v}
                    response = self.client.post("/api/v1/replays/parse", files=upload, headers=headers)
                    self.assertEqual(response.status_code, status, response.text)
        response = self.client.post("/api/v1/seasons/S1/rosters", json={"team": "Planted", "players": ["Planted"]},
                                    headers={"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"})
        self.assertEqual((response.status_code, response.headers.get("access-control-allow-origin")), (403, None))
        self.assertEqual(self.client.get("/api/v1/seasons/S1/summary").json()["tracked_players"], {})

    def test_what_is_refused_says_so_to_the_web_client(self):  # was: a network error, the reason hidden
        web = {"Origin": "http://localhost:5173"}
        for response, status in ((self.client.get("/api/v1/seasons", headers={**web, "Host": "box.lan:8000"}), 400),
                                 (self.client.post("/api/v1/seasons/S1/rosters", content="{}",
                                                   headers={**web, "Content-Type": "text/plain"}), 415)):
            with self.subTest(status=status):
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.headers.get("access-control-allow-origin"), web["Origin"])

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

    def test_a_catalog_nested_too_deeply_is_turned_away_and_nothing_saved(self):
        """Python's JSON reader raises RecursionError, not ValueError, on this: a 400 saying so, not a server error."""
        response = self.client.post("/api/v1/schools/catalog", content=b"[" * 100_000,
                                    headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("nested too deeply", response.json()["detail"])
        self.assertFalse(api._catalog_path().exists())

    def test_a_match_with_values_of_the_wrong_kind_is_turned_away(self):
        """Values the stats database can't store (a list, a number past 64 bits) are a 400 saying so, not a 500."""
        for path, value in ((("team_names", 1), ["Team", "Liquid"]), (("final_score", 1), 10**30),
                            (("rounds", 0, "operators"), [1, 2]), (("rounds", 0, "site"), {"a": 1})):
            with self.subTest(path=path):
                match = copy.deepcopy(SAMPLE_MATCH)
                match["match_id"] = "wrong-" + "-".join(map(str, path))
                *parents, last = path
                target = match
                for key in parents:
                    target = target[key]
                target[last] = value
                response = self.client.post(LOG, json={"match": match, "rosters": {"Varsity": TEAM0[:2]}})
                self.assertEqual(response.status_code, 400, response.text)
                self.assertIn("That isn't a parsed match", response.json()["detail"])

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
        response = self.client.post(LOG, json={"match": SAMPLE_MATCH, "rosters": {"Varsity": TEAM0[:2]}})
        self.assertEqual(response.status_code, 200, response.text)
        with StatsDB(self.db) as db:
            self.assertEqual(db._conn.execute("SELECT match_id, source FROM matches").fetchall()[0][:],
                             (response.json()["stats_match_id"], "api:" + SAMPLE_MATCH["match_id"]))
            kept = {r[0] for r in db._conn.execute("SELECT player FROM match_players")}
        self.assertEqual(kept, set(TEAM0[:2]))
        # saved again with fewer players picked: still one match, and the season keeps everyone counted, so do these
        again = self.client.post(LOG, json={"match": SAMPLE_MATCH, "rosters": {"Varsity": TEAM0[:1]}})
        self.assertEqual(again.status_code, 200, again.text)
        with StatsDB(self.db) as db:
            self.assertEqual(db._conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0], 1)
            self.assertEqual({r[0] for r in db._conn.execute("SELECT player FROM match_players")}, set(TEAM0[:2]))

    def test_matches_uploaded_under_one_name_both_count(self):
        """Uploads not named <match>-R01.rec all parse under one name ("uploaded"). A client that sends it back as
        where the match came from doesn't get one match replacing the other: the API files each match itself."""
        from stats_db import StatsDB
        other = dict(copy.deepcopy(SAMPLE_MATCH), match_id="another-match-0002")
        for match in (SAMPLE_MATCH, other):
            response = self.client.post(LOG, json={"match": match, "source": "uploaded",
                                                   "rosters": {"Varsity": TEAM0[:2]}})
            self.assertEqual(response.status_code, 200, response.text)
        with StatsDB(self.db) as db:
            self.assertEqual(sorted(r[0] for r in db._conn.execute("SELECT match_id FROM matches")),
                             ["another-match-0002", SAMPLE_MATCH["match_id"]])

    def test_a_fuller_copy_already_in_the_stats_is_kept(self):
        """The season counts the match; the stats keep the copy from the folder that holds more of it, not a 400."""
        from stats_db import StatsDB
        with StatsDB(self.db) as db:
            db.import_match("Full-folder", SAMPLE_MATCH, players=TEAM0)
        response = self.client.post(LOG, json={"match": self.first_round(), "rosters": {"Varsity": TEAM0[:2]}})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["stats_match_id"])
        self.assertIn("Full-folder", response.json()["stats_note"])
        self.assertGreater(response.json()["rounds_logged"], 0)
        with StatsDB(self.db) as db:
            self.assertEqual([r[0] for r in db._conn.execute("SELECT source FROM matches")], ["Full-folder"])

    def test_a_copy_waiting_to_be_checked(self):
        """An earlier version added matches with everyone in them, to check. A shorter copy saved from a client
        leaves a fuller waiting one as it is; a copy as full checks it, with only the players picked."""
        from stats_db import StatsDB
        with StatsDB(self.db) as db:
            db.import_match("Match-2026-10-01_20-00-00-1", SAMPLE_MATCH)  # everyone in it
            with db._conn:
                db._move(SAMPLE_MATCH["match_id"], to_review=True)
        response = self.client.post(LOG, json={"match": self.first_round(), "rosters": {"Varsity": TEAM0[:2]}})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("Check earlier matches", response.json()["stats_note"])
        with StatsDB(self.db) as db:
            self.assertEqual(db.copy_of(SAMPLE_MATCH["match_id"])["rounds"], len(SAMPLE_MATCH["rounds"]))
        response = self.client.post(LOG, json={"match": SAMPLE_MATCH, "rosters": {"Varsity": TEAM0[:2]}})
        self.assertEqual(response.status_code, 200, response.text)
        with StatsDB(self.db) as db:
            held = db.copy_of(SAMPLE_MATCH["match_id"])
        self.assertEqual((held["waiting"], held["source"]), (False, "Match-2026-10-01_20-00-00-1"))
        self.assertEqual(set(held["players"]), set(TEAM0[:2]))

    def test_a_match_the_app_added_keeps_its_replay_folder(self):
        """Saved again from a client (which doesn't say where it read it), the match stays tied to its replay folder
        and round files (Match History reads it again from there, and a file the parser skipped isn't a new round),
        and keeps the players counted from it."""
        from stats_db import StatsDB
        files = len(SAMPLE_MATCH["rounds"]) + 1  # one round file couldn't be read
        with StatsDB(self.db) as db:
            db.import_match("Match-2026-10-01_20-00-00-1", SAMPLE_MATCH, files=files, players=TEAM0[2:4])
        response = self.client.post(LOG, json={"match": SAMPLE_MATCH, "rosters": {"Varsity": TEAM0[:2]}})
        self.assertEqual(response.status_code, 200, response.text)
        with StatsDB(self.db) as db:
            held = db.copy_of(SAMPLE_MATCH["match_id"])
        self.assertEqual((held["source"], held["files"]), ("Match-2026-10-01_20-00-00-1", files))
        self.assertEqual(set(held["players"]), set(TEAM0[:4]))

    def test_a_busy_stats_database_is_a_503_and_saving_again_adds_it(self):
        body = {"match": SAMPLE_MATCH, "rosters": {"Varsity": TEAM0[:2]}}
        with mock.patch.object(api, "StatsDB", side_effect=sqlite3.OperationalError("database is locked")):
            response = self.client.post(LOG, json=body)
        self.assertEqual(response.status_code, 503)
        self.assertIn("Save the match again", response.json()["detail"])
        again = self.client.post(LOG, json=body)  # the season skips the rounds it saved the first time
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(again.json()["stats_match_id"], SAMPLE_MATCH["match_id"])

    def test_picked_players_who_didnt_play_are_a_400(self):
        response = self.client.post("/api/v1/seasons/S1/matches/log",
                                    json={"match": SAMPLE_MATCH, "rosters": {"Varsity": ["Nobody Here"]}})
        self.assertEqual(response.status_code, 400)
        self.assertIn("None of the players you picked", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
