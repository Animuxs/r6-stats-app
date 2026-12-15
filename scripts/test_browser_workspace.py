"""The portable browser workspace must use the desktop's confirmed-player semantics."""
import ast
import base64
import copy
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "browser"))
import bridge
import demo_season

BROWSER = Path(__file__).resolve().parents[1] / "browser"


class TestMatchday(unittest.TestCase):
    def test_the_same_match_types_and_years_as_the_desktop(self):
        """A fixture saved in the browser is one the desktop (and the bridge, which checks it) takes."""
        from matchday_data import KINDS, YEARS

        script = (BROWSER / "matchday.js").read_text(encoding="utf-8")
        select = re.search(r'<select id="md-kind">(.*?)</select>', script).group(1)
        self.assertEqual(tuple(re.findall(r"<option>(.*?)</option>", select)), KINDS)
        self.assertIn(f'min="{YEARS[0]}-01-01" max="{YEARS[-1]}-12-31"', script)
        self.assertIn(f">={YEARS[0]}&&Number(year[1])<={YEARS[-1]}", script)

    def test_the_calendar_and_plan_are_the_desktops(self):
        """The page's Add to calendar file and Post the plan message are the Windows app's, for its upcoming matches."""
        from datetime import date

        from matchday_data import MatchdayWorkspace, calendar_file, team_post
        from metrics_engine import DISCORD_LIMIT

        plan = {"fixtures": [
            {"id": "a", "opponent": "Owls", "when": "2030-03-02T19:00:00", "timezone": "Central Time",
             "kind": "League · BO5", "team": "Varsity"},
            {"id": "b", "opponent": "Foxes", "when": "2030-03-09T18:30:00", "timezone": "Moon Time",
             "kind": "League · BO3", "team": "Varsity"},
            {"id": "c", "opponent": "Past", "when": "2020-01-01T19:00:00", "timezone": "Central Time",
             "kind": "Other", "team": ""}],
            "availability": {"Ana": "Confirmed"}, "notes": "Smokes on B"}
        workspace, day = MatchdayWorkspace.from_dict(plan), date(2030, 1, 1)
        files = json.loads(bridge.matchday_files(json.dumps(plan), json.dumps(["Ana", "Ben", 7]), "2030-01-01"))
        not_a_roster = json.loads(bridge.matchday_files(json.dumps(plan), '{"Ana": 1}', "2030-01-01"))
        self.assertEqual(not_a_roster["post"], team_post(workspace, [], DISCORD_LIMIT, day))
        self.assertEqual(files["post"], team_post(workspace, ["Ana", "Ben"], DISCORD_LIMIT, day))
        self.assertIn("Owls", files["post"])
        self.assertEqual(files["unknownZones"], ["Moon Time"])
        self.assertTrue(files["zones"])
        calendar = files["calendar"].split("\r\n")
        stamps = [line for line in calendar if line.startswith("DTSTAMP")]
        self.assertEqual(files["calendar"].count("BEGIN:VEVENT"), 2)  # the one already played is left out
        self.assertEqual([line for line in calendar if not line.startswith("DTSTAMP")],
                         [line for line in calendar_file(workspace.upcoming(day)).split("\r\n")
                          if not line.startswith("DTSTAMP")])
        self.assertEqual(len(stamps), 2)

        nothing = json.loads(bridge.matchday_files(json.dumps(plan), "[]", "2031-01-01"))
        self.assertEqual(nothing["calendar"], "")  # nothing left to add: the page says so
        self.assertEqual(nothing["unknownZones"], [])
        self.assertTrue(json.loads(bridge.matchday_files(json.dumps(plan), "[]", "not a day"))["post"])
        for unset in ("0001-01-01", "9999-12-31"):  # a clock that was never set: the date here instead
            self.assertTrue(json.loads(bridge.matchday_files(json.dumps(plan), "[]", unset))["post"])

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_fixture_times_read_as_the_desktops(self):
        """Upcoming matches say when as the Windows app does: "Thu, Dec 17 · 19:00 · Central Time", no zone if none."""
        from matchday_data import fixture_detail, fixture_when

        script = (BROWSER / "matchday.js").read_text(encoding="utf-8")
        function = re.search(r"^  (function fixtureWhen\(when\)\{.*\})$", script, re.M).group(1)
        label = re.search(r"^  (function fixtureLabel\(f\)\{.*\})$", script, re.M).group(1)
        fixtures = [{"when": "2026-12-17T19:00:00", "timezone": "Central Time"}, {"when": "2027-01-01T00:05:00", "timezone": ""},
                    {"when": "2028-02-29T23:59:00"}]
        whens = ["2026-12-17T19:00:00", "2027-01-01T00:05:00", "2028-02-29T23:59:00", "2030-03-09T18:30:00",
                 "2100-12-31T07:00:00", "2000-01-03T12:00:00"]
        done = subprocess.run([shutil.which("node"), "-e", f"{function}\nconsole.log(JSON.stringify("
                               f"{json.dumps(whens)}.map(fixtureWhen)))"],
                              capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
        self.assertEqual(json.loads(done.stdout), [fixture_when({"when": w}, zone=False) for w in whens])
        labels = subprocess.run([shutil.which("node"), "-e", f"{function}\n{label}\nconsole.log(JSON.stringify("
                                 f"{json.dumps(fixtures)}.map(fixtureLabel)))"],
                                capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
        self.assertEqual(json.loads(labels.stdout), [fixture_when(f) for f in fixtures])
        detail = re.search(r"^  (function fixtureDetail\(f\)\{.*\})$", script, re.M).group(1)
        kinds = [{"team": "Lakeside", "kind": "League · BO3"}, {"team": "", "kind": "Practice · BO3"}, {"kind": "Tournament"},
                 {"team": "Lakeside", "kind": ""}, {}]
        details = subprocess.run([shutil.which("node"), "-e", f"{detail}\nconsole.log(JSON.stringify("
                                  f"{json.dumps(kinds)}.map(fixtureDetail)))"],
                                 capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
        self.assertEqual(json.loads(details.stdout), [fixture_detail(f) for f in kinds])
        # both the panel and the saved-fixture list say it this way, not "2026-12-17 · 19:00"
        self.assertEqual(script.count("${esc(fixtureLabel(f))}"), 2)
        self.assertNotIn('replace("T"," · ")', script)

    def test_the_page_offers_them(self):
        script = (BROWSER / "matchday.js").read_text(encoding="utf-8")
        for control in ("Add to calendar (.ics)", "Post the plan", "matchday_files", "ui.zones()"):
            self.assertIn(control, script)
        self.assertIn("zones:loadZones", (BROWSER / "index.html").read_text(encoding="utf-8"))


class TestSharedHelpers(unittest.TestCase):
    def test_every_helper_the_tabs_call_is_one_the_page_shares(self):
        """A tab calling a ui.<helper> that window.R6UI leaves out breaks only when that tab draws."""
        shared = re.search(r"window\.R6UI = \{(.*?)\};", (BROWSER / "index.html").read_text(encoding="utf-8"))
        self.assertIsNotNone(shared, "index.html no longer shares its helpers as window.R6UI")
        names = {entry.split(":")[0].strip() for entry in shared.group(1).split(",")}
        for script in sorted(BROWSER.glob("*.js")):
            for name in sorted(set(re.findall(r"\bui\.(\w+)", script.read_text(encoding="utf-8")))):
                with self.subTest(script=script.name, helper=name):
                    self.assertIn(name, names)

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_what_went_wrong_reads_as_words_not_a_traceback(self):
        """Python's errors reach the page with their whole traceback: a ValueError's own words are shown (the
        bridge's checks write them for people), anything else what to do, never the traceback."""
        from matchday_data import MatchdayWorkspace

        try:
            MatchdayWorkspace.from_dict({"fixtures": "x"})
        except ValueError as exc:
            said = str(exc)
        page = (BROWSER / "index.html").read_text(encoding="utf-8")
        problem = re.search(r"^  (function problem\(.*?^  \})$", page, re.M | re.S).group(1)
        traceback = 'Traceback (most recent call last):\n  File "/home/pyodide/bridge.py", line 263, in workspace\n'
        errors = ["new Error('Choose a workspace backup under 150 MB.')",
                  f"{{name:'PythonError',message:{json.dumps(traceback + 'ValueError: ' + said + chr(10))}}}",
                  f"{{name:'PythonError',message:{json.dumps(traceback + 'TypeError: unhashable type')}}}"]
        done = subprocess.run([shutil.which("node"), "-e", f"{problem}\nconsole.warn=()=>{{}};\nconst e=[{','.join(errors)}];\n"
                               "console.log(JSON.stringify([...e.map(x=>problem(x)), problem(e[2], 'Not restored.')]))"],
                              capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
        plain, own, other, told = json.loads(done.stdout)
        self.assertEqual((plain, own, told), ("Choose a workspace backup under 150 MB.", said, "Not restored."))
        self.assertNotIn("Traceback", other)
        self.assertIn("report it", other)
        for script in sorted(BROWSER.glob("*.js")):  # every page shows errors this way
            with self.subTest(script=script.name):
                self.assertNotRegex(script.read_text(encoding="utf-8"), r"notify\((e|error)\.message")

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_a_backup_with_a_matchs_seasons_garbled_is_turned_away(self):
        """A match's seasons are a list of names: a backup saying otherwise would break Season Tracker, Match day,
        Charts and Ask once restored, so it isn't."""
        script = (BROWSER / "workspace.js").read_text(encoding="utf-8")
        validate = re.search(r"^  (function validate\(value\) \{.*?^  \})$", script, re.M | re.S).group(1)
        match = {"key": "a.rec", "data": {"players": [], "rounds": []}, "players": []}
        seasons = [{}, {"seasons": ["current", "Fall"]}, {"season": "current"}, {"season": None},
                   {"seasons": 5}, {"seasons": [5]}, {"seasons": "current"}, {"season": {"a": 1}}, {"season": 3}]
        backups = [{"version": 1, "teams": {}, "matches": [dict(match, **extra)]} for extra in seasons]
        done = subprocess.run([shutil.which("node"), "-e", f"const profiles={{directory:d=>d}};\n{validate}\n"
                               f"console.log(JSON.stringify({json.dumps(backups)}.map(b=>{{try{{validate(b);return 'ok';}}"
                               "catch(e){return e.message;}})))"],
                              capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
        self.assertEqual(json.loads(done.stdout), ["ok"] * 4 + ["A saved match is incomplete."] * 5)

    @staticmethod
    def tables(*calls: str) -> list[str]:
        """What tables.js draws for each call of table(...), as the page runs it."""
        script = (BROWSER / "tables.js").read_text(encoding="utf-8")
        page = "const window={R6UI:{esc:s=>String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;')}};\n"
        done = subprocess.run([shutil.which("node"), "-e", f"{page}{script}\nconst table=window.R6Tables.table;\n"
                               f"console.log(JSON.stringify([{','.join(calls)}]))"],
                              capture_output=True, text=True, encoding="utf-8", check=True, timeout=30)
        return json.loads(done.stdout)

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_the_assistants_markdown_reads_as_the_windows_app_draws_it(self):
        """Ask's replies are Markdown (st.markdown draws them on the Windows app): names come escaped (ui.md), so
        "_Sniper_" reads as written; anything that looks like HTML is shown as text."""
        from ui import md

        script = (BROWSER / "markdown.js").read_text(encoding="utf-8")
        page = ("const window={R6UI:{esc:s=>String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;')"
                ".replace(/>/g,'&gt;').replace(/\"/g,'&quot;')}};\n")
        replies = [f"**K/D of {md('_Sniper_')}**: 1.20", "### Your analysis\n\nYou: 12 matches.\n\n**Strengths**\n"
                   "- **Opening duels**: 18\n- an _item_\n\n1. one\n2. two", md("<img src=x onerror=alert(1)>"),
                   "<script>x</script> a*b*c snake_case `co*de`", "one\ntwo"]
        done = subprocess.run([shutil.which("node"), "-e", f"{page}{script}\nconsole.log(JSON.stringify("
                               f"{json.dumps(replies)}.map(window.R6Markdown.html)))"],
                              capture_output=True, text=True, encoding="utf-8", check=True, timeout=30)
        name, analysis, image, tags, lines = json.loads(done.stdout)
        self.assertEqual(name, "<p><b>K/D of _Sniper_</b>: 1.20</p>")
        self.assertEqual(analysis, "<h4>Your analysis</h4><p>You: 12 matches.</p><p><b>Strengths</b></p><ul><li><b>"
                                   "Opening duels</b>: 18</li><li>an <i>item</i></li></ul><ol><li>one</li><li>two</li></ol>")
        self.assertEqual(image, "<p>&lt;img src=x onerror=alert(1)&gt;</p>")
        self.assertEqual(tags, "<p>&lt;script&gt;x&lt;/script&gt; a*b*c snake_case <code>co*de</code></p>")
        self.assertEqual(lines, "<p>one<br>two</p>")

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_numbers_read_as_the_ask_engine_shows_them(self):
        """Ask's answers carry each column's kind; the page shows each as the Windows app does (ask_engine.fmt)."""
        from ask_engine import fmt

        values = {"ratio": [1, 0.6, 1.294], "pct": [66.7, 0, 100], "eps": [112, 98], "count": [3, 0],
                  "signed": [3, -2, 0]}
        calls = [f"table({json.dumps([{'x': v} for v in shown])},{{formats:{{x:{json.dumps(kind)}}}}})"
                 for kind, shown in values.items()]
        for (kind, shown), drawn in zip(values.items(), self.tables(*calls)):
            with self.subTest(kind=kind):
                self.assertEqual(re.findall(r"<td>(.*?)</td>", drawn), [fmt(v, kind) for v in shown])

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_without_kinds_a_table_reads_as_the_windows_apps(self):
        rows = [{"Operator": "Ash", "Round win %": 41.7, "K/D": 1, "played_at": None},
                {"Operator": "Thorn", "Round win %": 50, "K/D": 0.6, "played_at": "Oct 9"}]
        drawn, empty, said = self.tables(f"table({json.dumps(rows)})", "table([])", "table([],{empty:'None yet'})")
        self.assertEqual(re.findall(r"<td>(.*?)</td>", drawn), ["Ash", "42%", "1.00", "—", "Thorn", "50%", "0.60", "Oct 9"])
        self.assertEqual(re.findall(r'<th scope="col">(.*?)</th>', drawn), ["Operator", "Round win %", "K/D", "Played At"])
        self.assertEqual((empty, said), ("", "None yet"))


class DemoSeason:
    """The demo season's matches in the page's workspace, and the Windows app's stats database of the same."""

    def setUp(self):
        self.season = demo_season.season()
        self.state = {"matches": [{"key": key, "data": match, "players": demo_season.ROSTER, "season": ""}
                                  for key, match in self.season.items()],
                      "teams": {demo_season.TEAM: demo_season.ROSTER}, "viewer": demo_season.ROSTER[1]}

    def desktop(self):
        """The stats database the Windows app would have for the same matches."""
        from tempfile import TemporaryDirectory

        from stats_db import StatsDB

        db = self.enterContext(StatsDB(Path(self.enterContext(TemporaryDirectory())) / "stats.db"))
        for key, match in self.season.items():
            db.import_match(key, match, players=demo_season.ROSTER, files=len(match.get("rounds", [])))
        db.viewer = demo_season.ROSTER[1]
        return db


class TestPlayers(DemoSeason, unittest.TestCase):
    """The page's Players: the Windows app's profile and comparison, from the same matches (player_profile)."""

    def player(self, **args):
        return json.loads(bridge.workspace(json.dumps(self.state), "player", json.dumps(args)))

    def test_a_profile_is_the_windows_apps(self):
        from ask_engine import METRICS
        from player_profile import HEADLINE, player_choices, profile, profile_sheets

        shown = self.player()
        db = self.desktop()
        self.assertEqual(shown["choices"], [list(c) for c in player_choices(db)])
        me = demo_season.ROSTER[1]
        self.assertEqual(shown["player"], me.casefold())  # you first
        self.assertEqual(shown["choices"][0][1], f"{me} (you)")
        desktop = profile(db, me)
        self.assertEqual(shown["headline"], [{"label": METRICS[k].label, "value": desktop.show(k)} for k in HEADLINE])
        self.assertEqual(shown["sheets"], json.loads(json.dumps(profile_sheets(desktop))))
        self.assertEqual(shown["about"], f"{me} over 12 matches and {desktop.stats['rounds']} rounds")
        self.assertEqual(shown["file"], f"{me}_profile")
        self.assertEqual(shown["card"], f"12 matches · {desktop.stats['rounds']} rounds")  # as the desktop's card says
        self.assertEqual(shown["cardFile"], f"{me.casefold()}_player_card")
        self.assertTrue(shown["discord"].startswith(f"**{shown['about']}**\n**Profile**"))
        self.assertLessEqual(len(shown["discord"]), 2000)
        self.assertEqual(set(shown["sides"]), {"attack", "defense"})
        self.assertTrue(shown["streak"].startswith(f"{me} is "))
        self.assertNotIn("xlsx", shown)  # only made when it's downloaded

    def test_the_workbook_has_a_sheet_a_table(self):
        shown = self.player(player=demo_season.ROSTER[0], xlsx=True)
        self.assertEqual(shown["player"], demo_season.ROSTER[0].casefold())
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(shown["xlsx"]))) as book:
            names = book.read("xl/workbook.xml").decode()
        for sheet in shown["sheets"]:
            self.assertIn(f'name="{sheet}"', names)

    def test_two_players_side_by_side(self):
        from player_profile import comparison, comparison_table, profile, verdict

        a, b = demo_season.ROSTER[0], demo_season.ROSTER[2]
        shown = self.player(player=a.upper(), vs=b)
        db = self.desktop()
        one, two = profile(db, a), profile(db, b)
        rows = comparison(one, two)
        self.assertEqual((shown["player"], shown["vs"], shown["vsName"]), (a.casefold(), b.casefold(), b))
        self.assertEqual(shown["table"], comparison_table(one, two, rows))
        self.assertEqual(shown["verdict"], verdict(one, two, rows))
        self.assertEqual(shown["record"][:2], ["Matches as teammates: 12", "Record together: 6–6 (50% won)"])
        self.assertEqual(list(shown["maps"]), [a, b])
        self.assertNotIn("sheets", shown)

    def test_picks_that_arent_players(self):
        me = demo_season.ROSTER[1].casefold()
        for args in ({"player": "nobody"}, {"player": 5}, {"player": None, "vs": "nobody"}, {"player": me, "vs": me},
                     {"player": ["x"], "vs": {"y": 1}}, {"vs": me}):
            shown = self.player(**args)
            self.assertEqual(shown["player"], me, args)
            self.assertNotIn("vs", shown, args)
        self.state["matches"] = []
        self.assertEqual(self.player(), {"choices": []})

    def test_the_page_offers_it(self):
        page, script = (BROWSER / "index.html").read_text(encoding="utf-8"), (BROWSER / "players.js").read_text(encoding="utf-8")
        self.assertIn('id="tab-players"', page)
        self.assertIn('id="players-content"', page)
        self.assertIn('"players"', re.search(r"const tabs = \[(.*?)\]", page).group(1))
        self.assertIn('HERE / "players.js"', (BROWSER / "build.py").read_text(encoding="utf-8"))
        self.assertIn('ctx.engine("player",picked)', script)
        self.assertIn("xlsx:true", script)
        self.assertIn("window.R6Pictures.card(p.name,p.card,", script)  # the desktop's player_card_png, on a canvas
        self.assertNotIn("innerHTML=p.", script)  # every name goes through esc()


class TestRecentForm(DemoSeason, unittest.TestCase):
    """Match day's Recent form on the page is the Windows app's (matchday_data.recent_form_html)."""

    def test_the_same_rows_as_the_windows_app(self):
        from matchday_data import recent_form_html

        shown = json.loads(bridge.workspace(json.dumps(self.state)))
        db = self.desktop()
        self.assertEqual(shown["form"], recent_form_html(db.match_list(db.me())))
        self.assertEqual(shown["form"].count('class="md-recent"'), 5)
        script = (BROWSER / "matchday.js").read_text(encoding="utf-8")
        self.assertIn("recentHtml=info.form", script)
        self.assertNotIn("m.score0", script)  # the score is from your side, worked out once, in Python

    def test_upcoming_opponents_with_your_record_against_them(self):
        """The panel's next opponents each come with the Windows app's head-to-head line, in the order asked."""
        from matchday_data import head_to_head

        asked = ["Metro Tech", "Somebody New", "harbor state", "x" * 400, "Pine Valley"]
        shown = json.loads(bridge.workspace(json.dumps(self.state), "overview", json.dumps({"opponents": asked})))
        db = self.desktop()
        self.assertEqual(shown["records"], [head_to_head(db, name) for name in ["Metro Tech", "Somebody New",
                                                                                 "harbor state"]])  # three at most
        self.assertTrue(shown["records"][0].startswith("Your record: "))
        self.assertEqual(shown["records"][1], "First meeting in your stats")
        self.assertEqual(json.loads(bridge.workspace(json.dumps(self.state)))["records"], [])  # only when asked
        self.assertEqual(json.loads(bridge.workspace(json.dumps(self.state), "overview",
                                                     json.dumps({"opponents": "Metro Tech"})))["records"], [])


class TestAssistant(DemoSeason, unittest.TestCase):
    """The page's Ask answers with the Windows app's assistant (assistant.answer_anything): the same words, the
    viewer's own clock, Match day's fixtures; links to the page's own tabs, and tasks it can't do said plainly."""
    NOW = "2026-12-14T21:30:00"

    def ask(self, question: str, **args) -> dict:
        return json.loads(bridge.workspace(json.dumps(self.state), "ask",
                                           json.dumps({"question": question, "now": self.NOW, **args})))

    def test_the_same_reply_as_the_windows_apps_ask(self):
        from datetime import datetime

        from assistant import answer_anything

        db = self.desktop()
        for question in ["Analyze my stats", "what is KOST", "who should I bench?", "hi", "2+2", "blah zzz",
                         "How did I do this week?", "What's my best map?"]:
            with self.subTest(question):
                shown = self.ask(question)
                reply = answer_anything(question, db, page="ask", now=datetime.fromisoformat(self.NOW),
                                        fixtures=lambda: [])
                self.assertEqual((shown["kind"], shown["answered"]), (reply.kind, reply.answered))
                if reply.kind == "stats" and reply.answer is not None:
                    self.assertEqual(shown["answer"]["headline"], reply.answer.headline)
                    self.assertEqual(shown["rows"], json.loads(json.dumps(reply.table[1])))
                else:
                    self.assertEqual(shown["text"], reply.text)
                self.assertEqual(shown["suggestions"], reply.next_questions()[:3])

    def test_this_week_is_the_viewers_and_a_clock_that_isnt_one_is_left_out(self):
        later = self.ask("How did I do this week?", now="2026-10-10T12:00:00")["answer"]["headline"]
        self.assertNotEqual(later, self.ask("How did I do this week?")["answer"]["headline"])
        # a computer's clock that was never set is left out too: "this week" from year 1 is out of range
        for clock in ["garbage", "2026-12-14T21:30:00+05:00", 7, "9" * 500, None, "0001-01-01T00:00:00",
                      "9999-12-31T23:59:59"]:
            with self.subTest(clock=clock):
                self.assertEqual(self.ask("What's my best map?", now=clock)["kind"], "stats")
                self.assertEqual(self.ask("How did I do this week?", now=clock)["kind"], "stats")
                self.assertNotIn("error", json.loads(bridge.workspace(json.dumps(self.state), "chart", json.dumps(
                    {"request": "My K/D this week", "now": clock}))))

    def test_the_next_match_is_match_days(self):
        self.state["matchday"] = {"fixtures": [{"id": "f1", "opponent": "Metro Tech", "when": "2026-12-17T19:00:00",
                                                "kind": "League"}], "availability": {}, "notes": ""}
        shown = self.ask("When's our next match?")
        self.assertIn("**Metro Tech**", shown["text"])
        self.assertIn(["matchday", "Match day"], shown["links"])
        self.state.pop("matchday")
        self.assertNotIn("Metro Tech", self.ask("When's our next match?")["text"])

    def test_links_are_the_pages_own_tabs(self):
        tabs = re.search(r"const tabs = \[(.*?)\];", (BROWSER / "index.html").read_text(encoding="utf-8")).group(1)
        for question in ["Analyze my stats", "take me to team analytics", "compare me and Sens", "make the text bigger",
                         "open the heatmaps", "How do I add my matches?", "My K/D over time chart"]:
            with self.subTest(question):
                for tab, *_ in self.ask(question)["links"]:
                    self.assertIn(f'"{tab}"', tabs)
                    self.assertNotEqual(tab, "ask")
        self.assertEqual(self.ask("take me to team analytics")["links"][0], ["teams", "Open Team Analytics"])
        me, other = (name.casefold() for name in demo_season.ROSTER[1:3])  # Players opens on the two compared
        self.assertIn(["players", "See them side by side on Players", {"player": me, "vs": other}],
                      self.ask(f"compare me and {demo_season.ROSTER[2]}")["links"])
        chart = self.ask("My K/D over time chart")  # drawn as Charts draws the same request
        drawn = json.loads(bridge.workspace(json.dumps(self.state), "chart",
                                            json.dumps({"request": "My K/D over time chart", "now": self.NOW})))
        self.assertEqual(chart["chart"], {k: v for k, v in drawn.items() if k != "examples"})
        self.assertNotIn("charts", [tab for tab, _ in chart["links"]])  # its own button: Change it on Charts

    def test_a_task_changes_nothing_and_says_so(self):
        for question in ["mark my last match as a scrim", "add a note to my last match: retakes",
                         "set my K/D goal to 1.2", "check for updates", "dock left"]:
            with self.subTest(question):
                shown = self.ask(question)
                self.assertEqual(shown["kind"], "task")
                self.assertNotIn("task", shown)
                self.assertIn("this page", shown["text"])
        self.assertEqual(self.ask("make the text bigger")["links"], [["theme", "Theme"]])
        coach = self.ask("open the coach page")  # a page only the Windows app has: what it is, and that it's there
        self.assertTrue(coach["text"].endswith("That page is the Windows app's: this one doesn't have it."), coach)
        self.assertEqual(coach["links"], [])
        self.assertEqual(self.ask("open my last match")["open"], max(self.season))  # its key, which has its time

    def test_the_report_is_githubs_page_with_the_question_and_never_the_stats(self):
        from urllib.parse import parse_qs, urlsplit

        shown = self.ask("blah zzz")
        url = json.loads(bridge.question_report(json.dumps({
            "question": "blah zzz", "answer": shown["summary"], "understood": "",
            "comment": "a <b>thing</b>", "version": "9.9.9", "repo": "someone/r6-dissect"})))["url"]
        parts = urlsplit(url)
        self.assertEqual((parts.scheme, parts.netloc, parts.path), ("https", "github.com", "/someone/r6-dissect/issues/new"))
        body = parse_qs(parts.query)["body"][0]
        self.assertIn("> blah zzz", body)
        self.assertIn("a <b>thing</b>", body)
        self.assertIn("9.9.9", body)
        for player in demo_season.ROSTER:
            self.assertNotIn(player, body)
        for bad in [{"question": "x", "repo": "https://evil.example/x"}, {"question": "x", "repo": "a/b/c"},
                    {"question": " ", "repo": "a/b"}, {"question": 5, "repo": "a/b"}]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                bridge.question_report(json.dumps(bad))


class TestCharts(DemoSeason, unittest.TestCase):
    """The page's Charts: a request in plain English read and worked out by the Windows app's chart engine."""

    def chart(self, **args):
        return json.loads(bridge.workspace(json.dumps(self.state), "chart", json.dumps(args)))

    def test_with_no_request_it_offers_the_windows_apps_examples(self):
        import charts
        from chart_engine import ADVANCED_EXAMPLES, EXAMPLES

        self.assertIs(charts.EXAMPLES, EXAMPLES)  # one list, on both
        for request in ("", "   ", None, 5):
            self.assertEqual(self.chart(request=request), {"examples": EXAMPLES + ADVANCED_EXAMPLES}, request)

    def test_a_chart_is_the_windows_apps(self):
        from ask_engine import Vocab
        from chart_engine import build, describe, parse

        db = self.desktop()
        vocab = Vocab.from_db(db)
        for request in ("My K/D over time", "Win rate by map", "Heatmap of win rate by map and side",
                        "Scatter K/D vs KOST for every player", "Box plot of kills by side", "Stacked bar of kills by map"):
            shown, spec = self.chart(request=f"  {request} "), parse(request, vocab)
            desktop = build(spec, db, vocab)
            self.assertEqual((shown["request"], shown["kind"], shown["x"]), (request, spec.kind, spec.x))
            self.assertEqual((shown["title"], shown["about"]), (desktop.title, describe(desktop)))
            self.assertEqual(shown["table"], json.loads(json.dumps(desktop.table())))
            self.assertEqual([(r["x"], r["y"], r.get("series"), r.get("x2")) for r in shown["rows"]],
                             [(r["x"], r["y"], r.get("series"), r.get("x2")) for r in desktop.rows])
            self.assertEqual((shown["xLabel"], shown["yLabel"], shown["format"]), (desktop.x_label, desktop.y_label,
                                                                                   desktop.y_format))
            self.assertTrue(shown["discord"].startswith(f"**{desktop.title}**\n{describe(desktop)}\n**The numbers**"))
            self.assertLessEqual(len(shown["discord"]), 2000)
            self.assertNotIn("xlsx", shown)
        # each match named as the Windows app's tooltip names it: its day and map
        self.assertRegex(self.chart(request="My K/D over time")["rows"][0]["name"], r"^\w{3} \d+, .* · ")

    def test_the_workbook_has_the_charts_numbers(self):
        shown = self.chart(request="Win rate by map", xlsx=True)
        self.assertEqual(shown["file"], "Win_by_map")
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(shown["xlsx"]))) as book:
            self.assertIn('name="Chart"', book.read("xl/workbook.xml").decode())
            cells = book.read("xl/worksheets/sheet1.xml").decode()
        for row in shown["table"]:
            self.assertIn(row["Map"], cells)

    def test_this_week_is_the_viewers(self):
        """The page sends the viewer's own clock (the server's is UTC), so "this week" is theirs, as on the Windows app."""
        week = "My K/D this week"
        self.assertTrue(self.chart(request=week, now="2026-10-09T23:00:00")["rows"])  # the week of the demo's last match
        self.assertEqual(self.chart(request=week, now="2031-01-01T12:00:00")["rows"], [])
        script = (BROWSER / "charts.js").read_text(encoding="utf-8")
        calls = re.findall(r'ctx\.engine\("chart",\{[^}]*\}', script)
        self.assertEqual(len(calls), 3)
        for call in calls:
            self.assertIn("now:ctx.now()", call)
        self.assertIn("now:localNow", (BROWSER / "workspace.js").read_text(encoding="utf-8"))

    def test_a_long_request_is_cut_and_nothing_found_says_so(self):
        self.assertEqual(len(self.chart(request="My K/D over time " + "x" * 400)["request"]), 300)
        shown = self.chart(request="My K/D on Chalet in losses")
        self.assertEqual((shown["rows"], shown["table"]), ([], []))  # the page draws nothing and offers no downloads
        self.assertEqual(shown["notes"], ["No matches found for that. Try fewer filters, or another stat or grouping."])

    def test_the_page_offers_it(self):
        page, script = (BROWSER / "index.html").read_text(encoding="utf-8"), (BROWSER / "charts.js").read_text(encoding="utf-8")
        build = (BROWSER / "build.py").read_text(encoding="utf-8")
        self.assertIn('id="tab-charts"', page)
        self.assertIn('id="charts-content"', page)
        self.assertIn('"charts"', re.search(r"const tabs = \[(.*?)\]", page).group(1))
        self.assertIn('"chart_engine.py"', build)
        # the shared tables and pictures load before the pages that use them
        self.assertLess(build.index('"tables.js"'), build.index('"players.js"'))
        self.assertLess(build.index('"pictures.js"'), build.index('"charts.js"'))
        self.assertLess(build.index('"tables.js"'), build.index('"charts.js"'))
        self.assertIn("table=window.R6Tables.table", (BROWSER / "players.js").read_text(encoding="utf-8"))
        self.assertIn('ctx.engine("chart",{request', script)
        self.assertIn("window.R6Pictures.chart(c.title,", script)
        self.assertIn("ctx.csv(c.table)", script)
        self.assertNotIn("innerHTML=c.", script)  # every title and name goes through esc()
        # eight series colors, each its own: a ninth series isn't given a color that's already used
        colors = re.findall(r'"(#[0-9a-f]{6})"', re.search(r"const SERIES=\[(.*?)\];", script).group(1))
        self.assertEqual(len(colors), 8)
        self.assertEqual(len(set(colors)), 8)
        self.assertIn("names.slice(0,SERIES.length)", script)


class TestScout(unittest.TestCase):
    """Match day's Scout an opponent in the page: the Windows app's report, from the same matches."""

    def setUp(self):
        from datetime import date

        from matchday_data import demo_workspace

        self.today = date.today()
        self.season = demo_season.season()
        # the demo season as the page holds it (R6.demoSeason, R6.demoTeam, R6.matchdayDemo)
        self.state = {"matches": [{"key": key, "data": match, "players": demo_season.ROSTER, "season": ""}
                                  for key, match in self.season.items()],
                      "teams": {demo_season.TEAM: demo_season.ROSTER}, "demo": True,
                      "matchday": demo_workspace(self.today).to_dict()}

    def scout(self, **args):
        args.setdefault("today", self.today.isoformat())
        return json.loads(bridge.workspace(json.dumps(self.state), "scout", json.dumps(args)))

    def test_a_day_that_isnt_the_viewers_is_the_date_here(self):
        for day in ("not a day", "0001-01-01", "9999-12-31", 7, None):  # a clock that was never set, or none
            with self.subTest(day=day):
                self.assertEqual(self.scout(today=day)["choices"][0], "Metro Tech")

    def test_the_next_opponent_and_the_windows_apps_report(self):
        from tempfile import TemporaryDirectory

        from scouting import opponent_choices, scout
        from stats_db import StatsDB
        from table_text import chat_message

        report = self.scout(team=demo_season.TEAM)
        self.assertEqual(report["choices"][0], "Metro Tech")  # the next fixture's opponent
        self.assertEqual(report["opponent"], "Metro Tech")
        self.assertNotIn("xlsx", report)  # only made when it's downloaded
        with TemporaryDirectory() as folder, StatsDB(Path(folder) / "stats.db") as db:
            for key, match in self.season.items():
                db.import_match(key, match, players=demo_season.ROSTER, files=len(match.get("rounds", [])))
            db.save_roster(demo_season.TEAM, demo_season.ROSTER)
            from matchday_data import demo_workspace
            self.assertEqual(report["choices"], opponent_choices(db, demo_workspace(self.today).upcoming(self.today)))
            desktop = scout(db, "Metro Tech", team=demo_season.ROSTER)
        self.assertEqual(report["sheets"], json.loads(json.dumps(desktop.sheets())))
        self.assertEqual(report["headline"], desktop.headline)
        self.assertTrue(report["vetoAdvice"].startswith("Pick "))
        self.assertEqual(report["vetoAdvice"], desktop.veto_advice)
        self.assertTrue(report["discord"].startswith("**Scouting Metro Tech**"))
        self.assertLessEqual(len(report["discord"]), 2000)
        self.assertEqual(report["discord"], chat_message(
            "\n".join([f"**Scouting {desktop.opponent}**", desktop.headline, desktop.veto_advice]), desktop.sheets()))
        self.assertEqual(report["file"], "scouting_Metro_Tech")

    def test_another_opponent_a_workbook_and_odd_requests(self):
        other = self.scout()["choices"][-1]
        picked = self.scout(opponent=other, xlsx=True)
        self.assertEqual(picked["opponent"], other)
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(picked["xlsx"]))) as book:
            self.assertIsNone(book.testzip())
        self.assertEqual(self.scout(opponent="Nobody we know")["opponent"], "Metro Tech")  # back to the next one
        self.assertEqual(self.scout(team=5)["opponent"], "Metro Tech")  # not a team: just you
        self.assertIn("Map veto", self.scout(team="Not saved")["sheets"])  # just you have a map pool too
        self.state["matches"] = []  # no replays: only the fixtures' opponents
        self.assertEqual(self.scout()["choices"], ["Metro Tech", "Northgate Esports", "Harbor State"])
        self.state.pop("matchday")
        self.assertEqual(self.scout(), {"choices": []})

    def test_the_plan_takes_the_scouted_veto(self):
        plan = json.dumps(self.state["matchday"])
        files = json.loads(bridge.matchday_files(plan, "[]", self.today.isoformat(), "Pick Bank: 60% ..."))
        self.assertIn("\nMap veto: Pick Bank: 60% ...\n", files["post"])

    def test_the_veto_picture_is_drawn_as_the_windows_app_draws_it(self):
        import scoreboard_image as si

        script = (BROWSER / "matchday.js").read_text(encoding="utf-8")
        pictures = (BROWSER / "pictures.js").read_text(encoding="utf-8")
        found = dict(re.findall(r'(\w+):("[^"]*"|\d+)', re.search(r"const PICTURE=\{(.*?)\};", pictures, re.S).group(1)))
        self.assertEqual(found, {
            "background": f'"{si.BACKGROUND}"', "panel": f'"{si.PANEL}"', "stripe": f'"{si.STRIPE}"', "text": f'"{si.TEXT}"',
            "dim": f'"{si.DIM}"', "pad": str(si.PAD), "row": str(si.ROW), "cell": str(si.CELL_PAD), "name": str(si.MAX_NAME),
            "min": str(si.TABLE_MIN_WIDTH), "most": str(si.TABLE_MAX_ROWS), "bar": str(si.BAR), "footer": f'"{si.FOOTER}"',
            "card": str(si.CARD_WIDTH), "tile": str(si.CARD_TILE)})
        self.assertIn("window.R6Pictures.table(`Map veto vs", script)
        build = (BROWSER / "build.py").read_text(encoding="utf-8")
        self.assertLess(build.index('"pictures.js"'), build.index('"matchday.js"'))  # loaded before the pages use it
        desktop = re.search(r"VETO_PERCENTS = (\(.*?\))", (BROWSER.parent / "scripts" / "matchday.py").read_text(encoding="utf-8")).group(1)
        self.assertIn(json.dumps(list(ast.literal_eval(desktop)), separators=(",", ":")), script)  # its percent columns
        self.assertEqual(self.scout()["vetoFile"], "map_veto_Metro_Tech")

    def test_the_page_offers_it(self):
        script = (BROWSER / "matchday.js").read_text(encoding="utf-8")
        for control in ('ctx.engine("scout"', "Excel workbook (.xlsx)", "Copy for Discord", "scouted?.vetoAdvice"):
            self.assertIn(control, script)
        from scouting import Scout

        tables = json.loads(re.search(r"SCOUT_TABLES=(\[.*?\]\]);", script).group(1))
        row = [{"Map": "Bank"}]
        full = Scout("Them", meetings=row, maps=row, ours=row, theirs=row, veto=row)
        self.assertEqual({name for name, _ in tables} | {"Map veto"}, set(full.sheets()))  # every table is shown


