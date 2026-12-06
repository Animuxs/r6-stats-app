"""The Charts tab: any chart of any stat. Type what you want to see ("my K/D over time vs Sacri", "pie of the
operators I play", "heatmap of win rate by map and side"), or pick it from the menus: the request fills the
menus in, so it can be adjusted from there. Charts come from chart_engine.py and are drawn by chart_view.py.

The Advanced switch (remembered in the Windows app) lists every stat and slice in the menus and opens the
Advanced options: a count per match or per round, a stat of your own, filters down to the round (the score, the
opening duel, the defuser, man down, the round's number and result, the time of day), periods side by side,
and how the chart looks. Kept charts are saved in the Windows app, under a name of your own."""

from __future__ import annotations

import copy
import json
from dataclasses import asdict, fields
from datetime import date, datetime, timedelta
from typing import Any, Callable

import streamlit as st

from ask_engine import METRICS, Vocab
from boards import clean_spec, panel, pin_button
from branding import local_preferences, preference_path, write_json
from chart_engine import (AXES, BASIC_AXES, BASIC_METRICS, BASIC_SPLITS, CHART_METRICS, COMPARE, COMPARISONS,
                          CONDITION_METRICS, COUNTS, CUSTOM, KINDS, OPS, PER, REFERENCES, SCHEMES, SORTS, SPLITS,
                          VALUES, WHO, ChartSpec, build, describe, formula_ok, parse)
from chart_view import altair_chart, draw
from metrics_engine import rows_csv
from session import Session
from stats_db import EVENT, nice_day
from tab import Tab
from ui import md

EXAMPLES = ["My K/D over time", "Pie of the operators I play", "Heatmap of win rate by map and side",
            "Scatter K/D vs KOST for every player", "Rolling average of my EPS", "Win rate by map",
            "Box plot of kills by side", "Running total of my kills"]
ADVANCED_EXAMPLES = ["My K/D by round number", "Our post-plant win % by map", "My K/D when we're behind, by map",
                     "Kills minus deaths by map with my average"]
SIDES = {"": "Both sides", "attack": "Attack", "defense": "Defense"}
STATS = {k: METRICS[k].label for k in CHART_METRICS}
DOTS = {k: AXES[k] for k in ("player", "operator", "map")}
EVERY_TYPE = "Every match type"
# each menu: its key's ending, and {value: what the menu shows} (the menus hold what they show); without Advanced,
# only the first ones are offered
MENUS = {"kind": KINDS, "metric": STATS, "metric2": STATS, "x": AXES, "split": SPLITS, "who": WHO, "side": SIDES}
BASIC = {"metric": BASIC_METRICS, "metric2": BASIC_METRICS, "x": BASIC_AXES, "split": BASIC_SPLITS}
_KEY = "chart_"  # the menus' keys: chart_kind, chart_metric, ...
_SAVED = "chart_saved"  # charts kept for this session (the website, the demo): [(title, spec fields)]
_MORE = "chart_more"  # the Advanced settings: ChartSpec's fields from `per` on, `limit`, and `own` (a stat of yours)
_ADVANCED = "chart_advanced"  # the Advanced switch
_FIELDS = [f.name for f in fields(ChartSpec)]
ADVANCED_FIELDS = _FIELDS[_FIELDS.index("per"):] + ["limit"]
_DEFAULTS: dict[str, Any] = {**{name: getattr(ChartSpec(), name) for name in ADVANCED_FIELDS}, "own": False}
_ROUNDS = 25  # the rounds slider's last round (overtime included)


def _value(session: Session, name: str) -> str:
    """A menu's value (what it stands for, not what it shows)."""
    shown = session.get(_KEY + name)
    return next((v for v, label in MENUS[name].items() if label == shown), next(iter(MENUS[name])))


def _show(session: Session, name: str, value: str | None) -> None:
    menu = MENUS[name]
    session.set(_KEY + name, menu.get(value or "", next(iter(menu.values()))))


def _options(session: Session, name: str, advanced: bool) -> list[str]:
    """What a menu offers: everything with Advanced on, else the first ones (and whatever it's set to)."""
    keys = list(MENUS[name]) if advanced else list(BASIC.get(name, MENUS[name]))
    shown = [MENUS[name][k] for k in keys]
    current = session.get(_KEY + name)
    return shown + [current] if current in MENUS[name].values() and current not in shown else shown


def _more(session: Session) -> dict[str, Any]:
    """The Advanced settings in use (the defaults for any not set)."""
    return {**copy.deepcopy(_DEFAULTS), **copy.deepcopy(session.get(_MORE) or {})}


