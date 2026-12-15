"""Every tab, in every situation the app can be in, with every control tried.

The tabs come from app.py's navigation, so a new tab is tested here without anyone adding it. Each
situation is a way the app really runs: a fresh install of the Windows app, the public website, the
demo season, a season with replays and teams (a one-player team, a team without matches, names with
quotes and emoji), the match-day panel hidden, saved planning data that's unreadable. In each, every
tab must open without an exception or an error message; then each choice in every picker, every
checkbox and toggle, and every button is tried in turn, and none may raise.

Run from the repo root:  python -m unittest discover -s scripts"""

from __future__ import annotations

import copy
import os
import re
import shutil
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

from streamlit.testing.v1 import AppTest
from streamlit.proto.Block_pb2 import Block as BlockProto

import app_info
import parser as replay_parser
import season_stats
from tab import PAGES
from ui import md

SCRIPTS = Path(__file__).parent
APP = str(SCRIPTS / "app.py")
# every page in the menu (menu.py builds it from tab.PAGES); the docked view is its own app (?view=dock), below
TABS = [p for p in PAGES.values() if p != "dock.py"]
# the players and teams of the "season with replays": the awkward names a real season has
ODD_NAMES = ["O'Brien", 'Quote"d', "Ünïcødé", "🔥Blaze", "x" * 40, "Robert'); DROP TABLE players;--"]
CHOICES_PER_WIDGET = 4  # options tried per picker: the first, the last and two between


def _spread(options: list) -> list:
    """Up to CHOICES_PER_WIDGET options, the first and the last among them."""
    if len(options) <= CHOICES_PER_WIDGET:
        return list(options)
    step = (len(options) - 1) / (CHOICES_PER_WIDGET - 1)
    return [options[round(i * step)] for i in range(CHOICES_PER_WIDGET)]


def _season_with_replays(state: dict, folder: Path) -> None:
    """Three matches added to the stats database, the replay folder the Dashboard opened holding
    them (already read), and a season tracker with a full team, a team of one, a team without
    matches and awkward names."""
    from sample_data import SAMPLE_MATCH
    from stats_db import StatsDB

    parsed = {}
    for i in range(3):
        match = copy.deepcopy(SAMPLE_MATCH)
        match.update(match_id=f"page-{i}", played_at=f"2026-09-2{i} 20:00:00", recording_player="Fabian")
        parsed[f"Match-2026-09-2{i}_20-00-00-1"] = (match, {}, [])
    replays = folder / "MatchReplay"
    for name in parsed:
        (replays / name).mkdir(parents=True)
    work = folder / "work"
    work.mkdir()
    state["replay_folder"] = str(replays)
    state["source"] = {"sig": ("path", str(replays), replay_parser.replay_source_version(replays)),
                       "workdir": str(work), "parsed": parsed,
                       "groups": {n: [str(replays / n / f"{n}-R01.rec")] for n in parsed}, "skipped": None}
    players = [p["name"] for p in SAMPLE_MATCH["players"]]
    with StatsDB() as db:
        for name, (match, _raw, _warnings) in parsed.items():
            db.import_match(name, match, files=1)
        db.save_roster("Full Five", players[:5])
        db.save_roster("Odd Names", ODD_NAMES)
    with season_stats.StatsManager(season="current") as tracker:
        tracker.add_players(players[:5], team="Full Five")
        tracker.add_players(players[:1], team="Team of One")
        tracker.add_players(ODD_NAMES, team="Odd 'Names' 🔥")
        for name, (match, _raw, _warnings) in parsed.items():
            tracker.log_match(match, match_id=match["match_id"])