class TestReport(unittest.TestCase):
    def test_matchups(self):
        """The page's matchups are the Windows app's: (killer, victim, kills) for every pair with a kill."""
        from metrics_engine import compute_match_metrics, kills_between
        from sample_data import SAMPLE_MATCH

        matchups = json.loads(json.dumps(bridge.report(SAMPLE_MATCH)["matchups"]))  # as the page gets them
        kills = kills_between(compute_match_metrics(SAMPLE_MATCH))
        self.assertEqual({(killer, victim): n for killer, victim, n in matchups}, dict(kills))

    def test_rounds_missing_from_the_files_read(self):
        """The page says which of the match's rounds aren't in the files picked, as the Windows app does."""
        def raw(*numbers: int, **header) -> str:
            return json.dumps({"rounds": [
                {"roundNumber": n, "matchID": "m", "matchFeedback": [],
                 "teams": [{"name": "A", "score": n + 1, "won": True}, {"name": "B", "score": 0}],
                 "players": [{"username": "a1", "teamIndex": 0}, {"username": "b1", "teamIndex": 1}], **header}
                for n in numbers]})

        files = json.dumps(["Match-2026-10-01_20-00-00-1-R01.rec", "Match-2026-10-01_20-00-00-1-R03.rec"])
        self.assertEqual(json.loads(bridge.analyze(raw(0, 2), "[]", files))["warnings"], [
            "Round 2 of this match isn't in its replay, so the stats leave it out. If you downloaded these replays in "
            "parts (Google Drive splits a big download into several zip files), unzip every part into the same "
            "folder."])
        skipped = json.dumps(["Skipped round 2: corrupt"])  # the WebAssembly parser's words for a file it can't read
        self.assertEqual(json.loads(bridge.analyze(raw(0, 2), skipped, files))["warnings"], [
            "Skipped round 2: corrupt", "Round 2 of this match isn't in its replay, so the stats leave it out."])
        # every round there; and a page that doesn't send the file names, recorded partway through
        self.assertEqual(json.loads(bridge.analyze(raw(0, 1), "[]", files))["warnings"], [])
        self.assertIn("Rounds 1 and 2 of this match", json.loads(bridge.analyze(raw(2, 3)))["warnings"][0])
        # and a replay that ends before the match did (A 2-0 up in a first to 7)
        self.assertEqual(json.loads(bridge.analyze(raw(0, 1, roundsPerMatch=12), "[]", files))["warnings"], [
            "This replay ends after round 2, at 2–0, before either team won the match (first to 7 rounds). If the "
            "match went on, its later rounds aren't in this replay, so the stats leave them out. If you downloaded "
            "these replays in parts (Google Drive splits a big download into several zip files), unzip every part "
            "into the same folder."])