def _put(session: Session, spec: ChartSpec) -> None:
    """Set the menus to a spec (in a callback, before they're drawn)."""
    for name in ("kind", "metric", "x", "split", "who", "side"):
        _show(session, name, getattr(spec, name))
    if spec.metric == CUSTOM:
        _show(session, "metric", spec.formula[0] if formula_ok(spec.formula) else "kd")
    _show(session, "metric2", spec.metric2 or "kost")
    for name in ("players", "teams", "maps", "operators", "opponents", "events", "stage", "rolling", "cumulative"):
        session.set(_KEY + name, getattr(spec, name))
    session.set(_KEY + "match_type", spec.match_type or EVERY_TYPE)
    session.set(_KEY + "last_n", spec.last_matches or 0)
    for name in ("since", "until"):
        session.set(_KEY + name, getattr(spec, name))
    session.set(_KEY + "notes", list(spec.notes))
    more = {name: copy.deepcopy(getattr(spec, name)) for name in ADVANCED_FIELDS}
    more["own"] = spec.metric == CUSTOM
    session.set(_MORE, more)


def _from_prompt() -> None:
    session = Session()
    text = (session.get("chart_prompt") or "").strip()
    if not text:
        return
    with session.stats() as db:
        if not db.summary()["matches"]:
            return
        spec = parse(text, Vocab.from_db(db))
    _put(session, spec)
    session.set("chart_asked", text)
    session.set("chart_customizing", False)


def _example(text: str) -> None:
    Session().set("chart_prompt", text)
    _from_prompt()


# ------------------------------------------- what's remembered (Windows app) --

def _remembered(session: Session) -> bool:
    """Whether the switch and kept charts are saved on this PC (the Windows app), not just for this visit."""
    return not session.demo and local_preferences()


