"""
chart_engine.py
===============
Any chart of any stat, from a plain-English request or picked from menus. A ChartSpec says what to draw:
which stat (or two, for a scatter), along what (matches over time, maps, operators, players, ...),
for whom (you, players, a team, everyone; several make several lines or bars), split by what, and
filtered how; build() turns it into the rows to plot. parse() reads a request into a ChartSpec:

    parse("my K/D over time vs Sacri", vocab)             # a line per player, match by match
    parse("pie chart of the operators I play", vocab)     # each operator's share of rounds
    parse("heatmap of win rate by map and side", vocab)   # map x side
    parse("scatter K/D vs KOST for every player", vocab)  # a dot per player

The Charts tab's Advanced options go further, and requests can ask for them too:
    every stat     clutches (won, lost, played, win %, by size) and a team's rounds by situation (post-plant,
                   retakes, the opening duel, man down, bouncing back, the first round)
    stats of your own  a count per match or per round, or two stats together ("kills minus deaths")
    more slices    round number, hour, day of the week, the match's or the round's result, the score before
                   the round, the opening duel, whether the defuser went down, man down
    more filters   leave maps, operators or opponents out, only wins or losses, a range of rounds, a time of
                   day, days of the week, playing with or against someone, "only matches where I got 10+ kills"
    comparisons    this week vs last week, this month vs last month, or two ranges of dates
    how it looks   sorting, how many bars, an average, goal or value line, a trend line, values on it, ...

The numbers come from the Ask engine's queries (ask_engine._aggregate), so a chart always agrees with
what Ask says. Nothing here draws: charts.py (the Charts tab) and assistant_ui.py draw the rows with Altair.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from ask_engine import (_KEY_OF, _NUM, _TAG_WORDS, METRICS, ROUND_DIMS, Metric, Query, Vocab,
                        _aggregate, _clean, _find_metrics, _match_ids, _name_rows, _number, _read_conditions, fold,
                        interpret, table_value)
from stats_db import EVENT, StatsDB, nice_day

# requests to try, on the Windows app's Charts and the browser's: the first always, the advanced ones in Advanced
EXAMPLES = ["My K/D over time", "Pie of the operators I play", "Heatmap of win rate by map and side",
            "Scatter K/D vs KOST for every player", "Rolling average of my EPS", "Win rate by map",
            "Box plot of kills by side", "Running total of my kills"]
ADVANCED_EXAMPLES = ["My K/D by round number", "Our post-plant win % by map", "My K/D when we're behind, by map",
                     "Kills minus deaths by map with my average"]
# what can be drawn, with a name for the menus
KINDS = {"line": "Line (progression)", "area": "Area", "bar": "Bar (comparison)", "hbar": "Horizontal bar",
         "stacked": "Stacked bar", "pie": "Pie / donut (share)", "scatter": "Scatter (two stats)",
         "heatmap": "Heatmap (two groupings)", "histogram": "Histogram (spread)", "box": "Box plot (spread)"}
# what a chart can go along (or split by), with a name for the menus: the first ones always, the rest in Advanced
AXES = {"match": "Match (over time)", "day": "Day", "week": "Week", "month": "Month", "map": "Map",
        "operator": "Operator", "side": "Side", "site": "Site", "match_type": "Match type",
        "stage": "Stage", "event": EVENT, "opponent": "Opponent",
        "player": "Player",
        "round": "Round number", "hour": "Hour of the day", "weekday": "Day of the week",
        "result": "Match result (won or lost)", "round_result": "Round result (won or lost)",
        "score": "Score before the round", "opening": "Opening duel (won or lost)",
        "plant": "Defuser (planted or not)", "man_down": "Man down (2+ players)"}
BASIC_AXES = list(AXES)[:13]
SPLITS = {"none": "Nothing", "who": "Who (each player or team)", "side": "Side", "map": "Map",
          "match_type": "Match type", "stage": "Stage", "event": EVENT,
          "operator": "Operator", "site": "Site", "opponent": "Opponent", "player": "Player",
          "weekday": "Day of the week", "result": "Match result (won or lost)",
          "round_result": "Round result (won or lost)", "score": "Score before the round",
          "opening": "Opening duel (won or lost)", "plant": "Defuser (planted or not)", "man_down": "Man down (2+ players)"}
BASIC_SPLITS = list(SPLITS)[:7]
NARROWS = [s for s in SPLITS if s not in ("none", "who")]  # splits that keep to some matches or rounds
WHO = {"me": "You", "players": "Players I pick", "team": "Teams I pick", "everyone": "Everyone",
       "teammates": "My teammates", "opponents": "My opponents", "my_team": "My side (we)"}
TIME_AXES = {"match", "day", "week", "month"}
# stats a chart can show (aces only exist per round, EPS only per match: build() handles both): the menus' first
# ones always, then every other stat the stats have (clutches and a team's rounds by situation) in Advanced
BASIC_METRICS = ["kd", "eps", "kills", "deaths", "assists", "kpr", "dpr", "hs", "headshots", "kost", "survival",
                 "entry", "entry_rate", "entry_kills", "entry_deaths", "clutches", "multikills", "triples", "quads",
                 "aces", "trade_kills", "traded", "plants", "defuses", "objectives", "win_rate", "wins", "losses",
                 "matches", "rounds"]
CHART_METRICS = BASIC_METRICS + [k for k in METRICS if k not in BASIC_METRICS]
COUNTS = {k for k in CHART_METRICS if METRICS[k].kind == "count"}
# the stats an "only matches where they got ..." condition can be on: those a match's own numbers have
CONDITION_METRICS = [k for k in BASIC_METRICS if METRICS[k].match_sql]
COMPARISONS = {">=": "at least", ">": "more than", "<=": "at most", "<": "less than", "=": "exactly"}
CUSTOM = "custom"  # a stat of your own: ChartSpec.formula
OPS = {"/": "÷", "-": "−", "+": "+", "*": "×"}
PER = {"total": "Total", "match": "Per match", "round": "Per round"}
COMPARE = {"none": "Nothing", "week": "This week vs last week", "month": "This month vs last month",
           "30days": "Last 30 days vs the 30 before", "year": "This year vs last year", "custom": "Dates I pick"}
SORTS = {"default": "As it comes", "high": "Highest first", "low": "Lowest first", "name": "A to Z",
         "played": "Most played first"}
REFERENCES = {"none": "No line", "average": "The average", "goal": "My goal for this stat", "value": "A value I type"}
SCHEMES = {"tableau10": "Standard", "category10": "Bright", "set2": "Soft", "dark2": "Deep", "paired": "Pairs"}
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
# the values of a slice that has a few, in the order they're shown
VALUES = {"result": ["Won", "Lost"], "round_result": ["Won", "Lost"], "score": ["Behind", "Level", "Ahead"],
          "opening": ["Won", "Lost"], "plant": ["Planted", "Not planted"], "man_down": ["Went 2+ down", "Never 2+ down"],
          "weekday": list(_DAYS)}
# what an advanced filter can keep to or leave out: [dim, op, values]
FILTERS = {"map": ("not in",), "operator": ("not in",), "opponent": ("not in",), "site": ("in", "not in"),
           "round": ("between",), "hour": ("in",), "weekday": ("in",), "round_result": ("in",), "score": ("in",),
           "opening": ("in",), "plant": ("in",), "man_down": ("in",), "teammate": ("with",), "against": ("with",)}
_STAMP = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")

_KIND_WORDS = [  # the first that matches decides the kind
    ("heatmap", r"\b(heat ?maps?|grid|matrix)\b"),
    ("scatter", r"\b(scatter|correlat\w*|relationship|plotted against|against each other)\b"),
    ("pie", r"\b(pie|donut|doughnut|share|shares|proportion|percentage of|split of|makeup)\b"),
    ("histogram", r"\b(histogram|distribution|spread|how often (do|did) i get)\b"),
    ("box", r"\b(box ?plots?|box and whisker|range of)\b"),
    ("stacked", r"\b(stacked)\b"),
    ("hbar", r"\b(horizontal)\b"),
    ("area", r"\b(area)\b"),
    ("line", r"\b(line|over time|trend|trends|progress\w*|improv\w*|history|timeline|each match|every match|"
             r"match by match|per match|per game|per day|per week|per month|daily|weekly|monthly|lately|form|"
             r"rolling|moving average|running)\b"),
    ("bar", r"\b(bars?|column|columns|compare|comparison|versus|vs|ranking|rank|by map|by operator|by player|"
            r"per map|per operator|per player|each map|each operator|each player|best|worst|top)\b"),
]
_CHART_WORDS = (r"\b(show me|show|draw|plot|graph|chart|visuali[sz]e|visual|make|create|give me|generate|display|"
                r"a|an|the|of|please|heat ?maps?|scatter( ?plot)?|pie|donut|doughnut|histogram|box ?plots?|"
                r"stacked|horizontal|line|bars?|area|column)\b")
_AXIS_WORDS = {
    "round": r"\b(round numbers?|(by|and|per|each) round|round by round|which rounds?)\b(?! result)",
    "hour": r"\b(by|and|per|each|every) hour\b|\b(time|hour) of (the )?day\b|\bwhat time\b",
    "weekday": r"\bdays? of (the )?week\b|\b(by|and|per|each) weekday\b",
    "result": r"\b(wins? (and|vs|or) loss(es)?|won (and|vs|or) lost) (matches|games)\b|\b(by|and) (match )?result\b",
    "round_result": r"\b(won (and|vs|or) lost|wins? (and|vs|or) loss(es)?) rounds\b|\b(by|and) round result\b",
    "score": r"\b(ahead (and|vs|or) behind|behind (and|vs|or) ahead|(by|and) (the )?score)\b",
    "opening": r"\b(by|and) (the )?opening( duel)?\b",
    "plant": r"\b(planted (and|vs|or) not( planted)?|(by|and) (the )?(plant|defuser))\b",
    "man_down": r"\b(by|and) man[ -]?down\b",
    "operator": r"\b(operators?|ops?|characters?)\b", "site": r"\b(sites?|bomb ?sites?)\b",
    "map": r"\b(maps?)\b", "side": r"\b(sides?|attack (and|vs|or) defen[cs]e)\b",
    "match_type": r"\b(match ?types?|playlists?|ranked (and|vs|or) unranked|modes?)\b",
    "stage": r"\b((by|per|each|every|and) stage|stages)\b",
    "event": r"\b(by|per|each|every|and) (league|tournament|competition|event)s?\b",
    "opponent": r"\b(by opponent|per opponent|each opponent|every opponent|which opponents?|opponent teams?|"
                r"against each (team|opponent))\b",
    "player": r"\b(players?|teammates?|everyone|each player|who)\b",
    "month": r"\b(months?|monthly)\b", "week": r"\b(weeks?|weekly)\b", "day": r"\b(days?|daily|nights?|nightly|sessions?|evenings?)\b",
}
_ROLLING = r"\b(rolling|moving|running) (average|avg|mean)(?: (?:of|over) (\d+))?|\b(?:last|over) (\d+) (?:matches|games) average\b"


@dataclass
class ChartSpec:
    kind: str = "line"
    metric: str = "kd"                # a stat (CHART_METRICS), or CUSTOM: formula
    metric2: str | None = None        # the scatter's second stat
    x: str = "match"                  # what it goes along (AXES)
    split: str = "none"               # lines or bars by (SPLITS)
    who: str = "me"                   # me, players, team, everyone, teammates, opponents, my_team
    players: list[str] = field(default_factory=list)  # player keys (who == "players": one series each)
    teams: list[str] = field(default_factory=list)    # team names (who == "team": one series each)
    maps: list[str] = field(default_factory=list)
    operators: list[str] = field(default_factory=list)
    opponents: list[str] = field(default_factory=list)  # only matches against these teams
    side: str | None = None
    match_type: str | None = None
    stage: str | None = None
    events: list[str] = field(default_factory=list)  # only matches for these leagues and tournaments
    since: str | None = None
    until: str | None = None
    last_matches: int | None = None
    rolling: int = 0                  # a moving average over this many points (lines only)
    cumulative: bool = False          # a running total (counts over time)
    limit: int = 15                   # most bars or slices (the rest are left out)
    notes: list[str] = field(default_factory=list)
    # ---- Advanced
    per: str = "total"                # a count as it is, or per match or per round (PER)
    formula: list[str] | None = None  # a stat of your own (metric == CUSTOM): [stat, op, stat], op one of OPS
    name: str = ""                    # what to call it
    first_matches: int | None = None
    won: int | None = None            # only matches won (1) or lost (0)
    filters: list[list[Any]] = field(default_factory=list)     # [dim, op, values] (FILTERS)
    conditions: list[list[Any]] = field(default_factory=list)  # [stat, op, value]: each player's matches where...
    min_sample: int = 0               # leave out bars, slices and dots with fewer matches (rounds, per round)
    split_limit: int = 8              # most lines or bars a split makes
    compare: str = "none"             # periods side by side (COMPARE), a series each
    periods: list[list[Any]] = field(default_factory=list)  # [label, since, until] when compare == "custom"
    sort: str = "default"             # the bars' order (SORTS)
    reference: str = "none"           # a line across it (REFERENCES)
    reference_value: float | None = None
    trend: bool = False               # a trend line
    labels: bool = False              # the values on the bars and points
    zero: bool = True                 # the stat's axis starts at zero
    normalize: bool = False           # stacked bars as shares of each bar
    scheme: str = "tableau10"         # the series' colors (SCHEMES)

    def title(self, vocab: Vocab) -> str:
        stat = stat_of(self).metric.label
        if self.kind == "scatter" and self.metric2:
            stat = f"{stat} vs {METRICS[self.metric2].label}"
        whose = ", ".join(_series_names(self, vocab))
        along = AXES[self.x].split(" (")[0].lower()
        prefix = "Running total of " if self.cumulative else ""
        text = f"{prefix}{stat} by {along}" + (f" and {self.split.replace('_', ' ')}" if self.kind == "heatmap" else "")
        bits = []
        if self.opponents:
            bits.append("against " + ", ".join(self.opponents))
        if self.maps:
            bits.append("on " + ", ".join(self.maps))
        if self.operators:
            bits.append("as " + ", ".join(self.operators))
        if self.side:
            bits.append(f"on {self.side}")
        if self.match_type:
            bits.append(f"in {self.match_type}")
        if self.stage:
            bits.append(self.stage)
        if self.events:
            bits.append("in " + ", ".join(self.events))
        if self.won is not None:
            bits.append("in wins" if self.won else "in losses")
        bits += [_filter_text(f, vocab) for f in self.filters if filter_ok(f)]
        bits += [f"matches with {COMPARISONS[op]} {value:g} {METRICS[key].phrase}" for key, op, value in self.conditions
                 if condition_ok([key, op, value])]
        if self.last_matches:
            bits.append(f"last {self.last_matches} matches")
        elif self.first_matches:
            bits.append(f"first {self.first_matches} matches")
        if self.since or self.until:
            bits.append(" to ".join(nice_day(d) for d in (self.since, self.until) if d))
        if self.compare != "none":
            bits.append(" vs ".join(label for label, _, _ in periods_of(self)))
        if self.rolling > 1:
            bits.append(f"{self.rolling}-match average")
        text += f" ({', '.join(b for b in bits if b)})" if any(bits) else ""
        return f"{text} · {whose}" if whose else text


@dataclass
class Chart:
    """What to draw: rows of {x, y, series} (and y2 for a scatter, x2 for a heatmap), and how."""
    spec: ChartSpec
    title: str
    rows: list[dict[str, Any]]
    x_label: str
    y_label: str
    y2_label: str = ""
    series_label: str = ""
    y_format: str = ""                # a d3 format for the stat's numbers
    notes: list[str] = field(default_factory=list)
    references: list[dict[str, Any]] = field(default_factory=list)  # lines across it: {y, label, series}

    @property
    def ok(self) -> bool:
        return bool(self.rows)

    def table(self) -> list[dict[str, Any]]:
        """The rows with readable column names, for a table or a CSV."""
        names = {"x": self.x_label, "y": self.y_label, "y2": self.y2_label, "series": self.series_label or "Series",
                 "x2": self.series_label or "Group"}
        return [{names[k]: v for k, v in r.items() if k in names and (k != "series" or self.series_label)}
                for r in self.rows]


_FORMATS = {"ratio": ".2f", "pct": ".0f", "count": "d", "eps": "d", "signed": "+d"}


# ------------------------------------------------------------------ the stat --

@dataclass(frozen=True)
class Stat:
    """What a chart's numbers are: one of METRICS, or one made of two (kills per match, kills minus deaths)."""
    metric: Metric           # its name and kind; match_sql/round_sql say whether it can be had per match/round
    parts: tuple[str, ...]   # the METRICS it's worked out from
    op: str | None = None

    @property
    def key(self) -> str:
        return self.metric.key

    def of(self, row: dict[str, Any]) -> float | None:
        values = [row.get(k) for k in self.parts]
        if any(v is None for v in values):
            return None
        if self.op is None:
            return values[0]
        a, b = values
        if self.op == "/":
            return a / b if b else None
        return a + b if self.op == "+" else a - b if self.op == "-" else a * b