class Situation:
    """A way the app runs: its environment, the visitor, and what's in the session and database."""

    def __init__(self, name: str, env: dict[str, str] | None = None, local: bool = True,
                 demo: bool = False, prepare=None, query: dict[str, str] | None = None, controls_on=None):
        self.name, self.env, self.local, self.demo = name, env or {}, local, demo
        self.prepare, self.query = prepare, query or {}
        # the tabs whose every control is tried (every tab opens either way): all of them, unless the
        # situation only changes some, when the others' controls would repeat another situation's
        self.controls_on = controls_on or TABS

    def start(self, test: unittest.TestCase) -> AppTest:
        """A fresh app in this situation, with a database of its own, ready on the first tab."""
        folder = Path(tempfile.mkdtemp())
        test.addCleanup(shutil.rmtree, folder, True)
        env = {"LOCALAPPDATA": str(folder), **self.env}
        for patch in (mock.patch.object(season_stats, "DEFAULT_DB_PATH", folder / "stats.db"),
                      mock.patch("branding.DEFAULT_DB_PATH", folder / "stats.db"),
                      mock.patch.object(replay_parser, "find_replay_folders", return_value=[]),
                      mock.patch("rosters.update_on_launch"),
                      mock.patch("app_info.latest_releases", return_value={"stable": None, "beta": None}),  # never online in a test
                      mock.patch.object(app_info, "is_loopback", return_value=self.local),
                      mock.patch("branding.is_loopback", return_value=self.local),
                      mock.patch("app_info.send_window_command"),  # no window to dock
                      mock.patch.dict(os.environ, env)):
            patch.start()
            test.addCleanup(patch.stop)
        at = AppTest.from_file(APP, default_timeout=60)
        if self.demo:
            at.query_params["demo"] = "1"
        for key, value in self.query.items():
            at.query_params[key] = value
        if self.prepare:
            self.prepare(at.session_state, folder)
        return at.run()


def _unreadable_planning(state, folder: Path) -> None:
    (folder / "R6MatchStats").mkdir(exist_ok=True)
    (folder / "R6MatchStats" / "matchday.json").write_text('{"fixtures": "not a list"', encoding="utf-8")


SITUATIONS = [
    Situation("a fresh install of the Windows app", env={"R6_DESKTOP": "1"}),
    Situation("the public website", env={"R6_HOSTED": "1"}, local=False),
    Situation("the demo season", demo=True),
    Situation("a season with replays and teams", env={"R6_DESKTOP": "1"},
              prepare=_season_with_replays),
    Situation("the match-day panel hidden", prepare=lambda state, folder: state.__setitem__("show_matchday", False),
              controls_on=["matchday.py"]),
    Situation("unreadable saved planning data", env={"R6_DESKTOP": "1"}, prepare=_unreadable_planning,
              controls_on=["matchday.py"]),
]


def problems(at: AppTest) -> list[str]:
    return [str(e.value)[:500] for e in at.exception]


def _slug(text: str) -> str:
    return re.sub(r"\W+", "_", text).strip("_")


class EveryTab(unittest.TestCase):
    """Each tab, in each situation: it opens without an exception or an error message, and then every
    choice in every picker, every checkbox and toggle, and every button is tried; none may raise. A
    control that leads to another tab is followed back. (A test class per situation, below, so
    run_tests.py runs the situations side by side.)"""

    def exercise(self, at: AppTest, page: str, situation: str, controls: bool = True) -> None:
        def back() -> AppTest:
            return at.switch_page(page).run()

        def check(what: str) -> None:
            self.assertFalse(problems(at), f"{situation} · {page} · {what}")

        back()
        check("opening it")
        self.assertFalse([e.value for e in at.error], f"{situation} · {page}: an error message on a fresh visit")
        if not controls:
            return
        for kind in ("selectbox", "radio", "segmented_control", "select_slider"):
            for i in range(len(getattr(at, kind))):
                widgets = getattr(at, kind)
                if i >= len(widgets) or widgets[i].disabled:
                    continue
                key, options = widgets[i].key, list(widgets[i].options)
                for option in _spread(options):
                    widget = next((w for w in getattr(at, kind) if w.key == key), None) if key else getattr(at, kind)[i]
                    if widget is None or option not in widget.options:
                        break  # the choice before redrew the tab without it
                    widget.set_value(option).run()
                    check(f"{kind} {widget.label!r} = {option!r}")
                back()
        for kind in ("checkbox", "toggle"):
            for i in range(len(getattr(at, kind))):
                widgets = getattr(at, kind)
                if i >= len(widgets) or widgets[i].disabled:
                    continue
                label = widgets[i].label
                widgets[i].set_value(not widgets[i].value).run()
                check(f"{kind} {label!r}")
                back()
        for key, label in [(b.key, b.label) for b in at.button if not b.disabled]:
            button = next((b for b in at.button if (b.key, b.label) == (key, label)), None)
            if button is None or button.disabled:
                continue
            button.click().run()
            check(f"button {label!r}")
            back()

    def every_tab(self, situation: Situation) -> None:
        at = situation.start(self)
        self.assertFalse(problems(at), situation.name)
        for page in TABS:
            with self.subTest(page=page):
                self.exercise(at, page, situation.name, controls=page in situation.controls_on)
        # and the docked view of the Windows app (?view=dock), a page of its own
        docked = Situation(situation.name, situation.env, situation.local, situation.demo,
                           situation.prepare, {"view": "dock"}).start(self)
        self.assertFalse(problems(docked), f"{situation.name} · docked view")