class TestTeamMatchRows(unittest.TestCase):
    """A team's matches as both editions list them (team_tables.match_rows, from StatsDB.team_matches rows)."""

    def row(self, **change):
        return {"played_at": "2026-09-25 22:55:04", "map": "Bank", "team0": "Rivals", "team1": "Night Owls", "team": 1,
                "score0": 4, "score1": 7, "won": 1, "type": "League", "stage": "Week 1", "event": "", "players": "a, b"} | change

    def test_the_score_and_opponent_are_from_the_teams_side(self):
        from stats_db import nice_time
        from team_tables import match_rows

        self.assertEqual(match_rows([self.row()]), [{
            "When": nice_time("2026-09-25 22:55:04"), "Map": "Bank",
            "Against": "Rivals", "Type": "League", "Stage": "Week 1", "League or tournament": "", "Score": "7–4",
            "Result": "Win", "Players": "a, b"}])
        lost, drew = match_rows([self.row(team=0, won=0), self.row(score1=4, won=None, team0="Team A")])
        self.assertEqual((lost["Score"], lost["Result"], lost["Against"]), ("4–7", "Loss", "Night Owls"))
        self.assertEqual((drew["Score"], drew["Result"], drew["Against"]), ("4–4", "Draw", ""))  # "Team A" isn't a name


