"""Tests for charts: chart_engine.py (requests read into charts, and their numbers), chart_view.py (every kind
draws), the Charts tab, and charts from the assistant and Ask. Run from the repo root:
python -m unittest discover -s scripts"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from collections import defaultdict
from dataclasses import asdict, replace
from pathlib import Path
from unittest import mock

from streamlit.testing.v1 import AppTest

import demo_season
import parser as replay_parser
import season_stats
from datetime import datetime

from ask_engine import Query, Vocab, _aggregate, ask, team_summary
from assistant import answer_anything
from boards import clean_spec
from chart_engine import (AXES, BASIC_AXES, BASIC_METRICS, KINDS, METRICS, SPLITS, ChartSpec, build, describe, parse,
                          valid)
from chart_view import altair_chart
from stats_db import StatsDB

APP = str(Path(__file__).with_name("app.py"))


class TestParse(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)
        cls.vocab = Vocab.from_db(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def parse(self, text: str) -> ChartSpec:
        return parse(text, self.vocab)

    def test_what_each_request_draws(self):
        cases = {  # request: (kind, metric, x, split, who)
            "my K/D over time vs Sacri": ("line", "kd", "match", "who", "players"),
            "pie chart of the operators I play": ("pie", "rounds", "operator", "none", "me"),
            "heatmap of win rate by map and side": ("heatmap", "win_rate", "map", "side", "me"),
            "scatter K/D vs KOST for every player": ("scatter", "kd", "player", "none", "everyone"),
            "bar chart of win rate by map": ("bar", "win_rate", "map", "none", "me"),
            "headshot rate per week": ("line", "hs", "week", "none", "me"),
            "horizontal bar of top 5 players by EPS": ("hbar", "eps", "player", "none", "everyone"),
            "stacked bar of rounds won by map and side": ("stacked", "wins", "map", "side", "me"),
            "box plot of kills by side": ("box", "kills", "match", "side", "me"),
            "kills histogram": ("histogram", "kills", "match", "none", "me"),
            "Lakeside Varsity win rate by month": ("line", "win_rate", "month", "none", "team"),
            "graph": ("line", "kd", "match", "none", "me"),
        }
        for text, expected in cases.items():
            with self.subTest(text):
                s = self.parse(text)
                self.assertEqual((s.kind, s.metric, s.x, s.split, s.who), expected)

    def test_smoothing_running_totals_and_limits(self):
        self.assertEqual(self.parse("rolling average of my EPS").rolling, 5)
        self.assertEqual(self.parse("moving average over 3 of my kills").rolling, 3)
        running = self.parse("running total of my kills")
        self.assertTrue(running.cumulative)
        self.assertEqual(running.rolling, 0)  # "running total" isn't a running average
        self.assertEqual(self.parse("top 3 operators by K/D").limit, 3)

    def test_filters_come_from_the_ask_engine(self):
        s = self.parse("my kills per match on attack on Bank in my last 6 matches")
        self.assertEqual((s.side, s.maps, s.last_matches), ("attack", ["Bank"], 6))
        self.assertIn("on Bank", s.title(self.vocab))
        self.assertIn("on attack", s.title(self.vocab))

    def test_a_pie_of_a_rate_becomes_a_share_of_rounds(self):
        s = self.parse("pie of my K/D by map")
        self.assertEqual(s.metric, "rounds")
        self.assertTrue(s.notes)


class TestBuild(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)
        cls.vocab = Vocab.from_db(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def setUp(self):
        # a chart draws in the appearance saved beside the stats database: throwaway ones, never this PC's real ones
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        for patch in (mock.patch.object(season_stats, "DEFAULT_DB_PATH", folder / "stats.db"),
                      mock.patch("branding.DEFAULT_DB_PATH", folder / "stats.db"),
                      mock.patch.dict(os.environ, {"LOCALAPPDATA": str(folder)})):
            patch.start()
            self.addCleanup(patch.stop)

    def chart(self, text: str):
        return build(parse(text, self.vocab), self.db, self.vocab)

    def test_requests_that_read_wrong_on_real_replays(self):
        """Each was charted wrong on a team's real replays."""
        for request, kind, metric, x, who in (
                ("team kd over time", "line", "kd", "match", "my_team"),         # was: just you
                ("kost vs kd scatter for my team", "scatter", "kost", "player", "my_team"),  # was: everyone
                ("my kd each night", "line", "kd", "day", "me"),                 # was: match by match
                ("operators I play on attack", "bar", "rounds", "operator", "me"),  # was: win rate
                ("maps we play", "bar", "matches", "map", "my_team")):
            spec = parse(request, self.vocab)
            self.assertEqual((spec.kind, spec.metric, spec.x, spec.who), (kind, metric, x, who), request)
        scatter = self.chart("kost vs kd scatter for my team")
        self.assertIn(self.vocab.players[self.vocab.me], {r["series"] for r in scatter.rows})  # you're on your team

    def test_a_rate_chart_keeps_the_most_played(self):
        """Fifteen bars of a rate are the fifteen most played, best first: not operators played once at 100%."""
        spec = parse("win rate by operator for everyone", self.vocab)
        chart = build(spec, self.db, self.vocab)
        counts = self.db.query("SELECT operator, COUNT(*) AS n FROM round_players WHERE operator IS NOT NULL "
                               "GROUP BY operator ORDER BY n DESC")
        self.assertGreater(len(counts), len(chart.rows))  # more operators than bars, or this proves nothing
        most = counts[0]["operator"]
        self.assertIn(most, [r["x"] for r in chart.rows])
        values = [r["y"] for r in chart.rows]
        self.assertEqual(values, sorted(values, reverse=True))

    def test_a_line_per_player_agrees_with_ask(self):
        chart = self.chart("my K/D over time vs Sacri")
        series = defaultdict(list)
        for r in chart.rows:
            series[r["series"]].append(r["y"])
        self.assertEqual(set(series), {"Fabian", "Sacri"})
        self.assertEqual(len(series["Fabian"]), 12)
        trend = ask("my K/D per match", self.db, vocab=self.vocab)
        self.assertEqual(series["Fabian"], [row["K/D"] for row in trend.rows])

    def test_bars_agree_with_ask(self):
        chart = self.chart("bar chart of my win rate by map")
        answer = ask("my win rate by map", self.db, vocab=self.vocab)
        mine = {r["x"]: r["y"] for r in chart.rows}
        for row in answer.rows:
            self.assertEqual(mine[row["Map"]], row["Win %"])

    def test_a_split_by_side_really_splits(self):
        chart = self.chart("box plot of kills by side")
        by_side = defaultdict(list)
        for r in chart.rows:
            by_side[r["x"]].append(r["y"])
        self.assertEqual(set(by_side), {"Attack", "Defense"})
        self.assertNotEqual(sorted(by_side["Attack"]), sorted(by_side["Defense"]))
        bars = self.chart("my kills by map split by side as a stacked bar")
        self.assertEqual({r["series"] for r in bars.rows}, {"Attack", "Defense"})

    def test_running_total_and_smoothing(self):
        total = self.chart("running total of my kills")
        values = [r["y"] for r in total.rows]
        self.assertEqual(values, sorted(values))
        self.assertEqual(values[-1], ask("my kills", self.db, vocab=self.vocab).rows[0]["Kills"])
        raw = [r["y"] for r in self.chart("my EPS over time").rows]
        smooth = [r["y"] for r in self.chart("rolling average of 3 of my EPS").rows]
        self.assertEqual(smooth[0], raw[0])
        self.assertAlmostEqual(smooth[2], round(sum(raw[:3]) / 3), delta=1)

    def test_heatmap_and_scatter(self):
        heat = self.chart("heatmap of win rate by map and side")
        self.assertEqual({r["x2"] for r in heat.rows}, {"Attack", "Defense"})
        scatter = self.chart("scatter K/D vs KOST for every player")
        self.assertEqual(len(scatter.rows), 5)
        self.assertTrue(all({"x", "y", "series", "size"} <= set(r) for r in scatter.rows))

    def test_eps_split_by_operator_is_k_d_with_a_note(self):
        chart = self.chart("my EPS by operator")
        self.assertEqual(chart.spec.metric, "kd")
        self.assertTrue(any("EPS" in n for n in chart.notes))

    def test_percentages_are_described_with_a_percent_sign(self):
        self.assertRegex(describe(self.chart("my win rate by map")), r"^Highest: .+ \(\d+(\.\d+)?%\)\. Lowest: ")
        self.assertRegex(describe(self.chart("my headshot % over time")), r"early on, [\d.]+% lately")
        self.assertNotIn("%", describe(self.chart("my K/D by map")))

    def test_nothing_to_chart(self):
        spec = ChartSpec(kind="bar", metric="kd", x="map", who="players", players=["nobody"])
        chart = build(spec, self.db, self.vocab)
        self.assertFalse(chart.ok)
        self.assertTrue(chart.notes)
        self.assertEqual(describe(chart), "There's nothing to chart for that.")
        self.assertFalse(build(ChartSpec(who="team", teams=["Not a team"]), self.db, self.vocab).ok)

    def test_every_combination_builds_and_draws(self):
        """Every kind, with every stat and grouping it can take, builds without an error, and draws."""
        for kind in KINDS:
            for metric in BASIC_METRICS:
                for x in (BASIC_AXES if kind != "scatter" else ("player", "operator", "map")):
                    split = "side" if kind == "heatmap" else "none"
                    spec = ChartSpec(kind=kind, metric=metric, metric2="kost", x=x, split=split)
                    with self.subTest(kind=kind, metric=metric, x=x):
                        chart = build(spec, self.db, self.vocab)
                        if chart.ok:
                            altair_chart(chart).to_dict()
        for split in SPLITS:
            with self.subTest(split=split):
                chart = build(ChartSpec(kind="line", split=split), self.db, self.vocab)
                altair_chart(chart).to_dict()

    def test_matches_are_evenly_spaced_and_shared_by_every_series(self):
        """A night of three matches is three steps along, not a spike on a date axis; two players' lines
        use the same steps, so they still line up in time."""
        chart = self.chart("my K/D over time vs Sacri")
        drawn = altair_chart(chart).to_dict()
        self.assertEqual(drawn["encoding"]["x"]["field"], "step")
        rows = drawn["data"]["values"]
        stamps = sorted({r["x"] for r in rows})
        self.assertEqual({r["step"] for r in rows}, set(range(len(stamps))))
        self.assertTrue(all(r["step"] == stamps.index(r["x"]) for r in rows))
        self.assertIn("datum.value", drawn["encoding"]["x"]["axis"]["labelExpr"])

    def test_the_table_has_readable_columns(self):
        table = self.chart("my K/D over time vs Sacri").table()
        self.assertEqual(set(table[0]), {"Match date", "K/D", "Series"})