def _one_of(value: Any, options: Any) -> bool:
    """Whether a saved value is one of these (a list or a number never is, and never breaks the check)."""
    return isinstance(value, str) and value in options


def formula_ok(formula: Any) -> bool:
    return (isinstance(formula, (list, tuple)) and len(formula) == 3 and _one_of(formula[1], OPS)
            and all(_one_of(k, CHART_METRICS) for k in (formula[0], formula[2])))


def stat_of(spec: ChartSpec) -> Stat:
    """The stat a spec charts."""
    if spec.metric == CUSTOM and formula_ok(spec.formula):
        a, op, b = spec.formula
        ma, mb = METRICS[a], METRICS[b]
        label = (spec.name or "").strip()[:60] or f"{ma.label} {OPS[op]} {mb.label}"
        kind = ma.kind if op in "+-" and ma.kind == mb.kind else "ratio"
        both = lambda x, y: "" if x is not None and y is not None else None  # noqa: E731
        return Stat(Metric(CUSTOM, label, label, both(ma.match_sql, mb.match_sql), both(ma.round_sql, mb.round_sql),
                           "signed" if kind == "count" and op == "-" else kind, ma.higher_is_better), (a, b), op)
    key = spec.metric if spec.metric in METRICS else "kd"
    m = METRICS[key]
    if spec.per in ("match", "round") and key in COUNTS and key not in ("matches", "rounds"):
        label = f"{m.label} per {spec.per}"
        return Stat(Metric(f"{key}_per_{spec.per}", label, f"{m.phrase} per {spec.per}", m.match_sql, m.round_sql,
                           "ratio", m.higher_is_better), (key, "matches" if spec.per == "match" else "rounds"), "/")
    return Stat(m, (key,))