for _situation in SITUATIONS:
    _name = "TestEveryTab_" + _slug(_situation.name)
    globals()[_name] = type(_name, (EveryTab,), {
        "__doc__": f"Every tab and control in {_situation.name}.",
        "test_every_tab_and_control": lambda self, s=_situation: self.every_tab(s)})


class TestMatchdayTab(unittest.TestCase):
    """Match day: fixtures and planning notes kept per session (and on this PC in the Windows app),
    the demo's apart from yours, and a backup that only restores what's valid."""

    def open(self, situation: Situation) -> AppTest:
        at = situation.start(self)
        return at.switch_page("matchday.py").run()

    def add_fixture(self, at: AppTest, opponent: str) -> AppTest:
        at.text_input(key=next(t.key for t in at.text_input if t.label == "Opponent")).set_value(opponent)
        return next(b for b in at.button if b.label == "Save fixture").click().run()

    def test_a_fixture_needs_an_opponent(self):
        at = self.add_fixture(self.open(SITUATIONS[0]), "   ")
        self.assertFalse(problems(at))
        self.assertTrue(any("Enter an opponent" in e.value for e in at.error))

    def test_fixtures_are_saved_on_this_pc_in_the_windows_app(self):
        at = self.add_fixture(self.open(SITUATIONS[0]), "Metro Tech")
        self.assertFalse(problems(at))
        self.assertTrue(any("Fixture saved" in s.value for s in at.success))
        saved = Path(os.environ["LOCALAPPDATA"]) / "R6MatchStats" / "matchday.json"
        self.assertIn("Metro Tech", saved.read_text(encoding="utf-8"))
        at = next(b for b in at.button if b.label == "Remove fixture").click().run()
        self.assertNotIn("Metro Tech", saved.read_text(encoding="utf-8"))
        self.assertFalse(any(s.label == "Saved fixture" for s in at.selectbox))

    def test_the_website_keeps_them_in_the_session_only(self):
        at = self.add_fixture(self.open(SITUATIONS[1]), "Metro Tech")
        self.assertFalse(problems(at))
        self.assertFalse((Path(os.environ["LOCALAPPDATA"]) / "R6MatchStats" / "matchday.json").exists())
        self.assertIn("Metro Tech", str(at.session_state["matchday_real"]))

    def test_the_demo_has_its_own_fixtures(self):
        at = self.open(SITUATIONS[2])
        self.assertTrue(any("Demo workspace" in i.value for i in at.info))
        fixtures = next(s for s in at.selectbox if s.label == "Saved fixture")
        self.assertEqual(len(fixtures.options), 3)
        self.assertNotIn("matchday_real", at.session_state)

    def test_saved_fixtures_are_listed_soonest_first(self):
        at = self.add_fixture(self.open(SITUATIONS[2]), "Zebra Esports")  # today's, before the demo's three
        options = next(s for s in at.selectbox if s.label == "Saved fixture").options
        self.assertEqual(len(options), 4)
        self.assertTrue(options[0].endswith("· Zebra Esports"), options)

    def test_unreadable_planning_data_is_kept_and_reported(self):
        at = self.open(SITUATIONS[5])
        self.assertFalse(problems(at))
        self.assertTrue(at.warning)
        kept = Path(os.environ["LOCALAPPDATA"]) / "R6MatchStats" / "matchday.json"
        self.assertEqual(kept.read_text(encoding="utf-8"), '{"fixtures": "not a list"')  # never overwritten

    def test_availability_and_notes_are_saved(self):
        at = self.open(SITUATIONS[3])
        roster = [s for s in at.selectbox if str(s.key).startswith("availability:")]
        self.assertTrue(roster)
        roster[0].set_value("Confirmed")
        at.text_area[0].set_value("Retakes on B.")
        at = next(b for b in at.button if b.label == "Save availability and notes").click().run()
        self.assertFalse(problems(at))
        workspace = at.session_state["matchday_real"]
        self.assertEqual(workspace["notes"], "Retakes on B.")
        self.assertIn("Confirmed", workspace["availability"].values())