class TestHistory(unittest.TestCase):
    """Match History's list: newest played first, the result from your side, as the Windows app says them."""

    def test_newest_played_first_and_the_result_from_your_side(self):
        from stats_db import nice_time

        season = list(demo_season.season().items())

        def entry(i, flip=False):
            key, match = season[i]
            match = copy.deepcopy(match)
            if flip:  # your team on the other side of the replay: its score is the second one
                for player in match["players"]:
                    player["team"] = 1 - player["team"]
                match["final_score"].reverse()
                match["team_names"].reverse()
            return {"key": key, "data": match, "players": demo_season.ROSTER[:2], "seasons": []}

        # the Sep 15 match saved before the Aug 24 one, which you won 7–5 from the second side
        state = {"matches": [entry(5), entry(0, flip=True)], "teams": {}}
        history = json.loads(bridge.workspace(json.dumps(state), "overview", "{}"))["history"]
        self.assertEqual(history, [
            {"source": season[5][0], "when": nice_time(season[5][1]["played_at"]), "result": "Won 7–4"},
            {"source": season[0][0], "when": nice_time(season[0][1]["played_at"]), "result": "Won 7–5"}])
        script = (BROWSER / "workspace.js").read_text(encoding="utf-8")
        self.assertIn("for (const line of info.history || [])", script)
        self.assertIn("line ? line.result : m.data.final_score", script)  # a match no player was picked in still shows