def _series_names(spec: ChartSpec, vocab: Vocab) -> list[str]:
    if spec.who == "players":
        return [vocab.players.get(p, p) for p in spec.players]
    if spec.who == "team":
        return list(spec.teams)
    if spec.who == "me":
        return [vocab.players.get(vocab.me, "You")] if vocab.me else []
    return [{"everyone": "Everyone", "teammates": "Your teammates", "opponents": "Your opponents",
             "my_team": "Your team"}.get(spec.who, spec.who)]


# ------------------------------------------------------------- what's valid --

def filter_ok(f: Any) -> bool:
    """An advanced filter this version can apply: [dim, op, values]."""
    if not (isinstance(f, (list, tuple)) and len(f) == 3 and _one_of(f[0], FILTERS) and _one_of(f[1], FILTERS[f[0]])
            and isinstance(f[2], (list, tuple)) and 0 < len(f[2]) <= 200):
        return False
    if f[1] == "between":
        return len(f[2]) == 2 and all(type(v) is int and 0 <= v <= 100 for v in f[2])
    return all(isinstance(v, str) and len(v) <= 200 for v in f[2])


def condition_ok(c: Any) -> bool:
    """An "only matches where they got ..." condition: [stat, op, value]."""
    return (isinstance(c, (list, tuple)) and len(c) == 3 and _one_of(c[0], CONDITION_METRICS) and _one_of(c[1], COMPARISONS)
            and isinstance(c[2], (int, float)) and not isinstance(c[2], bool) and abs(c[2]) <= 100_000)


def valid(spec: ChartSpec) -> bool:
    """Whether a saved spec's Advanced settings are ones this version can draw (boards.clean_spec checks the rest)."""
    whole = lambda v, most=100_000: type(v) is int and 0 <= v <= most  # noqa: E731
    number = lambda v: v is None or (isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) <= 1e6)  # noqa: E731
    stamp = lambda v: v is None or (isinstance(v, str) and bool(_STAMP.fullmatch(v)))  # noqa: E731
    return ((_one_of(spec.metric, CHART_METRICS) or (spec.metric == CUSTOM and formula_ok(spec.formula)))
            and (spec.formula is None or formula_ok(spec.formula))
            and _one_of(spec.per, PER) and isinstance(spec.name, str) and len(spec.name) <= 60
            and (spec.first_matches is None or whole(spec.first_matches)) and spec.won in (None, 0, 1)
            and not isinstance(spec.won, bool)
            and isinstance(spec.filters, list) and len(spec.filters) <= 30 and all(map(filter_ok, spec.filters))
            and isinstance(spec.conditions, list) and len(spec.conditions) <= 10 and all(map(condition_ok, spec.conditions))
            and whole(spec.min_sample) and whole(spec.split_limit, 30) and _one_of(spec.compare, COMPARE)
            and isinstance(spec.periods, list) and len(spec.periods) <= 4
            and all(isinstance(p, (list, tuple)) and len(p) == 3 and isinstance(p[0], str) and len(p[0]) <= 40
                    and stamp(p[1]) and stamp(p[2]) for p in spec.periods)
            and _one_of(spec.sort, SORTS) and _one_of(spec.reference, REFERENCES) and number(spec.reference_value)
            and all(isinstance(v, bool) for v in (spec.trend, spec.labels, spec.zero, spec.normalize))
            and _one_of(spec.scheme, SCHEMES))


def _filter_text(f: list[Any], vocab: Vocab) -> str:
    dim, op, values = f
    names = [vocab.players.get(v, v) for v in values] if dim in ("teammate", "against") else [str(v) for v in values]
    listed = ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")
    if dim == "round":
        return f"round {values[0]}" if values[0] == values[1] else f"rounds {values[0]}–{values[1]}"
    if op == "not in":
        return {"map": "not on ", "operator": "not as ", "opponent": "not against ", "site": "not at "}[dim] + listed
    return {"teammate": f"with {listed}", "against": f"against {listed}", "site": f"at {listed}",
            "hour": f"from {listed}", "weekday": f"on {listed}", "round_result": f"rounds {listed.lower()}",
            "score": f"when {listed.lower()}", "opening": f"opening duel {listed.lower()}",
            "plant": f"defuser {listed.lower()}", "man_down": listed.lower()}[dim]


# ------------------------------------------------------------------ parsing --

_STOP = (r"(?=\s+(?:in|over|for|by|during|since|from|per|vs|versus|when|this|last|on attack|on defen[cs]e|as a|"
         r"and only|with a|with the|with my|sorted|starting)\b|\s*[,.;?!]|$)")
_LEAVE_OUT = re.compile(r"\b(?:without|except(?: for)?|excluding|exclude|apart from|other than|leaving out|"
                        r"leave out|but not|not on|not as|not against)\s+(.+?)" + _STOP, re.I)
_WITH_PLAYER = re.compile(r"\b(?:when (?:i'?m |i am |we'?re |we are )?playing with|when i play with|playing with|"
                          r"play with|alongside|teamed with|teaming with|duo(?:ing)? with|on a team with)\s+(.+?)" + _STOP,
                          re.I)
_AGAINST_PLAYER = re.compile(r"\b(?:when (?:i'?m |i am |we'?re |we are )?(?:playing )?against|"
                             r"when (?:we|i) (?:play|face|faced|played))\s+(.+?)" + _STOP, re.I)