class TestMatchHistoryActions(unittest.TestCase):
    """What Match History does with the match picked in its table: open it on the Dashboard, or
    remove it from your stats."""

    def pick_first(self) -> AppTest:
        from match_types import rows_key
        from stats_db import StatsDB

        at = SITUATIONS[3].start(self)  # a season with replays and teams
        at.switch_page("history.py").run()
        self.newest = at.dataframe[0].value.iloc[0]
        with StatsDB() as db:
            key = rows_key("history", [r["match_id"] for r in db.match_list()])
        at.session_state[key] = {"selection": {"rows": [0], "columns": [], "cells": []}}
        return at.run()

    def test_open_it_on_the_dashboard(self):
        at = next(b for b in self.pick_first().button if b.label == "Open on Dashboard").click().run()
        self.assertFalse(problems(at))
        picker = next(s for s in at.selectbox if s.label.endswith("matches"))
        self.assertEqual(picker.value, "Match-2026-09-22_20-00-00-1")  # the newest, first in the table

    def test_remove_it_from_your_stats(self):
        from stats_db import StatsDB

        at = next(b for b in self.pick_first().button if b.label == "Yes, remove it").click().run()
        self.assertFalse(problems(at))
        self.assertTrue(any(s.value.startswith("Removed") for s in at.success))
        with StatsDB() as db:
            self.assertEqual(db.summary()["matches"], 2)
        self.assertEqual(len(at.dataframe[0].value), 2)


class TestTheViewersDay(unittest.TestCase):
    """The app goes by the viewer's clock (Session.now), not the server's: on the website it's UTC."""

    def start(self, now=datetime(2020, 1, 1, 19, 30)):  # before the server's day
        from session import Session

        viewer = mock.patch.object(Session, "now", new_callable=mock.PropertyMock, return_value=now)
        viewer.start()
        self.addCleanup(viewer.stop)
        return SITUATIONS[2].start(self)  # the demo season, whose fixtures are two, four and seven days on

    def test_the_schedule_and_the_date_picker(self):
        at = self.start()
        at.switch_page("matchday.py").run()
        self.assertFalse(problems(at))
        self.assertEqual(at.date_input[0].value, date(2020, 1, 1))
        panel = "".join(m.value for m in at.markdown if "matchday-panel" in m.value)
        self.assertIn("Fri, Jan 03", panel)
        self.assertIn("vs Metro Tech", panel)

    def test_asking_for_the_next_match(self):
        at = self.start()
        at.switch_page("ask.py").run()
        at.text_input(key="ask_question").set_value("when's our next match?")
        next(b for b in at.button if b.label == "Ask").click().run()
        self.assertFalse(problems(at))
        self.assertTrue(any(m.value.startswith("Your next match: **Metro Tech**, Fri, Jan 03") for m in at.markdown),
                        [m.value for m in at.markdown][:8])

    def test_a_chart_of_the_last_days(self):
        """The demo season ends on Oct 9, 2026: the week before the 10th has matches in it, the server's hasn't."""
        at = self.start(datetime(2026, 10, 10, 12))
        at.switch_page("charts.py").run()
        at.text_input(key="chart_prompt").set_value("my K/D by day over the last 7 days")
        at.button(key="FormSubmitter:chart_form-Draw").click().run()
        self.assertFalse(problems(at))
        self.assertTrue(at.get("vega_lite_chart"))