def _prefs() -> dict[str, Any]:
    try:
        value = json.loads(preference_path().with_name("charts.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _save_prefs(**changes: Any) -> None:
    try:
        write_json({**_prefs(), **changes}, preference_path().with_name("charts.json"))
    except OSError:
        pass  # kept for this visit, just not remembered


def _kept(session: Session) -> list[tuple[str, dict[str, Any]]]:
    """The charts kept: (title, spec fields), newest first."""
    if not _remembered(session):
        return list(session.get(_SAVED, []))
    kept = []
    for item in _prefs().get("kept", [])[:50]:
        if isinstance(item, list) and len(item) == 2 and isinstance(item[0], str) and (values := clean_spec(item[1])):
            kept.append((item[0][:120], values))
    return kept


def _set_kept(session: Session, kept: list[tuple[str, dict[str, Any]]]) -> None:
    if _remembered(session):
        _save_prefs(kept=[[title, values] for title, values in kept[:50]])
    else:
        session.set(_SAVED, kept[:20])


def _restore(index: int) -> None:
    session = Session()
    kept = _kept(session)
    if 0 <= index < len(kept):
        _put(session, ChartSpec(**kept[index][1]))
        session.set("chart_asked", None)


def _forget(index: int) -> None:
    session = Session()
    kept = _kept(session)
    if 0 <= index < len(kept):
        del kept[index]
        _set_kept(session, kept)


def _switched() -> None:
    session = Session()
    if _remembered(session):
        _save_prefs(advanced=bool(session.get(_ADVANCED)))


# ------------------------------------------------------- changing the menus --

def _edited() -> None:
    """A menu was changed by hand: it's no longer just the request's chart, and what a request set that no menu
    shows goes (its dates and, with Advanced off, its Advanced settings)."""
    session = Session()
    if not session.get(_ADVANCED):
        for name in ("since", "until"):
            session.set(_KEY + name, None)
        session.set(_MORE, None)
    _touched(session)


def _touched(session: Session) -> None:
    session.set(_KEY + "notes", [])
    session.set("chart_asked", None)
    session.set("chart_customizing", True)  # keep the menus open while they're being used


def _clear_more() -> None:
    session = Session()
    session.set(_MORE, None)
    for name in ("since", "until"):
        session.set(_KEY + name, None)
    _touched(session)


def _bind(session: Session, name: str, value: Any) -> str:
    """An Advanced widget's key, set to show `value` (the settings hold the truth; the widgets show it)."""
    key = f"chart_more_{name}"
    session.set(key, value)
    return key


def _fresh(name: str, value: Any) -> str:
    """The name of a widget that's given its value (a range slider, a date): one of its own for each value, so it
    shows the settings when they change from elsewhere (a request, a kept chart)."""
    return f"{name}~{value}"


def _store(name: str, apply: Callable[[dict[str, Any], Any, Session], None]) -> None:
    """An Advanced widget was changed: put its value into the settings."""
    session = Session()
    more = _more(session)
    apply(more, session.get(f"chart_more_{name}"), session)
    session.set(_MORE, more)
    _touched(session)


def _set(field: str, convert: Callable[[Any], Any] = lambda v: v) -> Callable:
    return lambda more, value, session: more.__setitem__(field, convert(value))


def _filter(more: dict[str, Any], dim: str, op: str, default: Any = None) -> Any:
    return next((f[2] for f in more["filters"] if f[0] == dim and f[1] == op), default)


def _set_filter(dim: str, op: str, convert: Callable[[Any], list | None] = lambda v: list(v or [])) -> Callable:
    """Keep to (or leave out) these values of a slice; none, or everything, is no filter."""
    def apply(more: dict[str, Any], value: Any, session: Session) -> None:
        values = convert(value)
        more["filters"] = [f for f in more["filters"] if not (f[0] == dim and f[1] == op)] + (
            [[dim, op, values]] if values else [])
    return apply


_ANY = "Any"  # the choice that keeps to nothing (a widget shows None as nothing picked at all)


def _one(value: Any) -> list | None:
    return [value] if value and value != _ANY else None


def _formula_part(i: int) -> Callable:
    def apply(more: dict[str, Any], value: Any, session: Session) -> None:
        formula = list(more["formula"]) if formula_ok(more["formula"]) else ["kills", "-", "deaths"]
        formula[i] = value
        more["formula"] = formula
    return apply


def _own(more: dict[str, Any], value: Any, session: Session) -> None:
    more["own"] = bool(value)
    if value and not formula_ok(more["formula"]):  # start from the stat on show: a count per match, say
        metric = _value(session, "metric")
        more["formula"] = [metric, "/", "matches"] if metric in COUNTS else ["kills", "-", "deaths"]


def _stamp(day: date | None, end: bool = False) -> str | None:
    """A date as the start of that day, or (end) of the next: a range's end is the day after its last."""
    if not isinstance(day, date):
        return None
    return f"{day + timedelta(days=1) if end else day} 00:00:00"


def _day(stamp: str | None, end: bool = False) -> date | None:
    try:
        day = datetime.strptime(str(stamp)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None
    return day - timedelta(days=1) if end else day


def _date_setter(name: str, end: bool) -> Callable:
    return lambda more, value, session: session.set(_KEY + name, _stamp(value, end))


def _conditions(more: dict[str, Any], value: Any, session: Session) -> None:
    rows = []
    for i in range(3):
        stat, op, number = (session.get(f"chart_more_cond_{part}_{i}") for part in ("stat", "op", "value"))
        if stat and stat != _ANY and op in COMPARISONS and isinstance(number, (int, float)):
            rows.append([stat, op, float(number)])
    more["conditions"] = rows


def _period_shown(more: dict[str, Any], i: int) -> tuple:
    period = more["periods"][i] if i < len(more["periods"]) else None
    return (_day(period[1]), _day(period[2], True)) if period and period[2] else ()


def _periods(more: dict[str, Any], value: Any, session: Session) -> None:
    periods = []
    for i in range(2):
        picked = session.get("chart_more_" + _fresh(f"period_{i}", _period_shown(more, i)))
        if isinstance(picked, (list, tuple)) and len(picked) == 2:
            first, last = picked
            periods.append([f"{nice_day(str(first))} – {nice_day(str(last))}", _stamp(first), _stamp(last, True)])
    more["periods"] = periods


def _rounds(more: dict[str, Any], value: Any, session: Session) -> None:
    first, last = value
    _set_filter("round", "between", lambda v: None if (first, last) == (1, _ROUNDS) else [first, last])(
        more, value, session)


def _hours(more: dict[str, Any], value: Any, session: Session) -> None:
    first, last = value
    _set_filter("hour", "in", lambda v: None if (first, last) == (0, 23) else
                [f"{h:02d}:00" for h in range(first, last + 1)])(more, value, session)


class ChartsTab(Tab):
    """Any chart, from a sentence or the menus."""

    title, name = "Charts", "charts"

    def render(self) -> None:
        st.caption("Draw any stat any way: progress over time, comparisons, shares, spreads, two stats against each "
                   "other. Type what you want to see, or pick it from the menus.")
        with self.stats() as db:
            if not self.has_matches(db):
                return
            vocab = Vocab.from_db(db)
            me = db.me()
            if not self.session.has(_ADVANCED):  # the Windows app remembers it
                self.session.set(_ADVANCED, bool(_prefs().get("advanced")) if _remembered(self.session) else False)
            # the example names someone you actually play with, not a demo player
            mate = next((name for name, _ in db.teammates(me, limit=1)), None) if me else None
            if asked := self.session.pop("chart_from_elsewhere", None):  # the assistant's or Ask's chart
                self.session.set("chart_prompt", asked)
                _put(self.session, parse(asked, vocab))
                self.session.set("chart_asked", asked)
            with st.form("chart_form", border=False):
                left, right = st.columns([5, 1], vertical_alignment="bottom")
                left.text_input("What do you want to see?", key="chart_prompt",
                                placeholder=f"e.g. my K/D over time{f' vs {mate}' if mate else ''}, or a pie "
                                            "of the operators I play")
                right.form_submit_button("Draw", type="primary", on_click=_from_prompt, width="stretch")
            advanced = bool(self.session.get(_ADVANCED))
            examples = EXAMPLES + (ADVANCED_EXAMPLES if advanced else [])
            columns = st.columns(4)
            for i, example in enumerate(examples):
                columns[i % 4].button(example, key=f"chart_example_{i}", on_click=_example, args=(example,),
                                      width="stretch")
            st.toggle("Advanced", key=_ADVANCED, on_change=_switched,
                      help="Every stat and way to slice it, stats of your own, filters down to the round (the score, "
                           "the opening duel, the defuser, man down), periods side by side, and how the chart looks")
            spec = self.menus(vocab, db, advanced)
            chart = build(spec, db, vocab)
            st.divider()
            draw(chart, height=380)
            if chart.ok:
                st.caption(md(describe(chart)))
                self.actions(chart, spec)
            self.saved()

    def menus(self, vocab: Vocab, db, advanced: bool) -> ChartSpec:
        """The chart's menus (filled in by a request), read into a spec."""
        s = self.session
        if not s.has(_KEY + "kind"):
            _put(s, ChartSpec())
        names = {key: vocab.players[key] for key in sorted(vocab.players, key=lambda k: vocab.players[k].casefold())}
        known = {"players": names, "teams": vocab.rosters, "maps": vocab.maps, "operators": vocab.operators,
                 "opponents": vocab.opponents, "events": vocab.events}
        for key, values in known.items():  # drop what this database doesn't have
            s.set(_KEY + key, [v for v in s.get(_KEY + key) or [] if v in values])
        # what you've set a match to be, or what its replay says
        types = [EVERY_TYPE, *dict.fromkeys(vocab.types + vocab.match_types)]
        stages = list(dict.fromkeys(v for stage in vocab.stages for v in (stage.split(": ")[0], stage)))
        if s.get(_KEY + "match_type") not in types:
            s.set(_KEY + "match_type", EVERY_TYPE)
        if s.get(_KEY + "stage") not in stages:
            s.set(_KEY + "stage", None)
        kind = _value(s, "kind")
        if kind == "scatter" and _value(s, "x") not in DOTS:
            _show(s, "x", "player")  # a scatter's dots are players, operators or maps
        # closed until someone uses the menus, so the chart sits right under the request
        with st.expander("Customize the chart", expanded=bool(s.get("chart_customizing")), icon=":material/tune:"):
            a, b, c, d = st.columns(4)
            a.selectbox("Chart", list(KINDS.values()), key=_KEY + "kind", on_change=_edited)
            kind = _value(s, "kind")
            b.selectbox("Stat", _options(s, "metric", advanced), key=_KEY + "metric", on_change=_edited)
            if kind == "scatter":
                c.selectbox("Against", _options(s, "metric2", advanced), key=_KEY + "metric2", on_change=_edited)
                if _value(s, "x") not in DOTS:
                    _show(s, "x", "player")
                d.selectbox("Each dot is a", list(DOTS.values()), key=_KEY + "x", on_change=_edited)
            elif kind == "histogram":
                c.caption("A histogram shows how often each value came up: one per player per match.")
            else:
                c.selectbox("Slices" if kind == "pie" else "Along", _options(s, "x", advanced), key=_KEY + "x",
                            on_change=_edited)
                d.selectbox("Against" if kind == "heatmap" else "Split by", _options(s, "split", advanced),
                            key=_KEY + "split", on_change=_edited)
            e, f, g, h = st.columns(4)
            e.selectbox("Whose stats", list(WHO.values()), key=_KEY + "who", on_change=_edited)
            who = _value(s, "who")
            if who == "players":
                f.multiselect("Players", list(names), format_func=names.get, key=_KEY + "players",
                              placeholder="Pick players", on_change=_edited)
            elif who == "team":
                f.multiselect("Teams", list(vocab.rosters), key=_KEY + "teams",
                              placeholder="Build teams on Team Analytics", on_change=_edited)
            g.multiselect("Maps", vocab.maps, key=_KEY + "maps", placeholder="Every map", on_change=_edited)
            h.selectbox("Side", list(SIDES.values()), key=_KEY + "side", on_change=_edited)
            if vocab.opponents:
                i, o, j, k, m = st.columns(5)
            else:
                (i, j, k, m), o = st.columns(4), None
            i.multiselect("Operators", vocab.operators, key=_KEY + "operators", placeholder="Every operator",
                          on_change=_edited)
            if o is not None:  # the teams you've played, by name ("vs Metro Tech")
                o.multiselect("Opponents", vocab.opponents, key=_KEY + "opponents", placeholder="Every opponent",
                              on_change=_edited)
            j.selectbox("Match type", types, key=_KEY + "match_type", on_change=_edited)
            k.number_input("Last N matches (0 = all)", min_value=0, max_value=500, step=1, key=_KEY + "last_n",
                           on_change=_edited)
            if kind in ("line", "area"):
                m.slider("Smooth over", 0, 10, key=_KEY + "rolling", help="A moving average over this many points")
                m.checkbox("Running total", key=_KEY + "cumulative", help="Add each point to the ones before (counts)")
            if stages or vocab.events:
                n, p = st.columns(2)
                n.selectbox("Stage", stages, index=None, key=_KEY + "stage", placeholder="Every stage", on_change=_edited)
                p.multiselect(EVENT, vocab.events, key=_KEY + "events", placeholder="Every match", on_change=_edited)
        more = _more(s)
        metric = _value(s, "metric")
        if advanced:
            self.advanced(vocab, db, more, kind, metric, names)
            more = _more(s)
        elif any(more[name] != _DEFAULTS[name] for name in _DEFAULTS) or s.get(_KEY + "since") or s.get(_KEY + "until"):
            left, right = st.columns([5, 1], vertical_alignment="center")
            left.caption("This chart also uses Advanced settings your request asked for. Turn on **Advanced** to see "
                         "or change them.")
            right.button("Clear them", key="chart_clear_more", on_click=_clear_more, width="stretch")
        match_type = s.get(_KEY + "match_type")
        own = more["own"] and formula_ok(more["formula"])
        spec = ChartSpec(kind=kind, metric=CUSTOM if own else metric, metric2=_value(s, "metric2"),
                         x=_value(s, "x") if kind != "histogram" else "match", split=_value(s, "split"),
                         who=who, players=s.get(_KEY + "players") or [], teams=s.get(_KEY + "teams") or [],
                         maps=s.get(_KEY + "maps") or [], operators=s.get(_KEY + "operators") or [],
                         side=_value(s, "side") or None, match_type=None if match_type == EVERY_TYPE else match_type,
                         last_matches=s.get(_KEY + "last_n") or None, since=s.get(_KEY + "since"),
                         until=s.get(_KEY + "until"), stage=s.get(_KEY + "stage"),
                         events=list(s.get(_KEY + "events") or []),
                         opponents=list(s.get(_KEY + "opponents") or []),
                         rolling=(s.get(_KEY + "rolling") or 0) if kind in ("line", "area") else 0,
                         cumulative=bool(s.get(_KEY + "cumulative")) and kind in ("line", "area"),
                         notes=list(s.get(_KEY + "notes") or []),
                         **{name: more[name] for name in ADVANCED_FIELDS if name != "formula"},
                         formula=more["formula"] if own else None)
        if who == "players" and not spec.players:
            spec.who = "me"
        if who == "team" and not spec.teams:
            spec.who = "my_team"
        if s.get("chart_asked"):
            st.caption(f"🔎 Drawn from: “{md(s.get('chart_asked'))}”. Change anything above.")
        return spec

    def advanced(self, vocab: Vocab, db, more: dict[str, Any], kind: str, metric: str, names: dict[str, str]) -> None:
        """The Advanced options: what each shows comes from the settings, and changing it changes them."""
        s = self.session
        label = lambda k: METRICS[k].label  # noqa: E731
        with st.expander("Advanced options", expanded=True, icon=":material/science:"):
            stat, filters, rounds, compare, look = st.tabs(["Stat", "Filters", "Rounds", "Compare", "Look"])
            with stat:
                a, b = st.columns(2)
                a.radio("Show it as", list(PER), format_func=PER.get, horizontal=True, key=_bind(s, "per", more["per"]),
                        on_change=_store, args=("per", _set("per")),
                        disabled=more["own"] or metric not in COUNTS or metric in ("matches", "rounds"),
                        help="A count (kills, plants, clutches, ...) as it is, or per match or per round played")
                b.toggle("Use a stat of my own", key=_bind(s, "own", more["own"]), on_change=_store, args=("own", _own),
                         help="Two stats together: kills minus deaths, headshots divided by kills, ...")
                if more["own"]:
                    formula = more["formula"] if formula_ok(more["formula"]) else ["kills", "-", "deaths"]
                    c, d, e, f = st.columns([3, 1, 3, 3])
                    c.selectbox("This", CHART_METRICS, format_func=label, key=_bind(s, "fa", formula[0]),
                                on_change=_store, args=("fa", _formula_part(0)))
                    d.selectbox("And", list(OPS), format_func=OPS.get, key=_bind(s, "fop", formula[1]),
                                on_change=_store, args=("fop", _formula_part(1)))
                    e.selectbox("That", CHART_METRICS, format_func=label, key=_bind(s, "fb", formula[2]),
                                on_change=_store, args=("fb", _formula_part(2)))
                    f.text_input("Call it", key=_bind(s, "name", more["name"]), max_chars=60,
                                 placeholder=f"{label(formula[0])} {OPS[formula[1]]} {label(formula[2])}",
                                 on_change=_store, args=("name", _set("name", lambda v: (v or "").strip()[:60])))
                st.caption("Every stat is in the **Stat** menu above now: clutches won, lost and played (and each "
                           "size, 1v1 to 1v5), and your team's rounds by situation: openings won, post-plant and "
                           "retake win %, plants, man down, bouncing back after a lost round, the first round.")
            with filters:
                a, b, c = st.columns(3)
                a.selectbox("Matches", [_ANY, 1, 0], key=_bind(s, "won", _ANY if more["won"] is None else more["won"]),
                            format_func={_ANY: "Won and lost", 1: "Only wins", 0: "Only losses"}.get,
                            on_change=_store, args=("won", _set("won", lambda v: None if v == _ANY else v)))
                since, until = _day(s.get(_KEY + "since")), _day(s.get(_KEY + "until"), True)
                b.date_input("From", value=since, key="chart_more_" + _fresh("from", since), format="YYYY-MM-DD",
                             on_change=_store, args=(_fresh("from", since), _date_setter("since", False)))
                c.date_input("To", value=until, key="chart_more_" + _fresh("to", until), format="YYYY-MM-DD",
                             on_change=_store, args=(_fresh("to", until), _date_setter("until", True)))
                a, b, c = st.columns(3)
                a.multiselect("Leave out maps", vocab.maps, key=_bind(s, "no_maps", _filter(more, "map", "not in", [])),
                              placeholder="None", on_change=_store, args=("no_maps", _set_filter("map", "not in")))
                b.multiselect("Leave out operators", vocab.operators,
                              key=_bind(s, "no_ops", _filter(more, "operator", "not in", [])), placeholder="None",
                              on_change=_store, args=("no_ops", _set_filter("operator", "not in")))
                c.multiselect("Leave out opponents", vocab.opponents,
                              key=_bind(s, "no_opponents", _filter(more, "opponent", "not in", [])), placeholder="None",
                              on_change=_store, args=("no_opponents", _set_filter("opponent", "not in")))
                a, b, c = st.columns(3)
                sites = db.most_played("site", 60)
                a.multiselect("Only at these sites", sites, key=_bind(s, "sites", _filter(more, "site", "in", [])),
                              placeholder="Every site", on_change=_store, args=("sites", _set_filter("site", "in")))
                b.multiselect("Playing with", list(names), format_func=names.get,
                              key=_bind(s, "with", _filter(more, "teammate", "with", [])), placeholder="Anyone",
                              help="Only the matches these players were on the same side in",
                              on_change=_store, args=("with", _set_filter("teammate", "with")))
                c.multiselect("Playing against", list(names), format_func=names.get,
                              key=_bind(s, "against", _filter(more, "against", "with", [])), placeholder="Anyone",
                              help="Only the matches these players were on the other side in",
                              on_change=_store, args=("against", _set_filter("against", "with")))
                st.markdown("**Only each player's matches where they got**")
                rows = more["conditions"] + [[_ANY, ">=", 0]] * 3
                for i, (cond_stat, op, number) in enumerate(rows[:3]):
                    a, b, c = st.columns([3, 2, 2])
                    a.selectbox(f"Stat {i + 1}", [_ANY] + CONDITION_METRICS, key=_bind(s, f"cond_stat_{i}", cond_stat),
                                format_func=lambda k: "—" if k == _ANY else METRICS[k].label, label_visibility="collapsed",
                                on_change=_store, args=(f"cond_stat_{i}", _conditions))
                    b.selectbox(f"Is {i + 1}", list(COMPARISONS), format_func=COMPARISONS.get,
                                key=_bind(s, f"cond_op_{i}", op), label_visibility="collapsed",
                                on_change=_store, args=(f"cond_op_{i}", _conditions))
                    c.number_input(f"Value {i + 1}", key=_bind(s, f"cond_value_{i}", float(number)), step=1.0,
                                   label_visibility="collapsed", on_change=_store, args=(f"cond_value_{i}", _conditions))
                a, b = st.columns(2)
                a.number_input("First N matches (0 = off)", min_value=0, max_value=500, step=1,
                               key=_bind(s, "first", more["first_matches"] or 0),
                               help="The oldest ones: how you started. Last N matches (above) wins if both are set",
                               on_change=_store, args=("first", _set("first_matches", lambda v: int(v or 0) or None)))
                b.number_input("Leave out bars and dots with fewer matches than", min_value=0, max_value=1000, step=1,
                               key=_bind(s, "min", more["min_sample"]),
                               help="Rounds, when the chart is per round (operators, sides, sites, a round's situation)",
                               on_change=_store, args=("min", _set("min_sample", lambda v: int(v or 0))))
            with rounds:
                st.caption("These keep to some rounds of each match, so the chart counts rounds, not whole matches.")
                shown = tuple(_filter(more, "round", "between", [1, _ROUNDS]))
                st.slider("Rounds", 1, _ROUNDS, value=shown, key="chart_more_" + _fresh("rounds", shown),
                          on_change=_store, args=(_fresh("rounds", shown), _rounds),
                          help="Round 1 to round 4: the start of each match")
                a, b, c = st.columns(3)
                for column, dim, title in ((a, "round_result", "Round result"), (b, "opening", "Opening duel"),
                                           (c, "plant", "Defuser")):
                    picked = (_filter(more, dim, "in") or [_ANY])[0]
                    column.radio(title, [_ANY, *VALUES[dim]], key=_bind(s, dim, picked), horizontal=True,
                                 on_change=_store, args=(dim, _set_filter(dim, "in", _one)))
                a, b, c = st.columns(3)
                picked = (_filter(more, "man_down", "in") or [_ANY])[0]
                a.radio("Man down", [_ANY, *VALUES["man_down"]], key=_bind(s, "man_down", picked),
                        on_change=_store, args=("man_down", _set_filter("man_down", "in", _one)))
                b.multiselect("Score before the round", VALUES["score"], key=_bind(s, "score", _filter(more, "score", "in", [])),
                              placeholder="Any score", on_change=_store, args=("score", _set_filter("score", "in")))
                c.multiselect("Days of the week", VALUES["weekday"],
                              key=_bind(s, "weekday", _filter(more, "weekday", "in", [])), placeholder="Any day",
                              on_change=_store, args=("weekday", _set_filter("weekday", "in")))
                hours = sorted(int(h[:2]) for h in _filter(more, "hour", "in", []))
                shown = (hours[0], hours[-1]) if hours else (0, 23)
                st.slider("Time of day the match started", 0, 23, value=shown, format="%d:00",
                          key="chart_more_" + _fresh("hours", shown), on_change=_store,
                          args=(_fresh("hours", shown), _hours))
                if hours and hours != list(range(hours[0], hours[-1] + 1)):
                    st.caption(f"From your request: {', '.join(f'{h}:00' for h in hours)}. Move the slider to change it.")
            with compare:
                a, b = st.columns(2)
                a.selectbox("Side by side", list(COMPARE), format_func=COMPARE.get, key=_bind(s, "compare", more["compare"]),
                            help="A line or bar for each period, for whoever the chart is about",
                            on_change=_store, args=("compare", _set("compare")))
                b.slider("Most lines or bars a split makes", 2, 20, key=_bind(s, "split_limit", more["split_limit"]),
                         on_change=_store, args=("split_limit", _set("split_limit", int)))
                if more["compare"] == "custom":
                    a, b = st.columns(2)
                    for i, column in enumerate((a, b)):
                        shown = _period_shown(more, i)
                        column.date_input(f"Period {i + 1}", value=shown, format="YYYY-MM-DD",
                                          key="chart_more_" + _fresh(f"period_{i}", shown),
                                          on_change=_store, args=(_fresh(f"period_{i}", shown), _periods))
            with look:
                a, b, c = st.columns(3)
                a.selectbox("Order", list(SORTS), format_func=SORTS.get, key=_bind(s, "sort", more["sort"]),
                            on_change=_store, args=("sort", _set("sort")))
                b.slider("Bars or slices shown", 1, 50, key=_bind(s, "limit", more["limit"]),
                         help="The rest are left out (times, rounds and days are always all shown)",
                         on_change=_store, args=("limit", _set("limit", int)))
                c.selectbox("Colors", list(SCHEMES), format_func=SCHEMES.get, key=_bind(s, "scheme", more["scheme"]),
                            on_change=_store, args=("scheme", _set("scheme")))
                a, b, c = st.columns(3)
                a.selectbox("A line across it", list(REFERENCES), format_func=REFERENCES.get,
                            key=_bind(s, "reference", more["reference"]), on_change=_store, args=("reference", _set("reference")))
                if more["reference"] == "value":
                    b.number_input("At", key=_bind(s, "reference_value", float(more["reference_value"] or 0)),
                                   step=0.1, on_change=_store, args=("reference_value", _set("reference_value", float)))
                a, b, c, d = st.columns(4)
                a.toggle("Trend line", key=_bind(s, "trend", more["trend"]), disabled=kind not in ("line", "area", "scatter"),
                         help="Line, area and scatter charts", on_change=_store, args=("trend", _set("trend", bool)))
                b.toggle("Values on it", key=_bind(s, "labels", more["labels"]),
                         on_change=_store, args=("labels", _set("labels", bool)))
                c.toggle("Start at zero", key=_bind(s, "zero", more["zero"]),
                         help="Off zooms in on the stat's own range", on_change=_store, args=("zero", _set("zero", bool)))
                d.toggle("Stacked as shares", key=_bind(s, "normalize", more["normalize"]), disabled=kind != "stacked",
                         help="Each stacked bar as 100%", on_change=_store, args=("normalize", _set("normalize", bool)))

    def actions(self, chart, spec: ChartSpec) -> None:
        with st.expander("The numbers", icon=":material/table:"):
            table = chart.table()
            st.dataframe(table, hide_index=True)
            left, right = st.columns(2)
            left.download_button("⬇ CSV", rows_csv(table).encode("utf-8"), file_name="r6_chart.csv", mime="text/csv",
                                 key="chart_csv")
            right.download_button("⬇ The chart", altair_chart(chart, 420).to_html().encode("utf-8"),
                                  file_name="r6_chart.html", mime="text/html", key="chart_html",
                                  help="Opens in a web browser (online), where its ⋯ menu saves it as a PNG or SVG picture")
        # as asked, so "this month" moves on with the months; or exactly as set in the menus
        asked = self.session.get("chart_asked")
        pin_button(self.session, "chart_pin", panel("chart", asked or "", None if asked else asdict(spec)))
        left, right = st.columns([3, 2], vertical_alignment="bottom")
        left.text_input("Name", key="chart_keep_name", placeholder=chart.title[:80], max_chars=120,
                        label_visibility="collapsed")
        if right.button("Keep this chart", icon=":material/bookmark_add:", key="chart_keep", width="stretch",
                        help="Keep it in the list below to come back to (in the Windows app, after a restart too)"):
            kept = _kept(self.session)
            values = {f.name: copy.deepcopy(getattr(spec, f.name)) for f in fields(ChartSpec)}
            if all(v != values for _, v in kept):
                name = (self.session.get("chart_keep_name") or "").strip()[:120] or chart.title
                _set_kept(self.session, [(name, values)] + kept)
                st.rerun()

    def saved(self) -> None:
        kept = _kept(self.session)
        if not kept:
            return
        st.subheader("Kept charts")
        for i, (title, _) in enumerate(kept):
            left, right = st.columns([8, 1], vertical_alignment="center")
            left.button(title, key=f"chart_saved_{i}", on_click=_restore, args=(i,), icon=":material/insights:",
                        width="stretch")
            right.button("", key=f"chart_forget_{i}", on_click=_forget, args=(i,), icon=":material/delete:",
                         help="Forget it")


ChartsTab().run()