# a team's round situations: the stat ("post-plant win %"), or, with another stat asked for, a filter ("my K/D
# after we plant"): (stat, its wording, the filters and side that keep to those rounds)
_SITUATIONS = [
    ("after_opening_won", r"\b(?:after|when) (?:we |i )?(?:win|won|winning|get|got|getting|take|took|taking) "
                          r"(?:the |an |our )?(?:opening(?: duel| kill| pick)?|first (?:kill|blood|pick|duel))\b",
     [["opening", "in", ["Won"]]], None),
    ("after_opening_lost", r"\b(?:after|when) (?:we |i )?(?:lose|lost|losing|give|gave|giving) (?:up )?(?:the |an |our )?"
                           r"(?:opening(?: duel| kill| pick)?|first (?:kill|blood|pick|death|duel))\b",
     [["opening", "in", ["Lost"]]], None),
    ("openings_won", r"\b(?:team |our )?openings? (?:won|win rate|win %|win percent\w*)\b|"
                     r"\bhow often (?:do |did )?we win the opening\b", [], None),
    ("first_won_map", r"\bafter (?:we |i )?(?:win|won|winning|take|took|taking) (?:the )?(?:first|1st) round\b", [], None),
    ("first_lost_map", r"\bafter (?:we |i )?(?:lose|lost|losing|drop|dropped|dropping) (?:the )?(?:first|1st) round\b",
     [], None),
    ("post_plant", r"\bpost[ -]?plants?\b|\b(?:after|when|once) (?:we |i )?plant(?:ed|ing)?\b(?: the defuser)?",
     [["plant", "in", ["Planted"]]], "attack"),
    ("retakes", r"\bretak(?:e|es|ing)\b|\b(?:after|when|once) (?:they|the enemy|the other team) plant(?:ed|s)?\b",
     [["plant", "in", ["Planted"]]], "defense"),
    ("plants_stopped", r"\b(?:stop|stopped|stopping|deny|denied|denying) (?:the |their )?plants?\b", [], None),
    ("plant_rate", r"\bplant (?:rate|%|percent\w*)\b|\bhow often (?:do |did )?(?:we|i) plant\b", [], None),
    ("back_to_even", r"\bback to even\b", [], None),
    ("man_down_wins", r"\bman[ -]?down\b|\b(?:2|two)\+? (?:players? )?down\b", [["man_down", "in", ["Went 2+ down"]]], None),
    ("after_loss", r"\bbounc(?:e|es|ed|ing) back\b|\bafter (?:a lost|losing a|we lose a|we lost a) round\b", [], None),
    ("after_win", r"\bafter (?:a won|winning a|we win a|we won a) round\b", [], None),
    ("first_round", r"\b(?:the |our )?(?:first|1st) rounds?\b(?! of\b)", [["round", "between", [1, 1]]], None),
]
_SCORE = re.compile(r"\b(?:when|while) (?:we|i)(?:'re| are| were|'m| am| was)? (behind|trailing|losing|ahead|leading|"
                    r"winning|tied|level|even)\b(?: on (?:the )?(?:score(?:board)?|rounds))?", re.I)
_ROUND_RESULT = re.compile(r"\bin (?:the )?rounds (?:we|i) (won|lost)\b|\bin (won|lost) rounds\b", re.I)
_ROUND_RANGE = re.compile(rf"\brounds? (\d+) ?(?:-|–|to|through|thru|and) ?(\d+)\b|\b(?:the )?(?:first|opening) {_NUM} "
                          r"rounds\b|\b(?:in|on|during) round (\d+)\b", re.I)
_HOURS = [(re.compile(r"\blate (?:at )?night\b|\blate[- ]night\b", re.I), [22, 23, 0, 1, 2, 3]),
          (re.compile(r"\bat night\b|\bnight ?time\b", re.I), [20, 21, 22, 23, 0, 1, 2, 3]),
          (re.compile(r"\bin the mornings?\b|\bmornings\b", re.I), list(range(5, 12))),
          (re.compile(r"\bin the afternoons?\b|\bafternoons\b", re.I), list(range(12, 17))),
          (re.compile(r"\bin the evenings?\b", re.I), list(range(17, 22)))]
_CLOCK = re.compile(r"\b(after|before) (\d{1,2}) ?(pm|am|o'?clock)\b", re.I)
_WEEKDAYS = re.compile(r"\bon (?:(?:mon|tues|wednes|thurs|fri|satur|sun)days?(?:,? (?:and |or )?)?)+|"
                       r"\b(?:on|at|over) (?:the )?weekends?\b|\bon weekdays\b|\bduring the week\b", re.I)
_TREND = re.compile(r"\b(?:with )?(?:a |the )?trend ?lines?\b|\bline of best fit\b|\bregression\b", re.I)
_AVERAGE_LINE = re.compile(r"\b(?:with|and|plus|show(?:ing)?|against|vs) (?:my |the |an |our )?average(?: line)?\b|"
                           r"\baverage line\b", re.I)
_GOAL_LINE = re.compile(r"\b(?:with|and|plus|show(?:ing)?|against|vs) (?:my |the |our )?goal(?: line)?\b|\bgoal line\b",
                        re.I)
_VALUE_LINE = re.compile(r"\b(?:a )?(?:line|goal|target|mark) (?:at|of) (\d+(?:\.\d+)?)\b", re.I)
_LABELS = re.compile(r"\b(?:show(?:ing)?|with|and|plus) (?:the )?(?:values|numbers)\b|\blabel(?:s|led)\b", re.I)
_NORMALIZE = re.compile(r"\b(?:as|in) (?:a )?(?:percent(?:age)?s?|%)(?: of (?:the |each )?(?:total|bar))?\b|"
                        r"\bnormali[sz]ed?\b|\b100 ?% stacked\b", re.I)
_SORT = [(re.compile(r"\b(?:sorted )?(?:a to z|alphabetical(?:ly)?)\b", re.I), "name"),
         (re.compile(r"\b(?:highest|best|biggest) first\b", re.I), "high"),
         (re.compile(r"\b(?:lowest|worst|smallest) first\b", re.I), "low"),
         (re.compile(r"\bmost played first\b", re.I), "played")]
_ZOOM = re.compile(r"\b(?:zoom(?:ed)? in|not (?:starting |start )?(?:at|from) zero|don'?t start at zero)\b", re.I)
_FORMULA_OPS = {"divided by": "/", "/": "/", "÷": "/", "minus": "-", "-": "-", "−": "-", "take away": "-",
                "plus": "+", "+": "+", "times": "*", "multiplied by": "*", "×": "*"}


def _take(pattern: re.Pattern, request: str) -> tuple[str, re.Match | None]:
    """The request without the first thing `pattern` matches, and that match."""
    m = pattern.search(request)
    return (request[:m.start()] + " " + request[m.end():], m) if m else (request, None)


def _names(clause: str, vocab: Vocab, kinds: set[str]) -> list[tuple[str, str]]:
    return [(e.kind, e.value) for e in vocab.find(clause)[0] if e.kind in kinds]