class TestCoachTab(unittest.TestCase):
    """Coach: findings with how sure each is, the matches behind them, and their rounds opened in Round replay."""

    def test_the_demo_seasons_findings(self):
        at = SITUATIONS[2].start(self)  # the demo season
        at.switch_page("coach.py").run()
        self.assertFalse(problems(at))
        self.assertEqual([s.value for s in at.subheader], ["What to work on"])
        texts = [m.value for m in at.markdown]
        self.assertTrue(any(t.startswith("**Try this:**") for t in texts))
        self.assertTrue(any(t in (":green-badge[Clear]", ":orange-badge[Likely]") for t in texts))
        # its matches are made up: nothing to play back, so no rounds are offered, but the match opens
        self.assertFalse([p.key for p in at.pills if p.key.startswith("coach_focus")])
        next(b for b in at.button if str(b.key).startswith("coach_open_")).click().run()
        self.assertFalse(problems(at))
        self.assertEqual(at.title[0].value, "Dashboard")

    def test_opens_on_a_tab_with_findings(self):
        """Not on an empty "Slipping (0)" when Weaknesses or Strengths have something."""
        at = SITUATIONS[2].start(self)
        at.switch_page("coach.py").run()
        def blocks(node):
            yield node
            for child in getattr(node, "children", {}).values():
                yield from blocks(child)
        # the tabs' own block holds which one opens
        container = next(b for b in blocks(at.main)
                         if isinstance(b.proto, BlockProto) and b.proto.HasField("tab_container"))
        labels = [t.label for t in container.children.values()]
        self.assertNotRegex(labels[container.proto.tab_container.default_tab_index], r"\(0\)$")
        self.assertIn("(0)", " ".join(labels))  # the demo season has an empty tab to skip

    def test_opened_for_a_player(self):
        """?player=... (an answer's or a profile's link) opens that player, then leaves the address."""
        at = SITUATIONS[3].start(self)  # a season with replays and teams
        at.query_params["player"] = "KANTO"  # any spelling
        at.switch_page("coach.py").run()
        self.assertFalse(problems(at))
        self.assertEqual(at.selectbox(key="coach_player").value, "kanto")
        self.assertNotIn("player", at.query_params)

    def test_a_round_opens_in_round_replay(self):
        at = SITUATIONS[3].start(self)
        at.switch_page("coach.py").run()
        pills = next(p for p in at.pills if p.key.startswith("coach_") and p.options[0].startswith("Round "))
        number = int(pills.options[-1].removeprefix("Round "))
        pills.set_value(number).run()
        self.assertFalse(problems(at))
        self.assertEqual(at.title[0].value, "Round replay")
        name, asked = at.selectbox(key="replay_match").value, at.session_state["replay_round"]
        self.assertEqual(asked, (name, number))
        at.switch_page("coach.py").run()  # and back: nothing left picked
        self.assertIsNone(at.pills(key=pills.key).value)
        self.assertEqual(at.title[0].value, "Coach")


class TestTeamChemistry(unittest.TestCase):
    """Team Analytics: a built team's duos and trios, and what it says when its lineup never changes."""

    def show(self) -> AppTest:
        at = SITUATIONS[2].start(self)  # the demo season, its team saved
        at.switch_page("teams.py").run()
        next(b for b in at.button if b.label == "Show team stats").click().run()
        self.assertFalse(problems(at))
        self.assertIn("Chemistry", [s.value for s in at.subheader])
        return at

    def test_the_same_five_every_round(self):
        at = self.show()
        self.assertTrue(any("had the same players in" in c.value for c in at.caption))

    def test_lineups_that_change(self):
        from test_chemistry import season

        team = season(10, [("abc", 10, 8), ("acd", 5, 2), ("bcd", 5, 1)])
        with mock.patch("chemistry.chemistry", return_value={2: team.groups(2), 3: team.groups(3)}):
            at = self.show()
        duos = next(d.value for d in at.dataframe if d.value.columns[0] == "Players")  # the first tab's
        self.assertEqual(list(duos.columns), ["Players", "Rounds together", "Matches", "Round win % together",
                                              "Without them together", "Difference"])
        self.assertEqual(duos.iloc[0].tolist(), ["A + B", 100, 10, 80, 30, "Clear: better together"])
        self.assertIn("Clear: worse together", duos["Difference"].tolist())