class TestBrowserWorkspace(unittest.TestCase):
    def setUp(self):
        key, match = next(iter(demo_season.season().items()))
        self.entry = {"key": key, "data": copy.deepcopy(match),
                      "players": demo_season.ROSTER[:2], "seasons": ["Fall", "Practice"]}
        self.state = {"matches": [self.entry], "teams": {"Test team": demo_season.ROSTER[:2]}}

    def run_engine(self, action="overview", **args):
        return json.loads(bridge.workspace(json.dumps(self.state), action, json.dumps(args)))

    def test_only_confirmed_players_are_imported(self):
        result = self.run_engine()
        self.assertEqual(result["summary"]["matches"], 1)
        self.assertEqual(set(result["players"]), set(self.entry["players"]))
        self.entry["players"] = []
        self.assertEqual(self.run_engine()["summary"]["matches"], 0)

    def test_duplicate_confirmation_does_not_double_count(self):
        original = self.run_engine("operators", player=self.entry["players"][0])
        self.state["matches"].append(copy.deepcopy(self.entry))
        self.assertEqual(self.run_engine("operators", player=self.entry["players"][0]), original)

    def test_operators_list_their_side_as_the_windows_app_does(self):
        rows = self.run_engine("operators", player=self.entry["players"][0])
        self.assertTrue(rows)
        self.assertEqual([list(r)[:2] for r in rows], [["Operator", "Side"]] * len(rows))
        self.assertTrue({r["Side"] for r in rows} <= {"⚔\ufe0e Attack", "♜ Defense", ""})
        self.assertTrue(any(r["Side"] for r in rows))

    def test_match_can_belong_to_independent_seasons(self):
        from ask_engine import situation_table

        fall = self.run_engine("season", season="Fall")
        practice = self.run_engine("season", season="Practice")
        self.assertGreater(fall["rounds_logged"], 0)
        self.assertEqual(fall["situations"]["Test team"], situation_table(fall["summaries"]["Test team"]))
        self.assertEqual([{k: v for k, v in p.items() if k != "season"} for p in fall["players"]],
                         [{k: v for k, v in p.items() if k != "season"} for p in practice["players"]])
        self.assertEqual(self.run_engine("season", season="Other")["rounds_logged"], 0)

    def test_demo_never_logs_to_seasons(self):
        self.state["demo"] = True
        self.assertEqual(self.run_engine("season", season="Fall")["rounds_logged"], 0)

    def test_removing_a_match_removes_its_analytics(self):
        self.state["matches"].clear()
        self.assertEqual(self.run_engine()["summary"]["matches"], 0)
        self.assertEqual(self.run_engine("operators", player=self.entry["players"][0]), [])
        self.assertEqual(self.run_engine("season", season="Fall")["rounds_logged"], 0)

    def test_the_season_and_a_match_download_as_excel(self):
        import base64
        import io
        import zipfile

        def sheets(b64: str) -> str:
            with zipfile.ZipFile(io.BytesIO(base64.b64decode(b64))) as book:
                return book.read("xl/workbook.xml").decode()

        season = sheets(self.run_engine("export")["xlsx"])
        for name in ("Matches", "Player totals", "Player lines", "Maps", "Operators"):
            self.assertIn(f'name="{name}"', season)
        self.assertNotIn("Round by round", season)  # the biggest sheet, only when asked for
        self.assertIn('name="Round by round"', sheets(self.run_engine("export", sheets=["Round by round"])["xlsx"]))
        self.assertIn('name="Matches"', sheets(self.run_engine("export", sheets="Matches")["xlsx"]))  # not a list: the usual
        match = sheets(bridge.match_workbook(json.dumps(self.entry["data"])))
        for name in ("Scoreboard", "Rounds", "Round by round"):
            self.assertIn(f'name="{name}"', match)

    def test_reports_reopen_with_round_deaths(self):
        result = json.loads(bridge.normalized(json.dumps(self.entry["data"])))
        for player in result["player_details"].values():
            self.assertTrue(all("deaths" in r for r in player["rounds"]))

    def test_team_and_ask_use_saved_roster(self):
        from ask_engine import situation_table

        result = self.run_engine("team", team="Test team", minimum=1)
        self.assertEqual(result["team"], "Test team")
        for odd in (None, "3", [], {}, True, float("inf"), 10 ** 40):  # the number field's value, or 3 when it isn't one
            with self.subTest(minimum=odd):
                self.assertEqual(self.run_engine("team", team="Test team", minimum=odd)["team"], "Test team")
        self.assertEqual({p["name"] for p in result["players"]}, set(self.entry["players"]))
        # the team's situations as the Windows app lists them, not the summary's own keys
        self.assertEqual(result["situations"], situation_table(result["summary"]))
        s = result["summary"]
        self.assertEqual(result["situations"][0]["Situation"], "Opening duel: won it")
        duels = s["first_blood"] + s["first_death"]
        self.assertEqual(result["situations"][0]["Rounds"], f"{s['first_blood']} of {duels}")
        # its matches as the Windows app lists them: when, against whom, the score from the team's side
        match = demo_season.season()[self.entry["key"]]
        side = next(p["team"] for p in match["players"] if p["name"] == self.entry["players"][0])
        own, other = match["final_score"][side], match["final_score"][1 - side]
        self.assertEqual(len(result["matches"]), 1)
        row = result["matches"][0]
        self.assertEqual(list(row), ["When", "Map", "Against", "Type", "Stage", "League or tournament", "Score",
                                     "Result", "Players"])
        self.assertEqual(row["Score"], f"{own}–{other}")
        self.assertEqual(row["Result"], "Win" if own > other else "Loss")
        self.assertEqual(row["Against"], match["team_names"][1 - side])
        self.assertTrue(self.run_engine("ask", question="Top 5 players by EPS")["answer"]["ok"])
        retakes = self.run_engine("ask", question="our retake %")  # a team's rounds, as on the desktop
        headline = retakes["answer"]["headline"]
        self.assertTrue(headline.startswith("After the other team planted, "), headline)
        self.assertEqual(retakes["columns"], ["Situation", "%", "Rounds"])

    def test_a_question_is_as_long_as_the_windows_apps_ask_takes(self):
        import ask_engine
        import assistant

        long = "Top 5 players by EPS " + "x" * 2000
        with mock.patch.object(assistant, "answer_anything", wraps=assistant.answer_anything) as asked:
            self.run_engine("ask", question=long)
        self.assertEqual(asked.call_args.args[0], long[:ask_engine.LONGEST_QUESTION])
        self.assertIn(f'id="question" required maxlength="{ask_engine.LONGEST_QUESTION}"',
                      (BROWSER / "workspace.js").read_text(encoding="utf-8"))

    def test_built_and_season_players_have_identical_detailed_columns(self):
        built = self.run_engine("team", team="Test team", minimum=1)["table"]
        season = self.run_engine("season", season="Fall")["tables"]["Test team"]
        required = ["Player", "Matches", "EPS", "All-time EPS", "KD (+/-)", "Entry", "KOST", "KPR",
                    "HS", "SRV", "Clutches", "Multikills", "Objectives", "Dead for trade kill", "Trade kills"]
        self.assertEqual(list(built[0])[:len(required)], required)
        self.assertEqual(list(built[0]), list(season[0]))
        for row in season:
            counterpart = next(r for r in built if r["Player"] == row["Player"])
            self.assertEqual({k: str(v) for k, v in row.items()}, {k: str(v) for k, v in counterpart.items()})

    def test_deleted_season_team_does_not_delete_built_team_or_other_seasons(self):
        self.state["removedSeasonTeams"] = {"Fall": ["Test team"]}
        self.assertEqual(self.run_engine("season", season="Fall")["tables"], {})
        self.assertTrue(self.run_engine("season", season="Practice")["tables"]["Test team"])
        self.assertTrue(self.run_engine("team", team="Test team", minimum=1)["table"])

    def test_the_database_is_made_once_per_workspace(self):
        """Asking, scouting or opening a page again reuses the database; any change to the workspace makes it again,
        and nothing an action does carries over to the next one."""
        import hashlib

        first = self.run_engine()
        path = bridge._BUILT["path"]
        made = hashlib.sha256(path.read_bytes()).hexdigest()
        for action, args in (("operators", {"player": self.entry["players"][0]}), ("team", {"team": "Test team"}),
                             ("ask", {"question": "who has the best kd"}), ("scout", {}), ("export", {}),
                             ("season", {"season": "Fall"}), ("overview", {})):
            self.run_engine(action, **args)
            self.assertIs(bridge._BUILT["path"], path, action)
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), made, f"{action} changed the database")
        self.state["removedSeasonTeams"] = {"Fall": ["Test team"]}  # a season's change stays in that call
        self.assertEqual(self.run_engine("season", season="Fall")["tables"], {})
        self.assertTrue(self.run_engine("season", season="Practice")["tables"]["Test team"])
        self.assertEqual(self.run_engine(), first)
        self.entry["players"] = self.entry["players"][:1]  # a change to the workspace: made again
        self.assertEqual(self.run_engine()["players"], self.entry["players"])
        self.assertIsNot(bridge._BUILT["path"], path)
        self.assertFalse(path.exists())  # the old one is gone

    def test_the_pages_key_says_when_the_database_changed(self):
        """The page sends a hash of its matches and teams: a new player picked or a match-day note saved keeps the
        database, and a key that isn't a hash is ignored (the whole payload is hashed)."""
        import hashlib

        self.state["databaseKey"] = "a" * 64
        self.run_engine()
        path = bridge._BUILT["path"]
        self.state.update(viewer=self.entry["players"][1], matchday={"fixtures": [], "availability": {}, "notes": "x"})
        self.assertEqual(self.run_engine()["me"], self.entry["players"][1])
        self.assertIs(bridge._BUILT["path"], path)
        self.state["databaseKey"] = "b" * 64  # the matches changed
        self.run_engine()
        self.assertIsNot(bridge._BUILT["path"], path)
        for key in ("A" * 64, "a" * 63, 5, None, "../x"):
            self.state["databaseKey"] = key
            self.run_engine()
            self.assertEqual(bridge._BUILT["digest"], hashlib.sha256(json.dumps(self.state).encode()).hexdigest(), key)

    def test_the_page_hashes_only_what_the_database_holds(self):
        page = (BROWSER / "workspace.js").read_text(encoding="utf-8")
        self.assertIn("JSON.stringify([current.matches, current.teams])", page)
        self.assertIn('crypto.subtle.digest("SHA-256"', page)
        self.assertIn('`${payload.slice(0, -1)},"databaseKey":"${key}"}`', page)  # last, so it's the one read

    def test_a_match_that_cant_be_read_leaves_nothing_behind(self):
        self.run_engine()
        self.state["matches"].append({"key": "bad", "data": {"rounds": "not rounds"}, "players": ["Ana"]})
        with self.assertRaises(Exception):
            self.run_engine()
        self.assertEqual(bridge._BUILT, {})
        self.state["matches"].pop()
        self.assertEqual(self.run_engine()["summary"]["matches"], 1)

    def test_deleted_built_team_keeps_independent_season_roster(self):
        self.state["seasonTeams"] = copy.deepcopy(self.state["teams"])
        self.state["teams"].clear()
        self.assertTrue(self.run_engine("season", season="Fall")["tables"]["Test team"])

    def test_restored_season_team_stays_empty_until_matches_are_picked(self):
        self.state["seasonTeamMatches"] = {"Fall": {"Test team": []}}
        season = self.run_engine("season", season="Fall")
        self.assertIn("Test team", season["rosters"])
        self.assertEqual(season["rounds_logged"], 0)
        self.assertGreater(self.run_engine("season", season="Practice")["rounds_logged"], 0)
        self.state["seasonTeamMatches"]["Fall"]["Test team"] = [self.entry["data"]["match_id"]]
        self.assertGreater(self.run_engine("season", season="Fall")["rounds_logged"], 0)

    def test_profile_perspective_is_not_replay_ownership(self):
        original = self.entry["data"].get("recorder")
        self.state["viewer"] = self.entry["players"][1]
        self.assertEqual(self.run_engine()["me"].casefold(), self.entry["players"][1].casefold())
        self.assertEqual(self.entry["data"].get("recorder"), original)
        self.state["demo"] = True
        self.assertNotEqual(self.run_engine()["me"], self.entry["players"][1])