def _read_more(request: str, vocab: Vocab) -> tuple[str, dict[str, Any]]:
    """What a request asks of the Advanced options, and the request without those words (so the Ask engine
    doesn't read "without Bank" as on Bank, or "rounds 1-3" as rounds played)."""
    more: dict[str, Any] = {"filters": []}
    for pattern, kinds, dim in ((_LEAVE_OUT, {"map", "operator", "opponent"}, None),
                                (_WITH_PLAYER, {"player"}, "teammate"), (_AGAINST_PLAYER, {"player"}, "against")):
        while (m := pattern.search(request)) and (found := _names(m.group(1), vocab, kinds)):
            if dim is None:
                for kind in ("map", "operator", "opponent"):
                    values = [v for k, v in found if k == kind]
                    if values:
                        more["filters"].append([kind, "not in", values])
            else:
                more["filters"].append([dim, "with", [v for _, v in found]])
            request = request[:m.start()] + " " + request[m.end():]
    for key, wording, filters, side in _SITUATIONS:
        request, m = _take(re.compile(wording, re.I), request)
        if m:
            more["situation"] = (key, filters, side)
            break
    request, m = _take(_SCORE, request)
    if m:
        word = m.group(1).lower()
        state = ("Behind" if word in ("behind", "trailing", "losing") else
                 "Ahead" if word in ("ahead", "leading", "winning") else "Level")
        more["filters"].append(["score", "in", [state]])
    request, m = _take(_ROUND_RESULT, request)
    if m:
        more["filters"].append(["round_result", "in", ["Won" if (m.group(1) or m.group(2)).lower() == "won" else "Lost"]])
    request, m = _take(_ROUND_RANGE, request)
    if m:
        if m.group(1):
            first, last = sorted((min(int(m.group(1)), 100), min(int(m.group(2)), 100)))
        elif m.group(3):
            first, last = 1, max(1, min(_number(m.group(3).lower()), 100))
        else:
            first = last = min(int(m.group(4)), 100)
        more["filters"].append(["round", "between", [first, last]])
    hours = None
    for pattern, wanted in _HOURS:
        request, m = _take(pattern, request)
        if m:
            hours = wanted
            break
    request, m = _take(_CLOCK, request)
    if m:
        hour = int(m.group(2)) % 12 + (12 if m.group(3).lower() == "pm" else 0)
        hours = list(range(hour, 24)) if m.group(1).lower() == "after" else list(range(0, hour))
    if hours:
        more["filters"].append(["hour", "in", [f"{h:02d}:00" for h in hours]])
    request, m = _take(_WEEKDAYS, request)
    if m:
        said = fold(m.group(0))
        days = (["Saturday", "Sunday"] if "weekend" in said else list(_DAYS[:5]) if "week" in said else
                [d for d in _DAYS if fold(d)[:3] in said])
        more["filters"].append(["weekday", "in", days])
    request, m = _take(_TREND, request)
    more["trend"] = bool(m)
    for pattern, reference in ((_AVERAGE_LINE, "average"), (_GOAL_LINE, "goal")):
        request, m = _take(pattern, request)
        if m:
            more["reference"] = reference
    request, m = _take(_VALUE_LINE, request)
    if m:
        more["reference"], more["reference_value"] = "value", float(m.group(1))
    request, m = _take(_LABELS, request)
    more["labels"] = bool(m)
    request, m = _take(_NORMALIZE, request)
    more["normalize"] = bool(m)
    for pattern, order in _SORT:
        request, m = _take(pattern, request)
        if m:
            more["sort"] = order
    request, m = _take(_ZOOM, request)
    more["zoom"] = bool(m)
    # a stat of your own: "kills minus deaths", "headshots divided by kills"
    text = _clean(request, vocab.find(request)[0])
    phrases = "|".join(re.escape(p) for p in sorted(_KEY_OF, key=len, reverse=True))
    ops = "|".join(re.escape(o) for o in sorted(_FORMULA_OPS, key=len, reverse=True))
    if m := re.search(rf"\b({phrases})\s*({ops})\s*({phrases})\b", text):
        count = lambda phrase: "headshots" if phrase in ("headshots", "headshot", "head shots") else _KEY_OF[phrase]  # noqa: E731
        a, b = count(m.group(1)), count(m.group(3))
        if a in CHART_METRICS and b in CHART_METRICS:
            more["formula"] = [a, _FORMULA_OPS[m.group(2)], b]
    text = fold(request)
    if re.search(r"\bper (match|game)\b", text) and re.search(r"\bby (?!(match|game|day|week|month)\b)\w", text):
        request = re.sub(r"\bper (match|game)\b", " ", request, flags=re.I)
        more["per"] = "match"
    elif re.search(r"\b(average|avg|mean)\b", text) and not re.search(_ROLLING, text) or \
            re.search(r"\b(per|each) (match|game)\b", text):
        more["per"] = "match"
    elif re.search(r"\b(per|each) round\b", text):
        more["per"] = "round"
    return request, more


def parse(request: str, vocab: Vocab, now: datetime | None = None) -> ChartSpec:
    """A chart request in plain English, read into a ChartSpec (always something drawable)."""
    rest, more = _read_more(request, vocab)
    spec = _parse(rest, vocab, now)
    spec.filters += more["filters"]
    spec.trend, spec.labels = more["trend"], more["labels"]
    spec.normalize = more["normalize"] and spec.kind == "stacked"
    spec.zero = not more["zoom"]
    spec.sort = more.get("sort", spec.sort)
    if "reference" in more:
        spec.reference, spec.reference_value = more["reference"], more.get("reference_value")
    asked = [m for m in _find_metrics(_clean(rest, vocab.find(rest)[0])) if m not in ("win_rate", "wins", "losses")]
    if "situation" in more:
        key, filters, side = more["situation"]
        if (asked or spec.kind == "pie") and filters:  # "my K/D after we plant": those rounds
            spec.filters += [list(f) for f in filters]
            spec.side = side or spec.side
        elif asked or spec.kind == "pie":
            spec.notes.append(f"{METRICS[key].label} is a stat of its own: ask for it without "
                              f"{METRICS[spec.metric].label} to chart it.")
        else:  # "our post-plant win % by map": the situation's own stat
            spec.metric, spec.per = key, "total"
    if more.get("formula") and spec.kind not in ("pie", "scatter"):
        spec.metric, spec.formula = CUSTOM, more["formula"]
    elif more.get("per") and spec.metric in COUNTS and spec.metric not in ("matches", "rounds") and \
            not (spec.kind in ("line", "area") and spec.x == "match" and more["per"] == "match") and \
            spec.kind not in ("pie", "histogram", "box"):
        spec.per = more["per"]
    return spec