class TestFromTheAssistant(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def test_asking_for_a_chart_draws_one(self):
        for text in ("chart my K/D over time", "pie of the operators I play", "plot Sacri vs Sens kills per match",
                     "show me a heatmap of win rate by map and side"):
            with self.subTest(text):
                reply = answer_anything(text, self.db)
                self.assertEqual(reply.kind, "chart")
                self.assertTrue(reply.chart.ok)
        self.assertEqual(answer_anything("how do charts work?", self.db).kind, "guide")

    def test_the_last_days_are_the_askers(self):
        """Read and drawn by the same clock: the demo season ends on Oct 9, 2026."""
        reply = answer_anything("chart my K/D by day over the last 7 days", self.db, now=datetime(2026, 10, 10, 12))
        self.assertTrue(reply.chart.ok)


class TestChartsTab(unittest.TestCase):

    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        for patch in (mock.patch.object(season_stats, "DEFAULT_DB_PATH", Path(folder) / "stats.db"),
                      mock.patch.object(replay_parser, "find_replay_folders", return_value=[]),
                      mock.patch("rosters.update_on_launch"),
                      mock.patch.dict(os.environ, {"LOCALAPPDATA": folder})):
            patch.start()
            self.addCleanup(patch.stop)
        self.at = AppTest.from_file(APP, default_timeout=60)
        self.at.query_params["demo"] = "1"
        self.at.run()
        self.at.switch_page("charts.py").run()

    def test_the_example_names_a_real_teammate(self):
        placeholder = self.at.text_input(key="chart_prompt").placeholder
        db = StatsDB(":memory:")
        demo_season.load(db)  # what the demo shows
        mate = db.teammates(db.me(), limit=1)[0][0]
        db.close()
        self.assertIn(f"vs {mate}", placeholder)  # someone you play with

    def test_a_request_fills_in_the_menus(self):
        at = self.at
        self.assertFalse(at.exception)
        at.text_input(key="chart_prompt").set_value("heatmap of win rate by map and side")
        at.button(key="FormSubmitter:chart_form-Draw").click().run()
        self.assertFalse(at.exception)
        self.assertEqual(at.selectbox(key="chart_kind").value, KINDS["heatmap"])
        self.assertEqual(at.selectbox(key="chart_x").value, AXES["map"])
        self.assertTrue(at.get("vega_lite_chart"))

    def test_the_menus_change_the_chart(self):
        at = self.at
        at.selectbox(key="chart_kind").set_value(KINDS["pie"]).run()
        at.selectbox(key="chart_x").set_value(AXES["operator"]).run()
        self.assertFalse(at.exception)
        self.assertTrue(any("Biggest share" in c.value for c in at.caption))

    def test_examples_keep_and_restore(self):
        at = self.at
        at.button(key="chart_example_3").click().run()  # the scatter
        self.assertEqual(at.selectbox(key="chart_kind").value, KINDS["scatter"])
        at.button(key="chart_keep").click().run()
        at.button(key="chart_example_0").click().run()
        self.assertEqual(at.selectbox(key="chart_kind").value, KINDS["line"])
        at.button(key="chart_saved_0").click().run()
        self.assertEqual(at.selectbox(key="chart_kind").value, KINDS["scatter"])
        at.button(key="chart_forget_0").click().run()
        self.assertFalse([b for b in at.button if b.key == "chart_saved_0"])

    def test_from_ask_to_charts(self):
        at = self.at
        at.switch_page("ask.py").run()
        at.text_input(key="ask_question").set_value("pie of the operators I play")
        at.button(key="FormSubmitter:ask_form-Ask").click().run()
        self.assertFalse(at.exception)
        self.assertTrue(at.get("vega_lite_chart"))
        at.button(key="ask_to_charts").click().run()
        self.assertFalse(at.exception)
        at.switch_page("charts.py").run()  # AppTest doesn't follow st.switch_page; the browser check does
        self.assertEqual(at.selectbox(key="chart_kind").value, KINDS["pie"])


class TestAdvanced(unittest.TestCase):
    """The Charts tab's Advanced options: what typed requests turn on, and that each changes what's drawn."""

    @classmethod
    def setUpClass(cls):
        cls.db = StatsDB(":memory:")
        demo_season.load(cls.db)
        cls.vocab = Vocab.from_db(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def setUp(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        for patch in (mock.patch.object(season_stats, "DEFAULT_DB_PATH", folder / "stats.db"),
                      mock.patch("branding.DEFAULT_DB_PATH", folder / "stats.db"),
                      mock.patch.dict(os.environ, {"LOCALAPPDATA": str(folder)})):
            patch.start()
            self.addCleanup(patch.stop)

    def parse(self, text: str) -> ChartSpec:
        return parse(text, self.vocab)

    def chart(self, spec: ChartSpec | str):
        spec = self.parse(spec) if isinstance(spec, str) else spec
        chart = build(spec, self.db, self.vocab)
        if chart.ok:
            altair_chart(chart).to_dict()  # and it draws
        return chart

    def bars(self, spec: ChartSpec | str) -> dict[str, float]:
        return {r["x"]: r["y"] for r in self.chart(spec).rows}

    def test_what_typed_requests_turn_on(self):
        cases = {  # request: what it sets
            "my K/D by round number": {"x": "round"},
            "our post-plant win % by map": {"metric": "post_plant", "x": "map"},
            "my K/D when we're behind, by map": {"filters": [["score", "in", ["Behind"]]]},
            "kills minus deaths by map with my average": {"metric": "custom", "formula": ["kills", "-", "deaths"],
                                                         "reference": "average"},
            "my K/D by map without Bank": {"filters": [["map", "not in", ["Bank"]]]},
            "kills per match by map": {"metric": "kills", "per": "match", "x": "map"},
            "my K/D by map in rounds 1-4": {"filters": [["round", "between", [1, 4]]]},
            "my K/D by hour of the day": {"x": "hour"},
            "win rate by day of the week": {"x": "weekday"},
            "my kills by map with a trend line": {"trend": True},
            "my K/D by map with a line at 1.2": {"reference": "value", "reference_value": 1.2},
            "stacked bar of rounds won by map and side as percentages": {"kind": "stacked", "normalize": True},
            "K/D by map sorted a to z": {"sort": "name"},
            "my K/D over time zoomed in": {"zero": False},
            "my K/D by map after we win the opening duel": {"filters": [["opening", "in", ["Won"]]]},
            "my K/D by map in rounds we lost": {"filters": [["round_result", "in", ["Lost"]]]},
            "my K/D by map on fridays": {"filters": [["weekday", "in", ["Friday"]]]},
            "my K/D by map showing the values": {"labels": True},
            "my K/D by map with at least 2 matches": {"min_sample": 2},
        }
        for text, expected in cases.items():
            with self.subTest(text):
                spec = self.parse(text)
                self.assertTrue(valid(spec))
                self.assertEqual({k: getattr(spec, k) for k in expected}, expected)

    def test_a_plain_request_turns_nothing_on(self):
        spec = self.parse("my K/D by map")
        self.assertEqual((spec.filters, spec.min_sample, spec.per, spec.formula, spec.reference, spec.compare),
                         ([], 0, "total", None, "none", "none"))
        self.assertEqual(len(self.chart(spec).rows), 9)  # every map, even one played once

    def test_situations_agree_with_team_analytics(self):
        s = team_summary(self.db, [self.vocab.me], min_players=1)
        pairs = {"post_plant": ("post_plant_won", "post_plant"), "retakes": ("retakes_won", "retakes"),
                 "man_down_wins": ("man_down_won", "man_down"), "after_loss": ("after_loss_won", "after_loss"),
                 "after_win": ("after_win_won", "after_win"), "first_round": ("first_rounds_won", "first_rounds"),
                 "plant_rate": ("plants", "attack_rounds")}
        for key, (part, whole) in pairs.items():
            with self.subTest(key):
                chart = self.chart(ChartSpec(kind="bar", metric=key, x="map", reference="average"))
                self.assertTrue(chart.ok)
                self.assertAlmostEqual(chart.references[0]["y"], round(100 * s[part] / s[whole]), delta=0.5)

    def test_filters_narrow_the_chart(self):
        every = self.bars("my K/D by map")
        self.assertNotIn("Bank", self.bars("my K/D by map without Bank"))
        self.assertEqual(set(self.bars("my K/D by map without Bank")), set(every) - {"Bank"})
        for text in ("my K/D by map in rounds 1-4", "my K/D by map when we're behind", "my K/D by map in rounds we lost",
                     "my K/D by map after we win the opening duel", "my K/D by map in wins"):
            with self.subTest(text):
                self.assertNotEqual(self.bars(text), every)
        rounds = self.chart(ChartSpec(kind="bar", metric="rounds", x="round",
                                      filters=[["round", "between", [1, 4]]]))
        self.assertEqual([r["x"] for r in rounds.rows], [1, 2, 3, 4])
        won = self.chart(ChartSpec(kind="bar", metric="win_rate", x="map", won=1))
        self.assertTrue(all(r["y"] == 100 for r in won.rows))

    def test_each_players_matches_with_a_condition(self):
        five = ChartSpec(kind="bar", metric="kills", x="map", conditions=[["kills", ">=", 5]])
        every = self.chart(ChartSpec(kind="histogram", metric="kills"))
        some = self.chart(replace(five, kind="histogram"))
        self.assertLess(len(some.rows), len(every.rows))
        self.assertTrue(all(r["y"] >= 5 for r in some.rows))

    def test_a_stat_of_your_own(self):
        net = self.bars(ChartSpec(kind="bar", metric="custom", formula=["kills", "-", "deaths"], x="map"))
        kills = self.bars("my kills by map")
        deaths = self.bars("my deaths by map")
        self.assertEqual(net, {m: kills[m] - deaths[m] for m in net})
        named = self.chart(ChartSpec(kind="bar", metric="custom", formula=["kills", "-", "deaths"], x="map",
                                     name="Net kills"))
        self.assertTrue(named.title.startswith("Net kills by map"))
        per = self.chart(ChartSpec(kind="bar", metric="kills", per="match", x="map"))
        matches = {r["map"]: r["n"] for r in self.db.query("SELECT map, COUNT(*) AS n FROM matches GROUP BY map")}
        for r in per.rows:
            self.assertAlmostEqual(r["y"], kills[r["x"]] / matches[r["x"]], delta=0.01)

    def test_periods_side_by_side(self):
        last = self.db.query("SELECT MAX(played_at) AS d FROM matches")[0]["d"]
        now = datetime.strptime(last[:10], "%Y-%m-%d")
        chart = build(ChartSpec(kind="bar", metric="kills", x="map", compare="30days"), self.db, self.vocab, now=now)
        self.assertTrue(chart.ok)
        self.assertEqual({r["series"] for r in chart.rows}, {"The 30 days before", "Last 30 days"})
        empty = build(ChartSpec(kind="bar", metric="kills", x="map", compare="month"), self.db, self.vocab,
                      now=datetime(2030, 1, 1))
        self.assertFalse(empty.ok)
        self.assertIn("periods", " ".join(empty.notes))

    def test_lines_across_and_the_look(self):
        self.db.save_goal(self.vocab.me, "kd", 1.3)
        self.addCleanup(self.db.save_goal, self.vocab.me, "kd", None)
        goal = self.chart(ChartSpec(kind="bar", metric="kd", x="map", reference="goal"))
        self.assertEqual(goal.references[0]["y"], 1.3)
        value = self.chart("my K/D by map with a line at 1.2")
        self.assertEqual(value.references[0]["y"], 1.2)
        by_name = [r["x"] for r in self.chart("K/D by map sorted a to z").rows]
        self.assertEqual(by_name, sorted(by_name))
        low = [r["y"] for r in self.chart(ChartSpec(kind="bar", metric="kd", x="map", sort="low")).rows]
        self.assertEqual(low, sorted(low))
        for kind in KINDS:  # every kind with every option on draws
            with self.subTest(kind):
                spec = ChartSpec(kind=kind, metric="kd" if kind != "pie" else "rounds", x="match" if kind in (
                    "line", "area", "histogram", "box") else "map", metric2="kost" if kind == "scatter" else None,
                    split="side" if kind in ("heatmap", "stacked") else "none", trend=True, labels=True, zero=False,
                    normalize=True, scheme="set2", reference="average", sort="high")
                if kind == "scatter":
                    spec.x, spec.who = "player", "everyone"
                self.assertTrue(self.chart(spec).ok)

    def test_new_groupings_build(self):
        for x in ("round", "hour", "weekday", "result", "round_result", "score", "opening", "plant", "man_down"):
            with self.subTest(x):
                self.assertTrue(self.chart(ChartSpec(kind="bar", metric="kd", x=x)).ok)
        for split in ("operator", "site", "opponent", "weekday", "result", "score", "opening"):
            with self.subTest(split):
                self.assertTrue(self.chart(ChartSpec(kind="bar", metric="kd", x="map", split=split)).ok)

    def test_saved_settings_that_cannot_be_drawn_are_refused(self):
        good = asdict(self.parse("kills minus deaths by map with my average"))
        self.assertIsNotNone(clean_spec(good))
        bad = {"formula": ["kills", "^", "deaths"], "per": "hour", "filters": [["password", "in", ["x"]]],
               "conditions": [["kills", "~", 5]], "compare": ["week"], "sort": {"a": 1}, "scheme": "neon",
               "won": True, "reference_value": "lots", "min_sample": -1, "split_limit": 500, "name": "x" * 100}
        for key, value in bad.items():
            with self.subTest(key):
                self.assertIsNone(clean_spec(dict(good, **{key: value})))
        self.assertIsNone(clean_spec(dict(good, metric="custom", formula=None)))

    def test_odd_filter_values_are_only_values(self):
        sneaky = "Bank') OR 1=1 --"
        q = Query(kind="rank", who="me", filters=[("map", "not in", [sneaky]), ("map", "in", [sneaky])])
        rows = _aggregate(self.db, q, self.vocab, ["kd"], "map")
        self.assertEqual(rows, [])  # on no map at all, not on every map
        self.assertTrue(self.db.query("SELECT COUNT(*) AS n FROM matches")[0]["n"])


class TestAdvancedTab(unittest.TestCase):

    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        for patch in (mock.patch.object(season_stats, "DEFAULT_DB_PATH", Path(folder) / "stats.db"),
                      mock.patch.object(replay_parser, "find_replay_folders", return_value=[]),
                      mock.patch("rosters.update_on_launch"),
                      mock.patch.dict(os.environ, {"LOCALAPPDATA": folder})):
            patch.start()
            self.addCleanup(patch.stop)
        self.at = AppTest.from_file(APP, default_timeout=90)
        self.at.query_params["demo"] = "1"
        self.at.run()
        self.at.switch_page("charts.py").run()

    def title(self) -> str:
        charts = self.at.get("vega_lite_chart")
        self.assertFalse(self.at.exception)
        return json.loads(charts[0].proto.spec).get("title", "") if charts else ""

    def test_advanced_options_change_the_chart(self):
        at = self.at
        self.assertFalse([t for t in at.tabs])  # off: the menus as they were
        at.toggle(key="chart_advanced").set_value(True).run()
        self.assertEqual([t.label for t in at.tabs], ["Stat", "Filters", "Rounds", "Compare", "Look"])
        at.selectbox(key="chart_kind").set_value(KINDS["bar"]).run()
        at.selectbox(key="chart_x").set_value(AXES["map"]).run()
        at.selectbox(key="chart_metric").set_value(METRICS["kills"].label).run()
        at.toggle(key="chart_more_own").set_value(True).run()
        at.selectbox(key="chart_more_fop").set_value("-").run()
        at.selectbox(key="chart_more_fb").set_value("deaths").run()
        at.text_input(key="chart_more_name").set_value("Net kills").run()
        self.assertTrue(self.title().startswith("Net kills by map"))
        at.selectbox(key="chart_more_won").set_value(1).run()
        at.multiselect(key="chart_more_no_maps").set_value(["Bank"]).run()
        next(s for s in at.slider if (s.key or "").startswith("chart_more_rounds~")).set_value((1, 4)).run()
        at.multiselect(key="chart_more_score").set_value(["Behind"]).run()
        title = self.title()
        for bit in ("in wins", "not on Bank", "rounds 1", "when behind"):
            self.assertIn(bit, title)
        at.selectbox(key="chart_more_reference").set_value("average").run()
        at.toggle(key="chart_more_labels").set_value(True).run()
        self.assertTrue(self.title())

        # kept with a name; off, it says Advanced settings are in use, and clears them
        at.text_input(key="chart_keep_name").set_value("My net kills").run()
        at.button(key="chart_keep").click().run()
        self.assertIn("My net kills", [b.label for b in at.button if (b.key or "").startswith("chart_saved_")])
        at.toggle(key="chart_advanced").set_value(False).run()
        self.assertTrue([b for b in at.button if b.key == "chart_clear_more"])
        at.button(key="chart_clear_more").click().run()
        self.assertEqual(self.title(), "Kills by map · Fabian")
        at.button(key="chart_saved_0").click().run()
        self.assertTrue(self.title().startswith("Net kills by map (in wins"))

    def test_a_typed_request_shows_its_advanced_settings(self):
        at = self.at
        at.text_input(key="chart_prompt").set_value("my K/D when we're behind, by map")
        at.button(key="FormSubmitter:chart_form-Draw").click().run()
        self.assertIn("when behind", self.title())
        self.assertTrue(any("Advanced settings" in c.value for c in at.caption))
        at.toggle(key="chart_advanced").set_value(True).run()
        self.assertEqual(at.multiselect(key="chart_more_score").value, ["Behind"])


if __name__ == "__main__":
    unittest.main()