class TestPlayersTab(unittest.TestCase):
    """Players: one player's profile, then a second player under Compare with."""

    def test_profile_then_compare(self):
        at = SITUATIONS[3].start(self)  # a season with replays and teams
        at.switch_page("players.py").run()
        self.assertFalse(problems(at))
        self.assertEqual([m.label for m in at.metric][:2], ["EPS", "K/D"])
        numbers = next(c.value for c in at.code if c.value.startswith("Stat\tValue\n")).split("\n")[1:]
        self.assertEqual([n.split("\t")[0] for n in numbers][:2], ["EPS", "K/D"])  # the profile, to export
        self.assertEqual(numbers[0].split("\t")[1], at.metric[0].value)
        self.assertIn("**Next milestones**", [m.value for m in at.markdown])
        self.assertEqual(at.get("progress")[0].proto.text, "10 headshot kills: 9, 1 to go (about 1 match at this pace)")
        at.selectbox(key="players_second").select_index(1).run()
        self.assertFalse(problems(at))
        table = at.dataframe[0].value
        self.assertEqual(table.columns[0], "Stat")
        self.assertTrue(table.iloc[:, 1:].apply(lambda col: col.str.startswith("✅")).any().any())
        self.assertTrue(any(m.label == "Matches as teammates" for m in at.metric))

    def test_you_then_your_teammates_then_opponents(self):
        """The picker lists you, the teammates you play with most, then the other teams' players, marked."""
        from sample_data import TEAM0, TEAM1

        at = SITUATIONS[3].start(self)
        at.switch_page("players.py").run()
        options = at.selectbox(key="players_first").options
        self.assertTrue(options[0].endswith(" (you)"))
        marked = [o.endswith(" (opponent)") for o in options[1:]]
        self.assertEqual(marked, sorted(marked))  # every teammate before any opponent
        self.assertEqual({o.removesuffix(" (opponent)") for o in options if o.endswith(" (opponent)")} & set(TEAM0),
                         set())
        self.assertTrue(set(TEAM1) <= {o.removesuffix(" (opponent)") for o in options})

    def test_opened_with_two_players(self):
        """?player=...&vs=... (an answer's link) opens those two side by side, then leaves the address."""
        from sample_data import SAMPLE_MATCH

        a, b = (p["name"] for p in SAMPLE_MATCH["players"][1:3])
        at = SITUATIONS[3].start(self)
        at.query_params["player"], at.query_params["vs"] = a.upper(), b  # any spelling
        at.switch_page("players.py").run()
        self.assertFalse(problems(at))
        self.assertEqual((at.selectbox(key="players_first").value, at.selectbox(key="players_second").value),
                         (a.casefold(), b.casefold()))
        self.assertNotIn("player", at.query_params)
        at.query_params["player"] = "nobody we know"
        at.run()
        self.assertEqual(at.selectbox(key="players_first").value, a.casefold())  # left as it was

    def test_only_the_matches_picked(self):
        """The match type and map buttons keep the profile and the comparison to those matches, and say so."""
        from stats_db import StatsDB

        at = SITUATIONS[3].start(self)
        with StatsDB() as db, db._conn:
            db.set_type(["page-0"], "Scrim", "Playoffs: Finals")
            db._conn.execute("UPDATE matches SET map = 'Villa' WHERE match_id = 'page-1'")
        at.switch_page("players.py").run()
        at = at.pills(key="players_types").set_value("Scrim").run()
        self.assertFalse(problems(at))
        line = next(c.value for c in at.caption if " over " in c.value)
        self.assertIn(" over 1 match and ", line)
        self.assertTrue(line.endswith(" · Scrim."), line)
        at.selectbox(key="players_second").select_index(1).run()
        self.assertFalse(problems(at))
        self.assertIn("Both over their matches picked above: Scrim.", [c.value for c in at.caption])
        self.assertEqual(next(m.value for m in at.metric if m.label == "Matches as teammates"), "1")
        at = at.pills(key="players_types").set_value(None).run()  # every match again
        self.assertEqual(next(m.value for m in at.metric if m.label == "Matches as teammates"), "3")
        at = at.pills(key="players_maps").set_value("Villa").run()
        self.assertFalse(problems(at))
        self.assertIn("Both over their matches picked above: Villa.", [c.value for c in at.caption])
        self.assertEqual(next(m.value for m in at.metric if m.label == "Matches as teammates"), "1")

    def test_a_second_name_linked_by_hand_then_unlinked(self):
        """Other names: a name the replays can't tell is theirs is linked to a player and counted as theirs, until
        it's unlinked; two who played in the same match can't be one player."""
        from sample_data import SAMPLE_MATCH
        from stats_db import StatsDB
        from test_stats_db import renamed

        at = SITUATIONS[3].start(self)
        match = dict(renamed(SAMPLE_MATCH, Kanto="Kanto.Alt"), match_id="page-3", played_at="2026-09-23 20:00:00")
        with StatsDB() as db:
            db.import_match("Match-2026-09-23_20-00-00-1", match, files=1)
        at.query_params["player"] = "Kanto"
        at.switch_page("players.py").run()
        self.assertIn("The only name they've played under in your stats.", [c.value for c in at.caption])
        at.selectbox(key="players_same_as").select("kanto.alt").run()
        at.button(key="players_link").click().run()
        self.assertFalse(problems(at))
        self.assertEqual([s.value for s in at.success], ["Kanto.Alt and Kanto are one player now, shown as "
                                                         "Kanto.Alt: every match under each name counts for them."])
        self.assertEqual(at.selectbox(key="players_first").value, "kanto.alt")  # them, by their newest name
        line = next(c.value for c in at.caption if " over " in c.value)
        self.assertTrue(line.startswith("Kanto.Alt over 4 matches and ") and line.endswith(" Also played as Kanto."),
                        line)
        self.assertIn("**Kanto** = **Kanto.Alt**, linked by you", [m.value for m in at.markdown])
        at.button(key="players_unlink_kanto\nkanto.alt").click().run()
        self.assertFalse(problems(at))
        self.assertEqual([s.value for s in at.success], ["Kanto and Kanto.Alt count as two players again."])
        self.assertTrue(next(c.value for c in at.caption if " over " in c.value).startswith("Kanto.Alt over 1 match "))
        at.selectbox(key="players_same_as").select("sens").run()
        at.button(key="players_link").click().run()
        self.assertEqual([w.value for w in at.warning], ["Kanto.Alt and Sens played in the same match, so they're "
                                                         "two players."])

    def test_picking_the_compared_player_first_compares_with_nobody(self):
        at = SITUATIONS[3].start(self)
        at.switch_page("players.py").run()
        other = at.selectbox(key="players_second").options[1]
        at.selectbox(key="players_second").select(other).run()
        self.assertTrue(any(m.label == "Matches as teammates" for m in at.metric))  # compared
        at.selectbox(key="players_first").select(other).run()
        self.assertFalse(problems(at))
        self.assertEqual(at.selectbox(key="players_second").index, 0)  # Nobody
        self.assertFalse(any(m.label == "Matches as teammates" for m in at.metric))