def _parse(request: str, vocab: Vocab, now: datetime | None = None) -> ChartSpec:
    text = fold(request)
    kind = next((k for k, pattern in _KIND_WORDS if re.search(pattern, text)), None)
    # what Ask reads from it, without the chart words (Ask takes "graph" to mean "over time")
    q = interpret(re.sub(_CHART_WORDS, " ", request, flags=re.I), vocab, now)
    spec = ChartSpec(notes=list(q.notes))
    spec.maps, spec.operators, spec.side, spec.match_type = q.maps, q.operators, q.side, q.match_type or q.tag
    spec.opponents, spec.stage, spec.events = q.opponents, q.stage, q.events
    spec.since, spec.until, spec.last_matches = q.since, q.until, q.last_matches
    spec.first_matches, spec.won = q.first_matches, q.won
    spec.conditions = [[k, op, v] for k, op, v in q.conditions if condition_ok([k, op, v])]
    asked = Query()  # only a minimum it asks for ("at least 3 matches"), not Ask's own for a ranking
    _read_conditions(_clean(request, vocab.find(request)[0]), asked)
    spec.min_sample = asked.min_matches or asked.min_rounds or 0
    if len(q.periods) >= 2:  # "this week vs last week": a series each
        spec.compare, spec.periods = "custom", [[label[:40], since, until] for label, since, until in q.periods[:4]]
    metrics = [m for m in q.metrics if m in CHART_METRICS]
    grouped = re.sub(r"\bon (attack|defen[cs]e)\b|" + _TAG_WORDS["Game day"], "", text)  # "game days" aren't days
    axes = [a for a, pattern in _AXIS_WORDS.items() if re.search(pattern, grouped)]
    if "hour" in axes or "weekday" in axes:
        axes = [a for a in axes if a not in ("day", "week")]

    # whose: every player and team named is a series of its own; "me" too when mentioned with them
    names = list(dict.fromkeys(q.players))
    if q.who == "team" and q.teams:
        spec.who, spec.teams = "team", list(q.teams)
    elif names and (len(names) > 1 or names != [vocab.me]):
        spec.who, spec.players = "players", names
    elif q.who in ("everyone", "teammates", "opponents", "my_team"):
        spec.who = q.who
    elif spec.who == "me" and re.search(r"\bteam\b", text) and not q.teams:
        spec.who = "my_team"
    if "player" in axes and spec.who == "me":
        spec.who = "everyone"  # your side's players, you among them, when it says "my team"

    if kind == "scatter":
        spec.kind = "scatter"
        spec.metric, spec.metric2 = (metrics + ["kd", "kost"])[:2] if len(metrics) != 1 else (metrics[0], "win_rate")
        if spec.metric2 == spec.metric:
            spec.metric2 = "kost" if spec.metric != "kost" else "kd"
        spec.x = next((a for a in axes if a in ("player", "operator", "map")), "player")
        if spec.x == "player" and spec.who == "me":
            spec.who = "everyone"
        return spec
    spec.metric = metrics[0] if metrics else ("rounds" if kind == "pie" else "kd")
    if kind == "heatmap":
        spec.kind = "heatmap"
        said = lambda a: re.search(_AXIS_WORDS[a], grouped).start()  # noqa: E731  (in the order they're said)
        two = sorted((a for a in axes if a not in TIME_AXES and a != "player"), key=said) + ["map", "side"]
        two = list(dict.fromkeys(two))
        spec.x, spec.split = two[0], next(a for a in two[1:] if a in SPLITS)
        if not metrics:
            spec.metric = "win_rate"
        return spec
    time_axis = next((a for a in ("day", "week", "month") if a in axes), None)
    group_axis = next((a for a in ("round", "hour", "weekday", "result", "round_result", "score", "opening", "plant",
                                   "man_down", "operator", "site", "map", "match_type", "stage", "event", "side",
                                   "opponent", "player") if a in axes), None)
    if q.group in AXES and q.group not in ("match",) and not group_axis and not time_axis:
        group_axis = q.group if q.group not in TIME_AXES else None
        time_axis = q.group if q.group in TIME_AXES else None
    if not _find_metrics(text) and group_axis in ("operator", "map", "site") and \
            re.search(r"\b(i|we|they|he|she|you) (play|use|pick|main|run)\b|\b(played|picked|used)\b", text):
        spec.metric = "rounds" if group_axis != "map" else "matches"
    if kind in ("histogram", "box"):
        spec.kind, spec.x = kind, "match"
        if kind == "box" and group_axis:
            spec.split = group_axis if group_axis in SPLITS else "none"
        if spec.metric in ("win_rate", "matches", "rounds", "wins", "losses"):
            spec.metric = "kills"
    elif kind == "pie":
        spec.kind, spec.x = "pie", group_axis or "operator"
        if spec.metric not in COUNTS:
            spec.metric = "rounds"
            spec.notes.append("A pie shows shares of a total, so this is each one's share of rounds played.")
    elif kind in ("line", "area") or (kind is None and (time_axis or q.kind == "trend" and
                                                        group_axis not in ("round", "hour", "weekday"))):
        # along time, or along a slice that has an order ("my K/D by round number as a line")
        spec.kind = kind or "line"
        spec.x = time_axis or (group_axis if kind and group_axis in ("round", "hour", "weekday") else "match")
        if group_axis in NARROWS and group_axis not in (spec.x, "player"):  # players named are each a line
            spec.split = group_axis
    elif kind is None and not group_axis:  # "graph my kills": how it's going, match by match
        spec.kind, spec.x = "line", "match"
    else:
        spec.kind = kind if kind in ("bar", "hbar", "stacked") else "bar"
        spec.x = group_axis or time_axis or ("player" if len(spec.players) + len(spec.teams) > 1 else "map")
        if spec.kind == "stacked":
            spec.split = next((a for a in axes if a in SPLITS and a not in (spec.x, "player")),
                              "side" if spec.x != "side" else "map")
    if spec.x == "player" and spec.who == "me":
        spec.who = "everyone"
    if (m := re.search(_ROLLING, text)) and spec.kind in ("line", "area"):
        spec.rolling = int(m.group(3) or m.group(4) or 5)
    if re.search(r"\b(running total|cumulative|total so far|add(ed)? up)\b", text) and spec.kind in ("line", "area"):
        spec.cumulative = spec.metric in COUNTS
    if (m := re.search(r"\b(?:top|best|worst|first) (\d+)\b(?! (?:matches|games|rounds)\b)", text)):
        spec.limit = max(1, min(50, int(m.group(1))))
    if len(spec.players) + len(spec.teams) > 1 and spec.split == "none" and spec.x != "player":
        spec.split = "who"
    elif spec.split == "none" and spec.kind in ("line", "area", "bar", "hbar"):
        spec.split = "who" if len(spec.players) + len(spec.teams) > 1 else "none"
    return spec


# ----------------------------------------------------------------- building --

def _query(spec: ChartSpec, who: str, players: list[str], team: str | None) -> Query:
    return Query(kind="rank", who=who, players=players, team=team, teams=[team] if team else [], maps=spec.maps,
                 operators=spec.operators, opponents=spec.opponents, side=spec.side, match_type=spec.match_type,
                 stage=spec.stage, events=spec.events, since=spec.since, until=spec.until,
                 last_matches=spec.last_matches, first_matches=None if spec.last_matches else spec.first_matches,
                 won=spec.won, filters=[tuple(f) for f in spec.filters if filter_ok(f)],
                 each_conditions=[tuple(c) for c in spec.conditions if condition_ok(c)])


def periods_of(spec: ChartSpec, now: datetime | None = None) -> list[tuple[str, str, str | None]]:
    """The periods a chart compares, oldest first: (label, since, until)."""
    day = (now or datetime.now()).replace(hour=0, minute=0, second=0, microsecond=0)
    stamp = lambda d: d.strftime("%Y-%m-%d %H:%M:%S")  # noqa: E731
    if spec.compare == "week":
        start = day - timedelta(days=day.weekday())
        return [("Last week", stamp(start - timedelta(days=7)), stamp(start)), ("This week", stamp(start), None)]
    if spec.compare == "month":
        start = day.replace(day=1)
        return [("Last month", stamp((start - timedelta(days=1)).replace(day=1)), stamp(start)),
                ("This month", stamp(start), None)]
    if spec.compare == "30days":
        start = day - timedelta(days=29)
        return [("The 30 days before", stamp(start - timedelta(days=30)), stamp(start)),
                ("Last 30 days", stamp(start), None)]
    if spec.compare == "year":
        start = day.replace(month=1, day=1)
        return [("Last year", stamp(start.replace(year=start.year - 1)), stamp(start)), ("This year", stamp(start), None)]
    if spec.compare == "custom":
        return [(str(p[0])[:40] or f"Period {i + 1}", p[1], p[2]) for i, p in enumerate(spec.periods[:4])
                if isinstance(p, (list, tuple)) and len(p) == 3]
    return []


def _subjects(spec: ChartSpec, vocab: Vocab, now: datetime | None = None) -> list[tuple[str, Query]]:
    """(name, query) for each series of the chart's subject (and of each period it compares)."""
    if spec.who == "players" and spec.players:
        subjects = [(vocab.players.get(p, p), _query(spec, "players", [p], None)) for p in spec.players]
    elif spec.who == "team" and spec.teams:
        subjects = [(t, _query(spec, "team", [], t)) for t in spec.teams if t in vocab.rosters]
    else:
        who = spec.who if spec.who != "players" else "me"
        if who in ("me", "my_team", "teammates", "opponents") and not vocab.me:
            who = "everyone"
        subjects = [(_series_names(replace(spec, who=who), vocab)[0] if who != "me" else
                     vocab.players.get(vocab.me, "You"), _query(spec, who, [], None))]
    periods = periods_of(spec, now)
    if not periods:
        return subjects
    return [(f"{name} · {label}" if len(subjects) > 1 else label, replace(q, since=since, until=until))
            for name, q in subjects for label, since, until in periods]


def _level(spec: ChartSpec, *stats: Stat | None) -> str:
    """Per round when the chart needs rounds (operators, sides, sites, a round's situation, aces), else per match."""
    if spec.x in ROUND_DIMS or spec.split in ROUND_DIMS or spec.operators or spec.side or \
            any(filter_ok(f) and f[0] in ROUND_DIMS for f in spec.filters):
        return "round"
    if any(s and (s.metric.match_sql is None or (s.op == "/" and s.parts[1] == "rounds")) for s in stats):
        return "round"  # (per round: the rounds played, each once, not each player's)
    return "match"