class TestOffline(unittest.TestCase):
    """The page loads nothing from other sites but Python itself: its fonts are inside it, and it opens zips."""

    def test_no_fonts_or_scripts_from_other_sites(self):
        for path in [BROWSER / "index.html", *BROWSER.glob("*.js")]:
            text = path.read_text(encoding="utf-8")
            for site in ("fonts.googleapis.com", "fonts.gstatic.com", "cdnjs.cloudflare.com", "JSZip"):
                self.assertNotIn(site, text, path.name)

    def test_the_fonts_are_inside_the_page(self):
        import build
        from presentation import FONT_CSS
        fonts = build.fonts()
        self.assertEqual(fonts.count("@font-face"), FONT_CSS.count("@font-face"))
        self.assertEqual(fonts.count("url('data:font/woff2;base64,"), fonts.count("@font-face"))
        self.assertNotIn("app/static", fonts)
        source = (BROWSER / "build.py").read_text(encoding="utf-8")
        self.assertIn('"/*@@THEME@@*/", fonts() +', source)
        self.assertLess(source.index('"unzip.js"'), source.index('"replays.js"'))
        self.assertIn("R6Unzip.entries", (BROWSER / "index.html").read_text(encoding="utf-8"))

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_zips(self):
        """browser/test_unzip.cjs reads a zip of stored and deflated files, and refuses broken ones."""
        files = {"Match-1/R01.rec": "round one " * 500, "Match-1/": "", "Match-1/R02.rec": "round two",
                 "notes é.txt": "stored"}
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            good = io.BytesIO()
            with zipfile.ZipFile(good, "w") as z:
                for name, text in files.items():
                    method = zipfile.ZIP_STORED if name.endswith((".txt", "/")) else zipfile.ZIP_DEFLATED
                    z.writestr(zipfile.ZipInfo(name), text, compress_type=method)
            data = good.getvalue()
            (out / "good.zip").write_bytes(data)
            (out / "expected.json").write_text(json.dumps(
                [{"name": n, "dir": n.endswith("/"), "size": len(t.encode()), "text": t} for n, t in files.items()]), encoding="utf-8")
            central = data.index(b"PK\x01\x02")

            def patched(at: int, value: int, size: int = 4) -> bytes:
                return data[:at] + value.to_bytes(size, "little") + data[at + size:]
            broken = {
                "cut.zip": data[: len(data) // 2],
                "text.zip": b"not a zip at all",
                "bigger.zip": patched(central + 24, 10),  # unpacks to more than it says
                "smaller.zip": patched(central + 24, 10 ** 6),  # unpacks to less than it says
                "past-the-end.zip": patched(central + 42, len(data) + 100),  # a file past the end of the zip
                "locked.zip": patched(central + 8, 1, 2),  # password-protected
                "squeezed.zip": patched(central + 10, 12, 2),  # bzip2
            }
            for name, content in broken.items():
                (out / name).write_bytes(content)
            done = subprocess.run([shutil.which("node"), str(BROWSER / "test_unzip.cjs"), folder],
                                  capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr or done.stdout)