def _markdown_names(state, folder: Path) -> None:
    """Three matches where a teammate's gamertag has Markdown's characters in it, and a team of them."""
    import json

    from sample_data import SAMPLE_MATCH, TEAM0
    from stats_db import StatsDB

    with StatsDB() as db:
        for i in range(3):
            match = json.loads(json.dumps(SAMPLE_MATCH).replace('"Kanto"', json.dumps(TestNamesShowAsWritten.NAME)))
            match.update(match_id=f"names-{i}", played_at=f"2026-09-2{i} 20:00:00", recording_player="Fabian")
            db.import_match(f"Match-2026-09-2{i}_20-00-00-1", match, files=1)
        db.save_roster("Squad", [TestNamesShowAsWritten.NAME if n == "Kanto" else n for n in TEAM0])


class TestNamesShowAsWritten(unittest.TestCase):
    """A gamertag shows as written wherever it's a button, link, picker or section label, which Streamlit
    reads as Markdown: "_Kan_to_" mustn't come out as an italic "Kan" and "to"."""

    NAME = "_Kan_to_"

    def labels(self, at: AppTest) -> list[str]:
        return [w.label for kind in ("button", "selectbox", "expander", "toggle", "checkbox") for w in getattr(at, kind)] \
            + [link.proto.label for link in at.get("page_link")]

    def test_labels_escape_the_name(self):
        at = Situation("names with Markdown in them", env={"R6_DESKTOP": "1"}, prepare=_markdown_names).start(self)
        escaped = md(self.NAME)
        for page, picker in (("players.py", "players_first"), ("matchday.py", None), ("ask.py", None)):
            at.switch_page(page).run()
            if picker:
                at.selectbox(key=picker).select(self.NAME.casefold()).run()
            self.assertFalse(problems(at), page)
            labels = self.labels(at)
            self.assertFalse([label for label in labels if self.NAME in label], page)
            if page != "ask.py":  # Ask's suggestions name whichever teammate you play with most
                self.assertTrue(any(escaped in label for label in labels), page)


if __name__ == "__main__":
    unittest.main()