def _at_level(level: str, stat: Stat, spec: ChartSpec, notes: list[str]) -> Stat:
    if level == "round" and stat.metric.round_sql is None:  # EPS is per match
        notes.append(f"{stat.metric.label} is worked out per match, so it can't be split by operator, side, site or "
                     "the round: showing K/D.")
        spec.metric, spec.formula, spec.per = "kd", None, "total"
        return stat_of(spec)
    return stat


def _rows(db: StatsDB, vocab: Vocab, q: Query, stats: list[Stat], group: str, level: str,
          limit: int | None = None, order_desc: bool = True, minimum: int = 0) -> list[dict[str, Any]]:
    """Aggregated rows, one per group value, named for showing, with each stat's value under its key."""
    parts = list(dict.fromkeys(k for s in stats for k in s.parts))
    q = replace(q, group=group, metrics=parts)
    ids = _match_ids(db, q, vocab, level)
    if group in TIME_AXES:
        rows = _aggregate(db, replace(q, kind="trend"), vocab, parts, group, ids=ids, level=level)
    else:
        rows = _aggregate(db, replace(q, order="high" if order_desc else "low"), vocab, parts, group, ids=ids,
                          level=level, minimums=False)
    first = stats[0]
    for r in rows:
        for s in stats:
            r[s.key] = s.of(r)
    sample = "rounds" if level == "round" else "matches"
    if minimum:
        rows = [r for r in rows if (r.get(sample) or 0) >= minimum]
    if first.op and group not in TIME_AXES:  # worked out here, so ordered here
        rows.sort(key=lambda r: (r[first.key] is None, -(r[first.key] or 0) if order_desc else (r[first.key] or 0)))
    _name_rows(rows, group, vocab)
    if limit and group not in TIME_AXES and len(rows) > limit:
        if first.metric.kind != "count":
            # a rate's top 15 would be operators played once at 100%: keep the most played, still best first
            kept = {id(r) for r in sorted(rows, key=lambda r: -(r.get(sample) or 0))[:limit]}
            rows = [r for r in rows if id(r) in kept]
        rows = rows[:limit]
    return rows


def _overall(db: StatsDB, vocab: Vocab, q: Query, stat: Stat, level: str) -> float | None:
    """The stat over everything a series counts (its average line)."""
    parts = list(stat.parts)
    q = replace(q, kind="value", group=None, metrics=parts)
    row = _aggregate(db, q, vocab, parts, None, ids=_match_ids(db, q, vocab, level), level=level)
    return stat.of(row[0]) if row else None


def _filter_values(db: StatsDB, vocab: Vocab, dim: str, q: Query, limit: int = 8) -> list[Any]:
    """The values a split takes, most played first (at most `limit`, so a chart stays readable)."""
    if dim == "side":
        return ["attack", "defense"]
    if dim in VALUES:
        return VALUES[dim]
    if dim in ("map", "operator", "site"):
        return db.most_played(dim, limit)
    if dim in ("match_type", "stage", "event"):
        return {"match_type": vocab.types, "stage": vocab.stages, "event": vocab.events}[dim][:limit]
    # the opponents and players most played within the chart's own matches
    rows = _aggregate(db, replace(q, kind="rank", group=dim, metrics=["matches"], most_played=True), vocab,
                      ["matches"], dim, level="match", minimums=False, limit=limit)
    return [r["key"] for r in rows]


def _narrow(q: Query, dim: str, value: Any) -> Query:
    """A query kept to one value of a split."""
    if dim == "side":
        return replace(q, side=value)
    if dim == "map":
        return replace(q, maps=[value])
    if dim == "match_type":
        return replace(q, tag=value)
    if dim == "stage":
        return replace(q, stage=value, stage_only=True)
    if dim == "event":
        return replace(q, events=[value])
    if dim == "operator":
        return replace(q, operators=[value])
    if dim == "opponent":
        return replace(q, opponents=[value])
    return replace(q, filters=[*q.filters, (dim, "in", [value])])


def _label_value(dim: str, value: Any, vocab: Vocab) -> str:
    if dim == "side":
        return str(value).capitalize()
    return vocab.players.get(value, value) if dim == "player" else str(value)


def _natural(dim: str):
    """How a slice's values go in order (rounds 1, 2, ...; Monday to Sunday), or None for most first."""
    if dim == "round":
        return lambda v: int(v) if str(v).isdigit() else 999
    if dim == "hour":
        return str
    if dim in VALUES:
        return lambda v: VALUES[dim].index(v) if v in VALUES[dim] else 99
    return None


def build(spec: ChartSpec, db: StatsDB, vocab: Vocab | None = None, now: datetime | None = None) -> Chart:
    """The rows to draw for a spec (an empty chart, with a note, when nothing matches)."""
    vocab = vocab or Vocab.from_db(db)
    spec = replace(spec, notes=list(spec.notes), filters=[list(f) for f in spec.filters if filter_ok(f)],
                   conditions=[list(c) for c in spec.conditions if condition_ok(c)])
    notes = spec.notes
    stat = stat_of(spec)
    second = Stat(METRICS[spec.metric2 or "kost"], (spec.metric2 or "kost",)) if spec.kind == "scatter" else None
    level = _level(spec, stat, second)
    stat = _at_level(level, stat, spec, notes)
    kind = stat.metric.kind
    title = spec.title(vocab)
    chart = Chart(spec, title, [], AXES[spec.x].split(" (")[0], stat.metric.label,
                  y_format=_FORMATS.get(kind, ""), notes=notes)
    subjects = _subjects(spec, vocab, now)
    if not subjects:
        notes.append("That team isn't saved yet: build it on Team Analytics.")
        return chart
    natural = _natural(spec.x)
    limit = None if natural else spec.limit

    if spec.kind == "scatter":
        if second.metric.match_sql is None and level == "match":
            level = "round"
        second = second if level == "match" or second.metric.round_sql else Stat(METRICS["kost"], ("kost",))
        chart.y2_label = second.metric.label
        chart.x_label = stat.metric.label
        chart.y_label = second.metric.label
        chart.series_label = AXES[spec.x].split(" (")[0]
        name, q = subjects[0]
        if spec.x == "player" and spec.who == "me" and len(subjects) == 1:
            q = replace(q, who="everyone")
        minimum = spec.min_sample or (2 if spec.x == "player" else 5)
        unit = "matches" if level == "match" else "rounds"
        rows = _rows(db, vocab, q, [stat, second], spec.x, level, limit=60, minimum=minimum)
        chart.rows = [{"x": table_value(r[stat.key], kind), "y": table_value(r[second.key], second.metric.kind),
                       "series": r["name"], "size": r.get(unit)} for r in rows
                      if r[stat.key] is not None and r[second.key] is not None]
        chart.y_format = _FORMATS.get(second.metric.kind, "")
        notes.append(f"Each dot is a {chart.series_label.lower()} with at least {minimum} {unit}.")
        return _finish(chart, spec, db, vocab, subjects, stat, level)

    if spec.kind == "heatmap":
        dim2 = spec.split if spec.split not in ("none", "who") else ("side" if spec.x != "side" else "map")
        if dim2 == spec.x:
            dim2 = "side" if spec.x != "side" else "map"
        level = _level(replace(spec, split=dim2), stat)
        stat = _at_level(level, stat, spec, notes)
        kind = stat.metric.kind
        name, q = subjects[0]
        chart.series_label = AXES.get(dim2, dim2).split(" (")[0]
        for value in _filter_values(db, vocab, dim2, q, spec.split_limit):
            for r in _rows(db, vocab, _narrow(q, dim2, value), [stat], spec.x, level, limit=limit and 12,
                           minimum=spec.min_sample):
                if r[stat.key] is not None:
                    chart.rows.append({"x": r["name"], "x2": _label_value(dim2, value, vocab),
                                       "y": table_value(r[stat.key], kind)})
        return _finish(chart, spec, db, vocab, [], stat, level)

    if spec.kind in ("histogram", "box"):
        box_split = spec.kind == "box" and spec.split not in ("none", "who")
        level = _level(replace(spec, x="match", split=spec.split if box_split else "none"), stat)
        stat = _at_level(level, stat, spec, notes)
        kind = stat.metric.kind
        for name, q in subjects:
            splits = [(None, q)] if not box_split else \
                [(_label_value(spec.split, v, vocab), _narrow(q, spec.split, v))
                 for v in _filter_values(db, vocab, spec.split, q, spec.split_limit)]
            for label, sub in splits:
                for r in _rows(db, vocab, sub, [stat], "player_match", level):
                    if r[stat.key] is not None:
                        chart.rows.append({"x": label or name, "y": table_value(r[stat.key], kind), "series": name})
        chart.x_label = stat.metric.label if spec.kind == "histogram" else (
            AXES.get(spec.split, "Who").split(" (")[0] if box_split else "Who")
        chart.series_label = "Who" if len(subjects) > 1 else ""
        notes.append(f"Each value is one player's {stat.metric.phrase} in one match.")
        return _finish(chart, spec, db, vocab, [], stat, level)

    # line, area, bar, hbar, stacked, pie: one row per x (and series)
    multi = len(subjects) > 1
    split = spec.split if spec.split in NARROWS and spec.x != spec.split else None
    if split:
        level = _level(replace(spec, split=split), stat)
        stat = _at_level(level, stat, spec, notes)
        kind = stat.metric.kind
    series_queries: list[tuple[str, Query]] = []
    for name, q in subjects:
        parts = [(None, q)] if not split else \
            [(_label_value(split, v, vocab), _narrow(q, split, v))
             for v in _filter_values(db, vocab, split, q, spec.split_limit)]
        for label, sub in parts:
            rows = _rows(db, vocab, sub, [stat], spec.x, level,
                         limit=(limit if spec.kind != "pie" else 12) if limit else None,
                         order_desc=spec.sort != "low", minimum=spec.min_sample)
            series = " · ".join(b for b in ((name if multi else None), label) if b) or name
            series_queries.append((series, sub))
            values = [r.get(stat.key) for r in rows]
            if spec.cumulative:
                total = 0.0
                values = [total := total + (v or 0) for v in values]
            if spec.rolling and spec.rolling > 1:
                window: list[float] = []
                smooth = []
                for v in values:
                    if v is not None:
                        window = (window + [v])[-spec.rolling:]
                    smooth.append(sum(window) / len(window) if window else None)
                values = smooth
            for i, (r, v) in enumerate(zip(rows, values)):
                if v is None:
                    continue
                x = r["name"]
                if spec.x == "match":
                    x = r.get("played_at") or r["name"]
                chart.rows.append({"x": x, "y": table_value(v, kind), "series": series, "label": r["name"], "order": i,
                                   "n": r.get("rounds" if level == "round" else "matches") or 0})
    chart.series_label = "Series" if (multi or split) else ""
    if spec.rolling > 1:
        chart.notes.append(f"Smoothed: each point is the average of the last {spec.rolling}.")
    if spec.x == "match" and chart.rows:
        chart.x_label = "Match date"
    _arrange(chart, spec, natural)
    return _finish(chart, spec, db, vocab, series_queries if not spec.cumulative else [], stat, level)


def _arrange(chart: Chart, spec: ChartSpec, natural) -> None:
    """The bars (or points along a slice) in the order asked for; time stays in time order."""
    if spec.x in TIME_AXES or not chart.rows:
        return
    xs = list(dict.fromkeys(r["x"] for r in chart.rows))
    values: dict[Any, list[float]] = {}
    played: dict[Any, int] = {}
    for r in chart.rows:
        values.setdefault(r["x"], []).append(r["y"])
        played[r["x"]] = played.get(r["x"], 0) + r.get("n", 0)
    mean = lambda x: sum(values[x]) / len(values[x])  # noqa: E731
    if spec.sort == "high":
        xs.sort(key=lambda x: -mean(x))
    elif spec.sort == "low":
        xs.sort(key=mean)
    elif spec.sort == "name":
        xs.sort(key=lambda x: str(x).casefold())
    elif spec.sort == "played":
        xs.sort(key=lambda x: -played[x])
    elif natural:
        xs.sort(key=natural)
    else:
        return
    rank = {x: i for i, x in enumerate(xs)}
    chart.rows.sort(key=lambda r: rank[r["x"]])


def _finish(chart: Chart, spec: ChartSpec | None = None, db: StatsDB | None = None, vocab: Vocab | None = None,
            series: list[tuple[str, Query]] | None = None, stat: Stat | None = None, level: str = "match") -> Chart:
    if not chart.rows:
        chart.notes.append("No matches in those periods. Try others, or turn off the comparison."
                           if spec is not None and spec.compare != "none" else
                           "No matches found for that. Try fewer filters, or another stat or grouping.")
        return chart
    if spec is None or spec.reference == "none" or spec.kind in ("pie", "heatmap", "histogram"):
        return chart
    if spec.reference == "average" and spec.kind != "stacked" and series and stat and db is not None and \
            vocab is not None:
        for name, q in series[:12]:
            value = _overall(db, vocab, q, stat, level)
            if value is not None:
                chart.references.append({"y": table_value(value, stat.metric.kind), "series": name if len(series) > 1 else "",
                                         "label": f"Average{f' ({name})' if len(series) > 1 else ''}"})
    elif spec.reference == "goal" and stat and db is not None and vocab is not None and vocab.me:
        goal = db.goals(vocab.me).get(stat.key)
        if goal is None:
            chart.notes.append(f"You haven't set a goal for {stat.metric.label}: set one on Players.")
        else:
            chart.references.append({"y": goal, "series": "", "label": f"Your goal: {goal:g}"})
    elif spec.reference == "value" and spec.reference_value is not None:
        chart.references.append({"y": spec.reference_value, "series": "", "label": f"{spec.reference_value:g}"})
    return chart


def describe(chart: Chart) -> str:
    """One sentence about what the chart shows (for the assistant and the page)."""
    if not chart.rows:
        return "There's nothing to chart for that."
    spec = chart.spec
    unit = "%" if stat_of(spec).metric.kind == "pct" and not spec.cumulative else ""  # "about 31%", not "about 31"
    if spec.kind in ("line", "area") and spec.x in TIME_AXES:
        by_series: dict[str, list[float]] = {}
        for r in chart.rows:
            by_series.setdefault(r.get("series", ""), []).append(r["y"])
        bits = []
        for name, values in by_series.items():
            if spec.cumulative:
                bits.append(f"{name}: {values[-1]:g} in all")
            elif len(values) >= 4:  # the earlier half's average against the later half's
                half = len(values) // 2
                early, late = sum(values[:half]) / half, sum(values[-half:]) / half
                change = "up" if late > early * 1.03 else "down" if late < early * 0.97 else "steady"
                bits.append(f"{name}: about {early:.3g}{unit} early on, {late:.3g}{unit} lately ({change})")
            elif values:
                bits.append(f"{name}: {', '.join(f'{v:g}{unit}' for v in values)}")
        return "; ".join(bits) + "."
    if spec.kind in ("bar", "hbar", "pie", "stacked", "heatmap", "line", "area"):
        top = max(chart.rows, key=lambda r: r["y"])
        low = min(chart.rows, key=lambda r: r["y"])
        said = lambda k, v: f"round {v}" if k == "x" and spec.x == "round" else str(v)  # noqa: E731 ("round 3")
        name = lambda r: " · ".join(said(k, r[k]) for k in ("x", "x2") if r.get(k) is not None)  # noqa: E731
        if spec.kind == "pie":
            total = sum(r["y"] for r in chart.rows) or 1
            return f"Biggest share: {name(top)} ({100 * top['y'] / total:.0f}%)."
        if top is low:
            return f"{name(top)}: {top['y']:g}{unit}."
        return f"Highest: {name(top)} ({top['y']:g}{unit}). Lowest: {name(low)} ({low['y']:g}{unit})."
    if spec.kind == "scatter":
        return f"{len(chart.rows)} dots: {chart.x_label} across, {chart.y_label} up. Top right is best at both."
    values = sorted(r["y"] for r in chart.rows)
    middle = values[len(values) // 2]
    return f"From {values[0]:g} to {values[-1]:g}, usually around {middle:g} ({len(values)} values)."


def nice_x(value: Any, x: str) -> str:
    return nice_day(value) if x in ("day", "week", "month") else str(value)
