"""
assistant.py
============
The assistant's brain, shared by the chat panel on every page (assistant_ui.py) and the Ask page.
Whatever is asked, it gives an answer: one of these, tried in order.

    small talk      "hi", "thanks", "what can you do?"
    a chart         "chart my K/D over time", "pie of my operators" (chart_engine.py)
    analysis        "analyze my stats", "analyze Paltry", "analyze my team", "analyze my last match",
                    "what should I work on?": strengths, what to work on and why, form, maps, operators
    a stat          "what is KOST?" (assistant_knowledge.GLOSSARY)
    the app         "how do I add my matches?" (assistant_knowledge.GUIDE)
    more stats      win and loss streaks, when you last played, who you win most with
    your stats      anything the Ask engine answers (ask_engine.ask)
    a best guess    what it could work out (a player, map or operator it recognized, a part of the app,
                    a stat it knows), or the closest questions it can answer

Each is a small handler (HANDLERS, near the end), tried in that order.

A reply says whether the question was really answered; one that wasn't (or that the user says missed
the point) can be reported to the developers (question_reports.py).

A Conversation remembers what was asked, so follow-ups work: "what about on defense?", "and Paltry?",
"how does he do on Bank?", "why?".
It all runs on this PC: no AI service, nothing sent anywhere.
"""

from __future__ import annotations

import ast
import difflib
import operator as op
import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import cached_property
from typing import Any

import assistant_knowledge as kb
import chart_engine
from ask_engine import (_MONTH, _SQL, METRIC_WORDS, METRICS, Answer, Query, Vocab, _aggregate, _cap, _clean,
                        _filters_text, _find_metrics, _match_ids, _plural, ask, fmt, fold, interpret, named_team,
                        operator_table, rate, suggestions, team_report, team_summary)
import recap
import scouting
from map_pool import map_pool, veto_hint
from metrics_engine import round_eps
import player_profile
from player_profile import streaks
from stats_db import StatsDB, nice_time


@dataclass
class Reply:
    """One answer, in Markdown, with what goes with it."""
    text: str
    kind: str = "stats"            # stats, analysis, define, guide, smalltalk, fallback, empty
    answered: bool = True          # False: it couldn't really answer, so it offers to report the question
    answer: Answer | None = None   # the Ask engine's answer, for its table and chart
    rows: list[dict[str, Any]] = field(default_factory=list)  # a table that isn't the Ask engine's
    columns: list[str] = field(default_factory=list)
    # (tab key in tab.PAGES, label), or (key, label, {query parameter: value}) to open it on something
    links: list[tuple] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)       # follow-up questions to offer
    question: str = ""             # what was asked
    resolved: str = ""             # the question as it was looked up, after reading it as a follow-up
    chart: chart_engine.Chart | None = None  # a chart to draw
    subject: str = ""              # the player the answer is about ("Sacri" for "who should I bench?"), for "him"

    @property
    def table(self) -> tuple[list[str], list[dict[str, Any]], dict[str, str]]:
        """(columns, rows, formats) of its table, if it has one."""
        if self.answer and self.answer.ok and self.answer.rows:
            return self.answer.columns, self.answer.rows, self.answer.formats
        return self.columns, self.rows, {}

    def next_questions(self) -> list[str]:
        """Its suggestions, without the question just asked."""
        asked = {fold(self.question).strip(" ?!."), fold(self.resolved).strip(" ?!.")}
        return [s for s in self.suggestions if fold(s).strip(" ?!.") not in asked]

    def summary(self) -> str:
        """The reply in one line, for a report."""
        return re.sub(r"\s+", " ", re.sub(r"[*_`#>]", "", self.text)).strip()[:300]


# ------------------------------------------------------------- small talk --

_GREETING = re.compile(r"^(hi|hey|hello|yo|sup|hiya|howdy|good (morning|afternoon|evening)|what'?s up|wassup)\b")
_THANKS = re.compile(r"\b(thanks|thank you|thx|ty|cheers|appreciate it|great job|nice one|awesome|perfect)\b")
_BYE = re.compile(r"^(bye|goodbye|see you|see ya|later|cya|good night|gn)\b")
_HOW_ARE_YOU = re.compile(r"\b(how are you|how are u|how r u|hows it going|how is it going|you ok)\b")
_YES_NO = re.compile(r"^(yes|yeah|yep|sure|ok|okay|no|nope|nah|cool|k|lol|lmao|haha|hmm+)\W*$")
_JOKE = re.compile(r"\b(joke|funny|make me laugh)\b")

_ANALYZE = re.compile(r"\b(analy[sz]e|analysis|break ?down|breakdown|strengths?|weakness(es)?|weak spots?|"
                      r"what should (i|we) (work on|improve|practice|focus on)|work on|improve|improvement|"
                      r"get better|tips?|advice|coach(ing)?|scout(ing)?|review|feedback on (my|our)|"
                      r"what am i (doing wrong|bad at|good at)|how can (i|we) (win|do better|be better|improve)|"
                      r"insights?|evaluate|evaluation|assess(ment)?|deep dive)\b")
_MATCH_WORDS = re.compile(r"\b(last|latest|recent|this|that|previous|my last|our last) (match|game)\b|"
                          r"\b(this|the) (match|game)\b")
_TEAM_WORDS = re.compile(r"\b(my team|our team|the team|we|us|our|squad|roster)\b")
_ME = re.compile(r"\b(i|me|my|mine|myself|im)\b")
_PRONOUNS = re.compile(r"\b(he|she|they|him|her|them|his|hers|their|theirs)\b", re.I)
# "on it", "as it", "that map": the map or operator just talked about (never a bare "it": "is it safe?")
_IT = re.compile(r"\b(on|as|with|against|at|play|plays|playing|played|use|uses|using|pick|picks|picking) it\b|"
                 r"\bthat (?:map|operator|op|team)\b", re.I)
_FOLLOW_UP = re.compile(r"^(and|what about|how about|same for|same but|now|ok and|okay and|also|but|"
                        r"what if|then|for)\b[\s,]*", re.I)
_WHY = re.compile(r"^(why|how come|how did you (get|work out|figure) (that|this)|explain( that| this)?|"
                  r"where did (that|this) come from|how do you know)\W*$", re.I)
_MORE = re.compile(r"^(more|show more|tell me more|details|more details|go on|elaborate|expand)\W*$", re.I)
_CHART = re.compile(r"\b(chart|charts|graph|graphs|plot|plots|visuali[sz]e|visuali[sz]ation|pie|donut|heat ?map|"
                    r"scatter|histogram|box ?plot|bar chart|line chart|diagram)\b")
_BAN = re.compile(r"\b(ban|bans|banning|veto|vetoes|vetoing|avoid|dodge|pick|picks|first pick)\b.*\bmaps?\b|"
                  r"\bmaps?\b.*\b(ban|veto|avoid|dodge|pick)\b|\bmap pool\b")
# "ban suggestion", "what should we pick?": the map veto too, unless it's about a side, a map or operators
_BAN_LOOSE = re.compile(r"\b(ban|veto|pick) (suggestions?|advice|ideas?)\b|\bwhat (should|do) (we|i) (ban|pick|veto)\b")
_NOT_MAPS = re.compile(r"\b(on (attack|defen[cs]e)|attack|defen[cs]e|operators?|ops?|as)\b")
_TIME_OF_DAY = re.compile(r"\b(morning|afternoon|evening|night|late|what time|time of day|which day|what day|"
                          r"weekdays?|weekends?|mondays?|tuesdays?|wednesdays?|thursdays?|fridays?|saturdays?|"
                          r"sundays?|day of the week|when (do|did) (i|we) play (best|better|worst|worse))\b")
_CONSISTENT = re.compile(r"\b(consistent|consistency|inconsistent|steady|streaky|up and down|reliable|variance|"
                         r"volatile|swingy)\b")
_IMPROVING = re.compile(r"\b(improv\w* the most|most improved|who\W*s improving|who is improving|who improved|"
                        r"who\W*s getting better|getting worse the most|who\W*s declining|biggest improvement|"
                        r"slump|slumping|cold streak|falling off|fallen off|dropping off|declin\w*|who\W*s slipping)\b")
_DECLINE = re.compile(r"\b(worse|slump|slumping|cold streak|falling off|fallen off|dropping off|declin\w*|slipping)\b")
_BENCH = re.compile(r"\b(bench|benched|sit out|sits out|weakest link|liability|dead weight|"
                    r"holding (us|me|the team) back|worst (player|teammate) on (my|our|the) team)\b")
_LAST_RESULT = re.compile(r"\b(did (we|i) (win|lose|won|lost)( (our|my|the) last| last)|"
                          r"how did (our|my|the) last (match|game) go|result of (our|my|the) last (match|game)|"
                          r"^how was (the|our|my|that) (last )?(match|game)$|"
                          r"(our|my|the) last (match|game)\W*s result)\b")
_AVERAGE = re.compile(r"\b(average|avg|on average|typical|usually)\b.*\bper (game|match)\b|\bper (game|match) average\b|"
                      r"\b(average|avg) (\w+ ){0,2}(a|each|every) (game|match)\b|\bon average\b")
_STATS_CONTEXT = re.compile(r"\b(our|we|team|teams|when|in my|in our|since|last|this|on|as|vs|versus|by|per|over)\b")
_STREAK = re.compile(r"\bstreaks?\b|\bin a row\b|\bstraight (wins|losses)\b")
# "how was September?", "how was last week?": your stats over that time
_HOW_WAS = re.compile(r"^how (was|were|is|has been|have been) (?P<period>(this|last|the past|past) (week|weekend|month|year)|"
                      r"(this|last) (season)|today|yesterday|" + _MONTH + r")\W*$")
# a round after its opening duel: "how often do we win after the opening kill?", "when we lose the first duel"
# (not "my opening duel %": that's a player's, and Ask's)
_OPENING = re.compile(r"\b(after|when|once) ((we|i) )?((win|won|lose|lost|get|got|take|took|winning|losing|getting|"
                      r"taking) )?((the|an?) )?(opening|first) (kills?|duels?|picks?|blood|deaths?|fights?)\b")
# the round after a won or lost one: "do we bounce back after losing a round?", "our momentum", "after a lost round"
_MOMENTUM = re.compile(r"\b(bounc(e|es|ed|ing) back|momentum|tilt(s|ed|ing)?|(after|when) (we |i )?(los(e|ing)|lost|"
                       r"drop(s|ped|ping)?|win(ning)?|won|tak(e|ing)|took) (a|one|the (last|previous)) rounds?|"
                       r"after (a|one) (lost|won|losing|winning) rounds?|round after (a|one) (loss|win))\b")
_AFTER_WIN = re.compile(r"\b((after|when) (we |i )?(win(ning)?|won|tak(e|ing)|took)|after (a|one) (won|winning)|"
                        r"round after (a|one) win)\b")  # ...the round after a won one, asked about first
# the round situations a team's stats cover: "how often do we win after planting?", "our retake %"
_SITUATION = re.compile(r"\b(post ?plants?|after (we|i) plant(ed)?|when (we|i) plant(ed)?|once (we|i) plant(ed)?|"
                        r"retakes?|retaking|after (they|the enemy|the other team) plant(ed)?|plant (rate|%|percent\w*)|"
                        r"how often (do|did) (we|i) plant|man ?down|men down|down (a|one|two|2) (players?|men|man)|"
                        r"player disadvantage|outnumbered|stop(ped)? the plant|deny the plant|situations?)\b|"
                        + _OPENING.pattern + "|" + _MOMENTUM.pattern)
_HOW_TO = re.compile(r"^(how (do|can|to)|where|what is|what's|what does|is there)\b")  # about the app, not the stats
# a sitting's recap: "how did I do last night?", "recap tonight", "my last session" (not "who do we play tonight?",
# nor "how many kills did I get last night?": that's a stat, from that evening)
_RECAP = re.compile(r"\b(session recap|recap|last session|this session|latest session|"
                    r"how (did|was|were|is|went|has|have|d)\b.{0,30}\b(last night|tonight)|"
                    r"(last night|tonight)\W*s? (scrims?|matches|games|session)|(last|today\W*s) (scrims|session))\b")
# "my most kills in a round", "who had the best round?": one round, not a match's or a season's total
_ROUND_BEST = re.compile(r"\b(most|best) (\w+ ){0,2}in (a|one|1|a single|any) round\b|"
                         r"\b(best|biggest) (single )?round\b|\bmost kills (in )?(a|one) round\b")
# "which teams have we played?", "who have we beaten?", "who beat us?", "how many teams have we played?"
_OPPONENTS = re.compile(r"\b((which|what) (teams|opponents) (have|did) (we|i) (play|played|face|faced)|"
                        r"(teams|opponents) (we|i)('ve|ve| have)? (played|faced)|"
                        r"who (have|did) (we|i) (played|play|faced|face|beat|beaten|lose to|lost to)(?! last)|"
                        r"who (has |have )?(beat|beaten) (us|me)|how many (teams|opponents)|"
                        r"(list|show)( me)? (our|my|the|all)? ?opponents|(our|my) opponents so far)\b")
_ROUND_RESULT = re.compile(r"\brounds? (win|wins|won|loss|losses|lost|rate|percent|played)\b")  # a rate, not one round
_GOALS = re.compile(r"\bgoals?\b|\btargets?\b")
_OPEN_PAGE = re.compile(r"^(open|go to|goto|take me to|navigate to|bring up|show)\b.*\b(page|tab)\b|"
                        r"^(open|go to|goto|take me to|navigate to)\b")
_SCOUT = re.compile(r"\b(scout|scouting|scouting report|intel on|tell me about|what do we know about)\b")
# the schedule, not the stats: "who are we playing tonight?", "when's our next match?"
_HOW_WELL = r"(?! (best|better|worse|worst|well|badly|with|most|least|against))"  # "when do I play best": stats
_SCHEDULE = re.compile(r"\b(who (are|do|will) (we|i) (play|playing|face|facing)\b" + _HOW_WELL + r"|"
                       r"when (do|are|will) (we|i) play(ing)?\b" + _HOW_WELL + r"|"
                       r"what time (do|are|will) (we|i) play(ing)?\b" + _HOW_WELL + r"|"
                       r"next (match|game|opponent|fixture)|whens our next|"
                       r"our schedule|my schedule|upcoming (matches|games|fixtures))\b")
_LAST_PLAYED = re.compile(r"\b(when did (i|we) (last )?play|last time (i|we) played|when was my last (match|game)|"
                          r"how long since|last played|(what|which) map (did|have) (i|we) (last )?play(ed)?( last)?|"
                          r"(what|which) map was (our|my|the) last (match|game)|last map (i|we) played|"
                          r"who did (i|we) (last )?(play|face)( last)?|who was (our|my) last (opponent|match))\b")
_FIRST_PLAYED = re.compile(r"\b(first (match|game)|when did (i|we) (start|first play)|oldest (match|game))\b")
_DUO = re.compile(r"\b(duo|who do (i|we) win (the )?most with|best teammates?|who should i (play|queue) with|"
                  r"who (do i|i|do we|we) play best with|win rate with (each|my) teammates?|best partner|"
                  r"who (is|s) my best (teammate|partner|duo))\b")

_GAME_GUIDE = re.compile(r"\bwhat (does|do|is) \w+( \w+)? (do|for|good at|like)\b|\bhow (does|do|to) (i )?(play|use) \w+|"
                         r"\b(gadget|ability|abilities|loadout|callouts?|strats?|strategy|setups?|counters?|"
                         r"how to play)\b")
ANALYSIS_METRICS = ["matches", "rounds", "wins", "losses", "win_rate", "eps", "kd", "kpr", "kost", "survival", "hs",
                    "entry_kills", "entry_deaths", "clutches", "multikills", "trade_kills", "traded"]

# how far from the lobby's average a number has to be to count as a strength or something to work on
_MARGINS = {"kd": ("ratio", 0.12), "kpr": ("ratio", 0.08), "eps": ("abs", 6), "kost": ("abs", 5),
            "survival": ("abs", 6), "hs": ("abs", 7)}
_NAMES = {"kd": "K/D", "kpr": "kills per round", "eps": "EPS", "kost": "KOST", "survival": "survival rate",
          "hs": "headshot rate"}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^0-9a-z' ]", " ", fold(text))).strip()


# ---------------------------------------------------------------- arithmetic --

_OPS = {ast.Add: op.add, ast.Sub: op.sub, ast.Mult: op.mul, ast.Div: op.truediv, ast.USub: op.neg,
        ast.Pow: op.pow, ast.Mod: op.mod}


def _arithmetic(text: str) -> float | None:
    """2 + 2, (12 / 5) * 3: plain arithmetic only, nothing else is evaluated."""
    expr = re.sub(r"^(what is|whats|what's|calculate|compute)\s+", "", text.strip().lower()).rstrip("?= ")
    expr = expr.replace("x", "*").replace("^", "**")
    if not re.fullmatch(r"[\d\s.+\-*/()%]+", expr) or not re.search(r"\d\s*[+\-*/%]", expr):
        return None

    def run(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return run(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            right = run(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 100:
                raise ValueError
            return _OPS[type(node.op)](run(node.left), right)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](run(node.operand))
        raise ValueError

    try:
        value = float(run(ast.parse(expr, mode="eval")))
    except (SyntaxError, ValueError, ZeroDivisionError, OverflowError, TypeError, MemoryError, RecursionError):
        return None
    return value if value == value and abs(value) != float("inf") else None


# ------------------------------------------------------------------ helpers --

def _who(question: str, vocab: Vocab) -> tuple[str, str | None]:
    """Who a question is about: ("player", key), ("team", name), ("my_team", None) or ("me", key)."""
    entities, _ = vocab.find(question)
    for e in entities:
        if e.kind in ("player", "team"):
            return e.kind, e.value
    text = _norm(question)
    if _TEAM_WORDS.search(text) and not _ME.search(re.sub(_TEAM_WORDS, " ", text)):
        return "my_team", None
    return "me", vocab.me


def _name(vocab: Vocab, key: str | None) -> str:
    return vocab.players.get(key, key) if key else "you"


def _bullet(lines: list[str]) -> str:
    return "\n".join(f"- {line}" for line in lines)


def _my_team(vocab: Vocab, db: StatsDB) -> str | None:
    """The saved team the user plays on (the one with most matches), if any."""
    if not vocab.me:
        return None
    mine = [t for t, ps in vocab.rosters.items() if vocab.me in ps]
    if not mine:
        return None
    return max(mine, key=lambda t: len(db.team_matches(vocab.rosters[t], min(3, len(vocab.rosters[t])))))


# ----------------------------------------------------------------- analysis --

def analyze_player(db: StatsDB, vocab: Vocab, key: str, focus: bool = False) -> Reply:
    """A player's strengths, what to work on (with tips), form, maps, operators and sides, measured
    against the average of every player in the stats."""
    name = _name(vocab, key)
    you = key == vocab.me
    who = "You" if you else name
    mine = _aggregate(db, Query(kind="summary", who="players", players=[key]), vocab, ANALYSIS_METRICS, None,
                      level="match")
    if not mine or not mine[0].get("matches"):
        return Reply(f"I don't have any matches for **{name}** yet.", "analysis", answered=True,
                     links=[("dashboard", "Add matches on the Dashboard")])
    p = mine[0]
    lobby = _aggregate(db, Query(kind="summary", who="everyone"), vocab, ANALYSIS_METRICS, None, level="match")[0]
    strengths, work = [], []
    for key_, (how, margin) in _MARGINS.items():
        mine_v, avg = p.get(key_), lobby.get(key_)
        if mine_v is None or avg is None:
            continue
        diff = (mine_v - avg) / avg if how == "ratio" and avg else mine_v - avg
        kind = METRICS[key_].kind
        line = f"**{_NAMES[key_]} {fmt(mine_v, kind)}** (average {fmt(avg, kind)})"
        if diff >= margin:
            strengths.append(line)
        elif diff <= -margin:
            work.append((key_, line))
    ek, ed = p.get("entry_kills") or 0, p.get("entry_deaths") or 0
    if ek + ed >= 4:
        if ek >= ed * 1.3:
            strengths.append(f"**Opening duels: {ek} entry kills to {ed} entry deaths**")
        elif ed >= ek * 1.3:
            work.append(("entry", f"**Opening duels: {ed} entry deaths to {ek} entry kills**"))
    if (p.get("clutches") or 0) >= 2:
        strengths.append(f"**{p['clutches']} clutches** won as the last player alive")
    if p["matches"] >= 4 and p.get("win_rate") is not None:
        if p["win_rate"] >= 58:
            strengths.append(f"**Winning: {p['wins']}–{p['losses']}** ({fmt(p['win_rate'], 'pct')})")
        elif p["win_rate"] <= 42:
            work.append(("win_rate", f"**Results: {p['wins']}–{p['losses']}** ({fmt(p['win_rate'], 'pct')})"))

    parts = [f"### {'Your' if you else name + chr(39) + 's'} analysis",
             f"{who}: {p['matches']} match{'es' if p['matches'] != 1 else ''}, {p['wins']}–{p['losses']}, "
             f"K/D {fmt(p.get('kd'), 'ratio')}, EPS {fmt(p.get('eps'), 'eps')}, KOST {fmt(p.get('kost'), 'pct')}."]
    if p["matches"] < 5:
        parts.append(f"_Only {p['matches']} match{'es' if p['matches'] != 1 else ''} so far, so take this as a first "
                     "look: it gets sharper with every match you add._")
    if not focus:
        parts.append("**Strengths**\n" + (_bullet(strengths) if strengths else
                                          "- Nothing stands far above the average yet: a steady, even game."))
    if work:
        tips = [f"{line}. {kb.TIPS.get(k, '')}".strip() for k, line in work]
        parts.append("**What to work on**\n" + _bullet(tips))
    else:
        parts.append("**What to work on**\n- Nothing is far below the average. To climb further, pick your "
                     "weakest map below and practice it.")

    # form: the last five matches against the ones before
    played = [m for m in db.match_list(key) if m.get("player")]
    if len(played) >= 6:
        recent, before = played[:5], played[5:]
        kd = lambda ms: sum(m["kills"] or 0 for m in ms) / max(1, sum(m["deaths"] or 0 for m in ms))  # noqa: E731
        now, then = kd(recent), kd(before)
        trend = "up" if now > then * 1.08 else "down" if now < then * 0.92 else "steady"
        wins = sum(1 for m in recent if m["won"] == 1)
        parts.append(f"**Form**: K/D {fmt(now, 'ratio')} over the last 5 matches ({wins} won) against "
                     f"{fmt(then, 'ratio')} before, **{trend}**.")

    extras = []
    hint = veto_hint(map_pool(db, [name]))
    if hint:
        best, worst = hint
        extras.append(f"Best map **{best['map']}** ({fmt(best['round_win'], 'pct')} of rounds won), weakest "
                      f"**{worst['map']}** ({fmt(worst['round_win'], 'pct')}).")
    ops = [o for o in operator_table(db, name) if (o["Rounds"] or 0) >= 8 and o["K/D"] is not None]
    if len(ops) >= 2:
        best_op = max(ops, key=lambda o: (o["K/D"], o["Rounds"]))
        worst_op = min(ops, key=lambda o: (o["K/D"], -o["Rounds"]))
        extras.append(f"Best operator **{best_op['Operator']}** (K/D {fmt(best_op['K/D'], 'ratio')} over "
                      f"{best_op['Rounds']} rounds), toughest **{worst_op['Operator']}** "
                      f"(K/D {fmt(worst_op['K/D'], 'ratio')}).")
    elif ops:
        extras.append(f"Most played operator **{ops[0]['Operator']}** ({ops[0]['Rounds']} rounds).")
    sides = {r["key"]: r for r in _aggregate(db, Query(kind="rank", who="players", players=[key], group="side"),
                                             vocab, ["win_rate", "kd"], "side", level="round")}
    if "attack" in sides and "defense" in sides:
        a, d = sides["attack"].get("win_rate"), sides["defense"].get("win_rate")
        if a is not None and d is not None:
            better = "attack" if a > d else "defense"
            extras.append(f"Rounds won: **{fmt(a, 'pct')} on attack**, **{fmt(d, 'pct')} on defense**"
                          + (f", so {better} is the stronger side." if abs(a - d) >= 8 else "."))
    if extras:
        parts.append("**Maps, operators and sides**\n" + _bullet(extras))

    rows = [{"Stat": _NAMES.get(k, METRICS[k].label), name: fmt(p.get(k), METRICS[k].kind),
             "Average": fmt(lobby.get(k), METRICS[k].kind)} for k in ("eps", "kd", "kpr", "kost", "survival", "hs")]
    first = "my" if you else name + "'s"
    return Reply("\n\n".join(parts), "analysis", rows=rows, columns=["Stat", name, "Average"],
                 links=[("operators", "Operator Analytics"), ("teams", "Map pool on Team Analytics")],
                 suggestions=[f"How has {first} K/D changed over {'my' if you else 'their'} last 10 matches?",
                              f"{'My' if you else name + chr(39) + 's'} best operators", "Analyze my team"])


def analyze_team(db: StatsDB, vocab: Vocab, team: str) -> Reply:
    """A saved team: its record, the situations that decide its rounds, its players and its maps."""
    roster = vocab.rosters.get(team, [])
    least = min(3, len(roster)) or 1
    s = team_summary(db, roster, least)
    if not s["maps"]:
        return Reply(f"**{team}** hasn't played a match together in your stats yet (at least {least} of them on "
                     "one side).", "analysis", links=[("teams", "Team Analytics")])
    strengths, work = [], []

    def judge(label: str, value: float | None, good: float, bad: float, tip: str, sample: int) -> None:
        if value is None or sample < 4:
            return
        line = f"**{label} {fmt(value, 'pct')}**"
        if value >= good:
            strengths.append(line)
        elif value <= bad:
            work.append(f"{line}. {tip}")

    judge("Plant rate on attack", rate(s["plants"], s["attack_rounds"]), 70, 50,
          "Too many attack rounds end without the defuser down: commit to a site earlier and save utility for "
          "the plant.", s["attack_rounds"])
    judge("Post-plant win rate", rate(s["post_plant_won"], s["post_plant"]), 70, 50,
          "Rounds are lost after the plant: set up crossfires on the defuser and stop chasing kills.", s["post_plant"])
    judge("Retake win rate", rate(s["retakes_won"], s["retakes"]), 40, 20,
          "Retakes fail: retake together, with utility, not one by one.", s["retakes"])
    judge("Man-down comebacks", rate(s["man_down_even"], s["man_down"]), 40, 20,
          "Two players down usually means a lost round: play for trades so one death doesn't become two.",
          s["man_down"])
    openings = s["first_blood"] + s["first_death"]
    judge("Opening duels won", rate(s["first_blood"], openings), 55, 45,
          "The other team gets the first pick too often: drone before taking an early fight, and peek in pairs so "
          "the first fight is a trade, not a free kill.", openings)
    judge("Rounds won after winning the opening duel", rate(s["first_blood_won"], s["first_blood"]), 75, 55,
          "A player up, rounds still get away: slow down, play the numbers and trade together instead of chasing "
          "kills.", s["first_blood"])
    judge("Rounds won right after a lost one", rate(s["after_loss_won"], s["after_loss"]), 50, 35,
          "One lost round tends to become two: use the break between rounds to say what went wrong and change "
          "the plan, rather than run the same thing again.", s["after_loss"])
    round_win = rate(s["rounds_won"], s["rounds_won"] + s["rounds_lost"])
    report = team_report(db, team, least)
    players = sorted((p for p in report["players"] if p.get("eps") is not None), key=lambda p: -p["eps"])
    for p in players:
        p["kd"] = (p.get("kills") or 0) / p["deaths"] if p.get("deaths") else p.get("kills")
    parts = [f"### {team}: team analysis",
             f"{s['maps']} map{'s' if s['maps'] != 1 else ''}, **{s['maps_won']}–{s['maps_lost']}**, rounds "
             f"{s['rounds_won']}–{s['rounds_lost']} ({fmt(round_win, 'pct')} won)."]
    parts.append("**Strengths**\n" + (_bullet(strengths) or "- No situation stands out yet."))
    parts.append("**What to work on**\n" + (_bullet(work) or "- No situation is clearly costing rounds. Look at the "
                                                              "weakest map below."))
    lines = []
    if players:
        top = players[0]
        lines.append(f"Top performer **{top['name']}** (EPS {fmt(top['eps'], 'eps')}, K/D {fmt(top.get('kd'), 'ratio')}).")
        if len(players) >= 3:
            low = players[-1]
            lines.append(f"Lowest EPS **{low['name']}** ({fmt(low['eps'], 'eps')}): worth a look at their role and "
                         "operators.")
    hint = veto_hint(map_pool(db, roster, min_players=least))
    if hint:
        best, worst = hint
        lines.append(f"Pick **{best['map']}** ({fmt(best['round_win'], 'pct')} of rounds won), ban or practice "
                     f"**{worst['map']}** ({fmt(worst['round_win'], 'pct')}).")
    if report["missing"]:
        lines.append(f"No matches yet for {', '.join(report['missing'])}.")
    if lines:
        parts.append("**Players and maps**\n" + _bullet(lines))
    rows = [{"Player": p["name"], "Matches": p.get("matches"), "EPS": fmt(p["eps"], "eps"),
             "K/D": fmt(p.get("kd"), "ratio"), "KOST": fmt(p.get("kost"), "pct")} for p in players]
    return Reply("\n\n".join(parts), "analysis", rows=rows, columns=["Player", "Matches", "EPS", "K/D", "KOST"],
                 links=[("teams", "Team Analytics")],
                 suggestions=[f"How is {team} doing on attack?", f"Compare {team}'s players by EPS"])


def analyze_match(db: StatsDB, vocab: Vocab, player: str | None) -> Reply:
    """The most recent match (the player's, if given): result, the top players and the player's game."""
    games = [m for m in db.match_list(player, limit=20) if not player or m.get("player")][:1]
    if not games:
        return Reply("I don't have a match to look at yet.", "analysis", links=[("dashboard", "Open a match")])
    m = games[0]
    rows = _aggregate(db, Query(kind="rank", who="everyone", group="player"), vocab,
                      ["eps", "kd", "kills", "deaths", "kost", "entry_kills", "entry_deaths"], "player",
                      ids=[m["match_id"]], level="match", minimums=False)
    for r in rows:
        r["name"] = vocab.players.get(r["key"], r["key"])
    rows.sort(key=lambda r: -(r.get("eps") or 0))
    score = f"{m['score0']}–{m['score1']}" if m.get("score0") is not None else ""
    head = f"### {m.get('map') or 'Match'} · {nice_time(m['played_at'])}"
    lines = []
    if m.get("player"):
        mine = next((r for r in rows if r["key"] == (player or "").casefold()), None)
        result = {1: "won", 0: "lost"}.get(m.get("won"), "drew")
        us, them = (m["score0"], m["score1"]) if m.get("team") == 0 else (m["score1"], m["score0"])
        who = "You" if player and player.casefold() == vocab.me else _name(vocab, player.casefold())
        lines.append(f"{who} {result} **{us}–{them}**.")
        if mine:
            place = rows.index(mine) + 1
            lines.append(f"{'Your' if who == 'You' else who + chr(39) + 's'} game: {mine['kills']}–{mine['deaths']}, "
                         f"EPS {fmt(mine['eps'], 'eps')}, KOST {fmt(mine['kost'], 'pct')}, "
                         f"{place}{'st' if place == 1 else 'nd' if place == 2 else 'rd' if place == 3 else 'th'} "
                         f"of the {len(rows)} tracked players.")
            ek, ed = mine.get("entry_kills") or 0, mine.get("entry_deaths") or 0
            if ed >= ek + 2:
                lines.append(f"Opening duels went badly ({ek} won, {ed} lost): {kb.TIPS['entry']}")
            elif (mine.get("kost") or 0) < 50:
                lines.append(f"KOST under 50% means many rounds without an impact: {kb.TIPS['kost']}")
    elif score:
        lines.append(f"Final score **{score}**.")
    if rows:
        lines.append(f"Top performer: **{rows[0]['name']}** (EPS {fmt(rows[0]['eps'], 'eps')}, "
                     f"{rows[0]['kills']}–{rows[0]['deaths']}).")
    table = [{"Player": r["name"], "EPS": fmt(r["eps"], "eps"), "K–D": f"{r['kills']}–{r['deaths']}",
              "KOST": fmt(r["kost"], "pct")} for r in rows]
    return Reply(head + "\n\n" + _bullet(lines), "analysis", rows=table, columns=["Player", "EPS", "K–D", "KOST"],
                 links=[("history", "Open it from Match History")],
                 suggestions=["Analyze my stats", "My most kills in a match"])


def _analysis(question: str, db: StatsDB, vocab: Vocab) -> Reply:
    text = _norm(question)
    kind, value = _who(question, vocab)
    focus = bool(re.search(r"\b(work on|improve|weak|get better|doing wrong|bad at|tips?|advice|practice)\b", text))
    if _MATCH_WORDS.search(text):
        return analyze_match(db, vocab, vocab.players.get(value, value) if kind == "player" else
                             (vocab.players.get(vocab.me) if vocab.me else None))
    if kind == "team":
        return analyze_team(db, vocab, value)
    if kind == "my_team":
        team = _my_team(vocab, db)
        if team:
            return analyze_team(db, vocab, team)
        answer = ask("How are we doing?", db, vocab=vocab)
        return Reply(f"You haven't saved your team yet, so here's your side in your matches. {answer.headline}\n\n"
                     "Build your team on **Team Analytics** (or pick it on League & Team) and I can analyze it "
                     "properly: its plants, retakes, comebacks, players and maps.", "analysis", answer=answer,
                     links=[("teams", "Build a team"), ("league", "League & Team")])
    if not value:
        return Reply("I can't tell which player you are yet. Name one (“analyze Paltry”) or add matches you "
                     "recorded on the Dashboard.", "analysis", answered=False,
                     suggestions=[f"Analyze {n}" for n in list(vocab.players.values())[:3]])
    return analyze_player(db, vocab, value, focus)


# ------------------------------------------------------------- more stats --

def _streaks(question: str, db: StatsDB, vocab: Vocab) -> Reply:
    kind, key = _who(question, vocab)
    if kind in ("team", "my_team"):
        team = key if kind == "team" else _my_team(vocab, db)
        if not team:
            return Reply("Save your team on Team Analytics first, then I can count its streaks.", "stats",
                         links=[("teams", "Build a team")])
        roster = vocab.rosters[team]
        results = [m["won"] for m in db.team_matches(roster, min(3, len(roster)))]
        who = team
    else:
        if not key:
            return Reply("Name a player and I'll count their streaks.", "stats", answered=False)
        results = [m["won"] for m in db.match_list(key) if m.get("player")]
        who = "You" if key == vocab.me else _name(vocab, key)
    if not results:
        return Reply(f"No matches for {who} yet.", "stats")
    run = streaks(results)
    current, best_w, best_l = run.current, run.best_win, run.best_loss
    state = {1: f"on a **{current}-match win streak**", 0: f"on a **{current}-match losing streak**"}.get(
        results[0], "coming off a draw")
    verb = "are" if who == "You" else "is"
    return Reply(f"{who} {verb} {state}. Longest win streak: **{best_w}**, longest losing streak: **{best_l}** "
                 f"(over {len(results)} matches).", "stats",
                 suggestions=["My record this week", "Analyze my stats"])


def _session_recap(db: StatsDB, vocab: Vocab) -> Reply:
    """The newest session (matches played in one sitting): the record and everyone's numbers."""
    found = recap.sittings(db)
    if not found:
        return Reply("No matches yet, so there's no session to recap.", "stats", links=[("dashboard", "Add matches")])
    me = vocab.players.get(vocab.me, vocab.me) if vocab.me else None
    summary = recap.recap(db, found[0], me)
    return Reply(f"**{found[0].label}**: {recap.headline(summary)}", "stats", rows=summary.players,
                 columns=["Player", "Matches", "K-D", "K/D", "EPS", "KOST %"],
                 links=[("history", "Earlier sessions on Match History")],
                 suggestions=["My win streak", "Analyze my stats"])


def _last_played(question: str, db: StatsDB, vocab: Vocab, first: bool = False, q: Query | None = None) -> Reply:
    """Your last (or first) match: on a map or against an opponent when the question names one ("when did we last
    play Villa?")."""
    kind, key = _who(question, vocab)
    if kind == "my_team":
        key = vocab.me  # "did we win our last match?": your side's result
    played = [m for m in db.match_list(key) if m.get("player")] if key else db.match_list()
    where = ""
    if q and q.maps:
        played = [m for m in played if m.get("map") in q.maps]
        where = f" on {' or '.join(q.maps)}"
    if q and q.opponents:
        played = [m for m in played if any(scouting.same_team(m.get(f"team{1 - (m.get('team') or 0)}"), o)
                                           for o in q.opponents)]
        where += f" against {' or '.join(q.opponents)}"
    if not played:
        return Reply(f"There are no matches{where} yet." if where else "There are no matches for that yet.", "stats")
    m = played[-1] if first else played[0]
    who = "You" if key == vocab.me else _name(vocab, key) if key else "The"
    what = "first" if first else "last"
    result = {1: ", and won", 0: ", and lost"}.get(m.get("won"), "")
    own, other = (m["score1"], m["score0"]) if m.get("team") == 1 else (m["score0"], m["score1"])
    lead = f"{who} {'first' if first else 'last'} played" if key else f"The {what} match in your stats was"
    them = m.get(f"team{1 - (m.get('team') or 0)}") if m.get("player") else None
    against = f" against **{them}**" if named_team(them) else ""
    return Reply(f"{lead}{against} on **{nice_time(m['played_at'])}**, on {m.get('map') or 'an unknown map'}"
                 f"{result} ({own}–{other}).", "stats",
                 suggestions=["Analyze my last match", "Show my last 5 matches"])


def _situations(text: str, db: StatsDB, vocab: Vocab, q: Query | None = None) -> Reply:
    """How your side does in the situations that decide rounds: post-plant, retakes, man down, the opening duel,
    and the round after a won or lost one. Your saved team's matches if you have one (like Team Analytics), else
    your side of every match you're in; kept to the question's map, opponent, dates, match type, tag or last N
    matches."""
    # "when we lose the opening duel", "after we lose a round": the duel or the round lost, not the match
    if q and (_OPENING.search(text) or _MOMENTUM.search(text)):
        q = replace(q, won=None)
    team = _my_team(vocab, db)
    if team:
        players, need, who = vocab.rosters[team], min(3, len(vocab.rosters[team])), team
    elif vocab.me:
        players, need, who = [vocab.me], 1, "your side"
    else:
        return Reply("I need to know which player is you first: add a match you recorded.", "stats", answered=False)
    ids, where = None, ""
    if q and (q.maps or q.opponents or q.since or q.until or q.match_type or q.tag or q.stage or q.events or q.last_matches
              or q.won is not None):
        scope = replace(q, who="me", side=None, kind="value", group=None, conditions=[])
        ids = _match_ids(db, scope, vocab, "match")
        if ids is None:
            sql = _SQL(scope, vocab, "match")
            ids = [r["match_id"] for r in db.query(f"SELECT DISTINCT t.match_id FROM {sql.from_}{sql.where_sql()}",
                                                   sql.params)]
        where = _filters_text(replace(scope, conditions=[], last_matches=None))
    s = team_summary(db, players, need, ids)
    if not s["rounds"]:
        return Reply(f"{_cap(who)} has no rounds with the details this needs{where} yet.", "stats")

    def pct(part: int, whole: int) -> str:
        return f"{fmt(rate(part, whole), 'pct')} ({part} of {whole})" if whole else "— (no rounds yet)"

    openings = s["first_blood"] + s["first_death"]
    after = {"lost": pct(s["after_loss_won"], s["after_loss"]), "won": pct(s["after_win_won"], s["after_win"])}
    first, then = ("won", "lost") if _AFTER_WIN.search(text) else ("lost", "won")
    lines = {
        "plant": f"On attack, {who} planted in {pct(s['plants'], s['attack_rounds'])} of rounds.",
        "post": f"After planting, {who} won {pct(s['post_plant_won'], s['post_plant'])}.",
        "stop": f"On defense, {who} stopped the plant in "
                f"{pct(s['defense_rounds'] - s['enemy_plants'], s['defense_rounds'])} of rounds.",
        "retake": f"After the other team planted, {who} won {pct(s['retakes_won'], s['retakes'])} (retakes).",
        "down": f"Down 2+ players, {who} got back to even in {pct(s['man_down_even'], s['man_down'])} and won "
                f"{pct(s['man_down_won'], s['man_down'])}.",
        "opening": f"{who} won the opening duel in {pct(s['first_blood'], openings)} of rounds and went on to win "
                   f"{pct(s['first_blood_won'], s['first_blood'])} of those; after losing it, {who} won "
                   f"{pct(s['first_death_won'], s['first_death'])}." if openings else
                   f"{who} has no opening duels counted yet.",
        "momentum": f"After a {first} round, {who} won the next {after[first]}; after a {then} round, {after[then]}.",
    }
    if re.search(r"\bretak|after (they|the enemy|the other team) plant", text):
        order = ["retake", "stop"]
    elif re.search(r"\b(post ?plant|after (we|i) plant|when (we|i) plant|once (we|i) plant)", text):
        order = ["post", "plant"]
    elif re.search(r"\bplant (rate|%|percent)|how often (do|did) (we|i) plant", text):
        order = ["plant", "post"]
    elif re.search(r"\bstop(ped)? the plant|deny the plant", text):
        order = ["stop", "retake"]
    elif re.search(r"\b(man ?down|men down|down (a|one|two|2)|disadvantage|outnumbered)", text):
        order = ["down"]
    elif _OPENING.search(text):
        order = ["opening"]
    elif _MOMENTUM.search(text):
        order = ["momentum"]
    else:  # the opening duel too once there are any (none in the matches added before they were counted)
        order = ["plant", "post", "stop", "retake", "down"] + (["opening"] if openings else []) + ["momentum"]
    rows = [{"Situation": name, "%": rate(part, whole), "Rounds": f"{part} of {whole}"} for name, part, whole in (
        ("Attack: planted the defuser", s["plants"], s["attack_rounds"]),
        ("Attack: won after planting", s["post_plant_won"], s["post_plant"]),
        ("Defense: stopped the plant", s["defense_rounds"] - s["enemy_plants"], s["defense_rounds"]),
        ("Defense: won after their plant", s["retakes_won"], s["retakes"]),
        ("Man down: got back to even", s["man_down_even"], s["man_down"]),
        ("Man down: won the round anyway", s["man_down_won"], s["man_down"]),
        ("Opening duel: won it", s["first_blood"], openings),
        ("Opening duel won: won the round", s["first_blood_won"], s["first_blood"]),
        ("Opening duel lost: won the round anyway", s["first_death_won"], s["first_death"]),
        ("After a won round: won the next", s["after_win_won"], s["after_win"]),
        ("After a lost round: won the next", s["after_loss_won"], s["after_loss"]))]
    for r in rows:
        r["%"] = None if r["%"] is None else round(r["%"])
    note = "" if team else " Save your team on Team Analytics to count just its matches."
    if "opening" in order and s["maps_without_openings"]:
        older = s["maps_without_openings"]
        note += (f" {_plural(older, 'match')} here {'was' if older == 1 else 'were'} added before opening duels "
                 f"were counted: count {'its' if older == 1 else 'theirs'} in one click on Team Analytics.")
    span = f"your last {_plural(q.last_matches, 'match')}" if q and q.last_matches else _plural(s["maps"], "match")
    head = f"Over {span}{where}: " if ids is not None else ""
    return Reply(head + " ".join(_cap(lines[k]) for k in order) + note, "stats", rows=rows, columns=["Situation", "%", "Rounds"],
                 links=[("teams", "Team Analytics")], suggestions=["Analyze my team", "Which opponent is the hardest?"])


def _goals(question: str, db: StatsDB, vocab: Vocab) -> Reply:
    """A player's goals (set on Players), each measured over their newest matches."""
    kind, key = _who(question, vocab)
    key = key if kind == "player" else vocab.me
    if not key:
        return Reply("Name a player and I'll show their goals.", "stats", answered=False)
    who = "You" if key == vocab.me else _name(vocab, key)
    goals = player_profile.goal_progress(db, key)
    link = [("players", "Set goals on Players", {"player": key})]
    if not goals:
        return Reply(f"{who} {'have' if who == 'You' else 'has'} no goals yet. Set one on a player's profile on "
                     f"**Players**: a stat and a target, measured over the last {player_profile.GOAL_MATCHES} "
                     "matches.", "stats", links=link)
    met = sum(g["met"] for g in goals)
    lines = [f"- {'✅' if g['met'] else '🎯'} **{g['label']}**: {g['shown']} (goal {g['target_shown']})" for g in goals]
    return Reply(f"{who} {'have' if who == 'You' else 'has'} met {met} of {len(goals)} goal"
                 f"{'s' if len(goals) != 1 else ''} over the last {player_profile.GOAL_MATCHES} matches:\n"
                 + "\n".join(lines), "stats", links=link)


def _opponents(text: str, db: StatsDB, vocab: Vocab) -> Reply:
    """The teams you've played, with your record against each: all of them, the ones you've beaten or the ones
    who've beaten you. Only teams with names of their own (Ranked's "ENEMY TEAM" isn't one)."""
    if not vocab.me:
        return Reply("I need to know which player is you first: add a match you recorded.", "stats", answered=False)
    rows = player_profile.against(db, vocab.me)
    for r in rows:
        r["wins"], r["losses"] = (int(n) for n in r["Record"].split("–"))
    beaten = bool(re.search(r"\b(beat|beaten) (us|me)\b|\blose to\b|\blost to\b", text))
    won = not beaten and bool(re.search(r"\b(have|did) (we|i) (beat|beaten)\b", text))
    shown = [r for r in rows if r["losses"]] if beaten else [r for r in rows if r["wins"]] if won else rows
    link = [("matchday", "Scout one on Match day")]
    if not rows:
        return Reply("No opponents with names of their own yet. Custom and league matches name the other team "
                     "(on the Dashboard, from your league's rosters); Ranked only says \"ENEMY TEAM\".", "stats")
    if not shown:
        return Reply("Nobody has beaten you yet: " if beaten else "You haven't beaten anyone yet: "
                     + ", ".join(f"**{r['Opponent']}** {r['Record']}" for r in rows) + ".", "stats", links=link)
    listed = ", ".join(f"**{r['Opponent']}** {r['Record']}" for r in shown)
    teams = f"{len(shown)} team{'s' if len(shown) != 1 else ''}"
    lead = (f"{teams} {'has' if len(shown) == 1 else 'have'} beaten you" if beaten else
            f"You've beaten {teams}" if won else f"You've played {teams}")
    return Reply(f"{lead}: {listed}.", "stats", links=link,
                 suggestions=[f"Scout {shown[0]['Opponent']}", "Which opponent is the hardest?"])


def _round_best(question: str, db: StatsDB, vocab: Vocab, q: Query | None) -> Reply:
    """The most kills anyone (or a player) had in one round, and where: "Your most kills in a round: 4, round 7
    on Bank (Sep 30)." Kept to the question's map, operator and dates."""
    kind, key = _who(question, vocab)
    everyone = bool(re.search(r"\b(who|anyone|anybody|everyone|the most kills in a round)\b", _norm(question))) \
        and kind != "player"
    where, params = [], []
    if not everyone:
        if not (key := key if kind == "player" else vocab.me):
            return Reply("I need to know which player is you first: add a match you recorded.", "stats",
                         answered=False)
        where.append("r.player_key = ?")
        params.append(key)
    if q and q.maps:
        where.append(f"m.map IN ({', '.join('?' * len(q.maps))})")
        params += q.maps
    if q and q.operators:
        where.append(f"r.operator IN ({', '.join('?' * len(q.operators))})")
        params += q.operators
    if q and q.since:
        where.append("m.played_at >= ?")
        params.append(q.since)
    if q and q.until:
        where.append("m.played_at < ?")
        params.append(q.until)
    rows = db.query("SELECT r.player_key, r.player, r.round, r.kills, r.operator, m.map, m.played_at "
                    "FROM round_players r JOIN matches m ON m.match_id = r.match_id"
                    + (" WHERE " + " AND ".join(where) if where else "")
                    + " ORDER BY r.kills DESC, m.played_at DESC LIMIT 1", params)
    if not rows or not rows[0]["kills"]:
        return Reply("No kills in a round for that yet.", "stats")
    top = rows[0]
    whose = "Your" if top["player_key"] == vocab.me and not everyone else \
        "The" if everyone else f"{_name(vocab, top['player_key'])}'s"
    by = f" ({'you' if top['player_key'] == vocab.me else top['player']})" if everyone else ""
    as_op = f" as {top['operator']}" if top["operator"] else ""
    ace = " An ace!" if top["kills"] >= 5 else ""
    return Reply(f"{whose} most kills in a round: **{top['kills']}**{by}, round {top['round']} on "
                 f"{top['map'] or 'an unknown map'}{as_op} ({nice_time(top['played_at'])}).{ace}", "stats",
                 suggestions=["How many aces do I have?", "My most kills in a match"])


def _bench(db: StatsDB, vocab: Vocab) -> Reply:
    """"Who should I bench?": your side's players by EPS, lowest first, with the numbers behind it."""
    if not vocab.me:
        return Reply("I need to know which player is you first: add a match you recorded.", "stats", answered=False)
    rows = db.query(
        f"""SELECT MAX(t.player) AS player, {METRICS['matches'].match_sql} AS matches, {METRICS['eps'].match_sql} AS eps,
                   {METRICS['kd'].match_sql} AS kd, {METRICS['kost'].match_sql} AS kost
            FROM match_players t JOIN matches m ON m.match_id = t.match_id
            WHERE EXISTS (SELECT 1 FROM match_players s WHERE s.match_id = t.match_id AND s.player_key = ?
                          AND s.team = t.team)
            GROUP BY t.player_key HAVING COUNT(*) >= 2""", [vocab.me])
    rows = [r for r in rows if r["eps"] is not None]
    if len(rows) < 2:
        return Reply("I need at least two of your side's players with two matches each to compare.", "stats")
    rows.sort(key=lambda r: r["eps"])
    table = [{"Player": r["player"], "Matches": r["matches"], "EPS": round_eps(r["eps"]), "K/D": round(r["kd"], 2),
              "KOST": f"{r['kost']:.0f}%"} for r in rows]
    low = table[0]
    average = round_eps(sum(r["eps"] * r["matches"] for r in rows) / sum(r["matches"] for r in rows))
    return Reply(f"On the numbers, **{low['Player']}** has had the lowest EPS on your side: {low['EPS']} over "
                 f"{low['Matches']} matches (your side's average is {average}). One number isn't the whole story: "
                 f"role, KOST and trades matter too.", "stats", rows=table, columns=list(table[0]),
                 suggestions=[f"Analyze {low['Player']}", f"Is {low['Player']} improving?"], subject=low["Player"])


def _duos(question: str, db: StatsDB, vocab: Vocab) -> Reply:
    kind, key = _who(question, vocab)
    key = key if kind == "player" else vocab.me
    if not key:
        return Reply("Name a player and I'll find who they win most with.", "stats", answered=False)
    rows = db.query(
        """SELECT o.player_key AS key, COUNT(*) AS matches, SUM(me.won = 1) AS wins, SUM(me.won = 0) AS losses
           FROM match_players me JOIN match_players o
             ON o.match_id = me.match_id AND o.team = me.team AND o.player_key != me.player_key
           WHERE me.player_key = ? GROUP BY o.player_key HAVING COUNT(*) >= 2""", [key])
    for r in rows:
        r["rate"] = rate(r["wins"] or 0, (r["wins"] or 0) + (r["losses"] or 0))
    rows = [r for r in rows if r["rate"] is not None]
    rows.sort(key=lambda r: (-r["rate"], -r["matches"]))
    who = "you" if key == vocab.me else _name(vocab, key)
    if not rows:
        return Reply(f"{who.capitalize()} haven't played two matches with the same teammate yet.", "stats")
    best = rows[0]
    table = [{"Teammate": vocab.players.get(r["key"], r["key"]), "Matches": r["matches"],
              "Record": f"{r['wins']}–{r['losses']}", "Win %": fmt(r["rate"], "pct")} for r in rows[:10]]
    return Reply(f"{'You win' if who == 'you' else who + ' wins'} most with **{table[0]['Teammate']}**: "
                 f"{best['wins']}–{best['losses']} ({fmt(best['rate'], 'pct')}) over {best['matches']} matches.",
                 "stats", rows=table, columns=["Teammate", "Matches", "Record", "Win %"],
                 suggestions=[f"Compare me and {table[0]['Teammate']}"])


def _game_guide(entity, db: StatsDB, vocab: Vocab) -> Reply:
    """An operator's or map's guide isn't something it has: say so, and what the stats say about it."""
    lookup = f"How do I do as {entity.display}?" if entity.kind == "operator" else f"How do I do on {entity.display}?"
    answer = ask(lookup, db, vocab=vocab)
    what = "operator guides (gadgets, loadouts, counters)" if entity.kind == "operator" else         "map guides (callouts, strats, setups)"
    text = f"I don't have {what} yet, only what your matches say. "
    text += (f"About **{entity.display}**: {answer.headline}" if answer.ok else
             f"You haven't played {'as' if entity.kind == 'operator' else 'on'} {entity.display} in your stats yet.")
    text += " If a guide would help, press **Report** and the developers can add one."
    return Reply(text, "fallback", answered=False, answer=answer if answer.ok else None, resolved=lookup,
                 suggestions=["Which operators do I play most?" if entity.kind == "operator" else "What's my best map?"])


def _per_match(db: StatsDB, key: str) -> list[dict[str, Any]]:
    """A player's matches, oldest first: EPS, kills, deaths, result and when."""
    return db.query("SELECT m.played_at, m.map, t.kills, t.deaths, t.won, 100.0 * t.rating AS eps FROM match_players t "
                    "JOIN matches m ON m.match_id = t.match_id WHERE t.player_key = ? ORDER BY m.played_at", [key])


def _swing(values: list[float]) -> float:
    """How far values usually are from their average (the standard deviation)."""
    mean = sum(values) / len(values)
    return (sum((v - mean) ** 2 for v in values) / len(values)) ** 0.5


def _subject_key(question: str, vocab: Vocab) -> str | None:
    kind, key = _who(question, vocab)
    return key if kind == "player" else vocab.me


def _ban(question: str, db: StatsDB, vocab: Vocab) -> Reply:
    """Which map to ban (the weakest) or pick (the strongest), from the map pool."""
    kind, key = _who(question, vocab)
    team = key if kind == "team" else _my_team(vocab, db) if kind == "my_team" else None
    player = key if kind == "player" else vocab.me
    players = vocab.rosters[team] if team else [_name(vocab, player)] if player else []
    pool = map_pool(db, players, min_players=min(3, len(players)) if team else 1)
    hint = veto_hint(pool)
    who = team or ("you" if player == vocab.me else _name(vocab, player))
    if not hint:
        return Reply(f"There aren't enough maps played twice or more to say which to pick or ban for {who} yet. The map "
                     "pool on Team Analytics shows each map's record so far.", "stats",
                     links=[("teams", "Map pool on Team Analytics")])
    best, worst = hint
    text = _norm(question)
    picking = bool(re.search(r"\b(pick|picks|first pick)\b", text)) and not re.search(r"\bban\b", text)
    chosen = best if picking else worst
    rows = [{"Map": m["map"], "Maps": m["maps"], "Record": f"{m['maps_won']}–{m['maps_lost']}",
             "Rounds won": fmt(m["round_win"], "pct"), "Attack": fmt(m["attack_win"], "pct"),
             "Defense": fmt(m["defense_win"], "pct")} for m in pool]
    return Reply(f"{'Pick' if picking else 'Ban'} **{chosen['map']}**: {fmt(chosen['round_win'], 'pct')} of rounds won "
                 f"there. Strongest map for {who}: {best['map']} ({fmt(best['round_win'], 'pct')}); weakest: "
                 f"{worst['map']} ({fmt(worst['round_win'], 'pct')}). Only maps played at least twice count.",
                 "stats", rows=rows, columns=list(rows[0]) if rows else [],
                 links=[("teams", "Map pool on Team Analytics")], suggestions=["Heatmap of win rate by map and side"])


_PARTS_OF_DAY = [("Morning", 5, 12), ("Afternoon", 12, 17), ("Evening", 17, 22), ("Late night", 22, 29)]
_WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]


def _when_best(question: str, db: StatsDB, vocab: Vocab) -> Reply:
    """How a player does by time of day, or by day of the week."""
    key = _subject_key(question, vocab)
    if not key:
        return Reply("Name a player and I'll see when they play best.", "stats", answered=False)
    text = _norm(question)
    by_day = bool(re.search(r"\b(which day|what day|weekdays?|weekends?|\w+days|day of the week)\b", text)) and \
        not re.search(r"\b(time of day|morning|afternoon|evening|night)\b", text)
    groups: dict[str, list[dict[str, Any]]] = {}
    for m in _per_match(db, key):
        try:
            when = datetime.strptime(m["played_at"][:19], "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            continue
        if by_day:
            label = _WEEKDAYS[(when.weekday() + 1) % 7]
        else:
            hour = when.hour if when.hour >= 5 else when.hour + 24
            label = next(name for name, start, end in _PARTS_OF_DAY if start <= hour < end)
        groups.setdefault(label, []).append(m)
    rows, scores = [], {}
    for label in (_WEEKDAYS if by_day else [p[0] for p in _PARTS_OF_DAY]):
        ms = groups.get(label)
        if not ms:
            continue
        wins, losses = sum(1 for m in ms if m["won"] == 1), sum(1 for m in ms if m["won"] == 0)
        kd = sum(m["kills"] or 0 for m in ms) / max(1, sum(m["deaths"] or 0 for m in ms))
        scores[label] = sum(m["eps"] or 0 for m in ms) / len(ms)
        rows.append({"When": label, "Matches": len(ms), "Record": f"{wins}–{losses}",
                     "Win %": fmt(rate(wins, wins + losses), "pct"), "K/D": fmt(kd, "ratio"),
                     "EPS": fmt(scores[label], "eps")})
    who = "You" if key == vocab.me else _name(vocab, key)
    if not rows:
        return Reply(f"No matches for {who} yet.", "stats")
    fair = [r for r in rows if r["Matches"] >= 2] or rows
    worst = bool(re.search(r"\b(worst|worse)\b", text)) and len(fair) > 1  # "when do I play worst?"
    best = (min if worst else max)(fair, key=lambda r: scores[r["When"]])
    text = (f"{who} {'play' if who == 'You' else 'plays'} {'worst' if worst else 'best'} {'on' if by_day else 'in the'} "
            f"**{best['When'] + ('s' if by_day else '')}**: EPS {best['EPS']}, K/D {best['K/D']} over {best['Matches']} "
            f"match{'es' if best['Matches'] != 1 else ''}.")
    if len(fair) < 2:
        text += " That's the only time with enough matches to compare: play at other times to see a difference."
    return Reply(text, "stats", rows=rows, columns=list(rows[0]),
                 suggestions=["What time of day do I play best?" if by_day else "Which day do I play best?"])


def _consistency(question: str, db: StatsDB, vocab: Vocab) -> Reply:
    """How much a player's EPS swings from match to match, against their usual teammates'."""
    key = _subject_key(question, vocab)
    if not key:
        return Reply("Name a player and I'll see how consistent they are.", "stats", answered=False)
    keys = [key] + [name.casefold() for name, _ in db.teammates(_name(vocab, key), 6)]
    rows, owner = [], {}
    for k in dict.fromkeys(keys):
        values = [m["eps"] for m in _per_match(db, k) if m["eps"] is not None]
        if len(values) >= 3:
            rows.append({"Player": _name(vocab, k), "Matches": len(values),
                         "Average EPS": round(sum(values) / len(values)), "Swing (±)": round(_swing(values)),
                         "Worst": round(min(values)), "Best": round(max(values))})
            owner[id(rows[-1])] = k
    mine = next((r for r in rows if owner[id(r)] == key), None)
    who = "You" if key == vocab.me else _name(vocab, key)
    if not mine:
        return Reply(f"I need at least 3 matches for {'you' if who == 'You' else who} to say how consistent "
                     f"{'you are' if who == 'You' else 'they are'}.", "stats")
    rows.sort(key=lambda r: r["Swing (±)"])
    swing = mine["Swing (±)"]
    verdict = "very consistent" if swing <= 6 else "fairly consistent" if swing <= 12 else "streaky"
    text = (f"{who} {'are' if who == 'You' else 'is'} **{verdict}**: EPS {mine['Average EPS']} on average, usually "
            f"within ±{swing} (from {mine['Worst']} to {mine['Best']}).")
    if len(rows) > 1:
        text += (f" That's #{rows.index(mine) + 1} of {len(rows)} for steadiness among "
                 f"{'your' if who == 'You' else 'their'} usual teammates.")
    return Reply(text, "stats", rows=rows, columns=list(rows[0]),
                 suggestions=["Rolling average of my EPS", "Analyze my stats"])


def _improving(db: StatsDB, vocab: Vocab, decline: bool = False) -> Reply:
    """Each player's EPS in their earlier matches against their later ones, most improved first."""
    rows = []
    for key, name in vocab.players.items():
        values = [m["eps"] for m in _per_match(db, key) if m["eps"] is not None]
        if len(values) < 6:
            continue
        half = len(values) // 2
        early, late = sum(values[:half]) / half, sum(values[-half:]) / half
        rows.append({"Player": name, "Matches": len(values), "Earlier EPS": round(early), "Recent EPS": round(late),
                     "Change": round(late - early)})
    if not rows:
        return Reply("Nobody has 6 matches yet, which is what I need to compare earlier and recent games.", "stats")
    rows.sort(key=lambda r: -r["Change"])
    top, bottom = rows[0], rows[-1]
    if decline:  # "who's in a slump?": the biggest drop first
        rows.reverse()
        if bottom["Change"] >= 0:
            text = (f"Nobody's slipping: everyone's recent EPS is at or above their earlier matches. "
                    f"{top['Player']} has improved the most ({top['Earlier EPS']} → {top['Recent EPS']}).")
        else:
            text = (f"**{bottom['Player']}** has dropped the most: EPS {bottom['Earlier EPS']} → "
                    f"{bottom['Recent EPS']} ({bottom['Change']:+d}), comparing their earlier half of matches with "
                    f"their recent half.")
        return Reply(text, "stats", rows=rows, columns=list(rows[0]),
                     suggestions=[f"Chart {bottom['Player']}'s EPS over time", f"Analyze {bottom['Player']}"])
    text = (f"**{top['Player']}** has improved the most: EPS {top['Earlier EPS']} → {top['Recent EPS']} "
            f"({top['Change']:+d}), comparing their earlier half of matches with their recent half.")
    if bottom is not top and bottom["Change"] < 0:
        text += f" {bottom['Player']} has dropped the most ({bottom['Earlier EPS']} → {bottom['Recent EPS']})."
    return Reply(text, "stats", rows=rows, columns=list(rows[0]),
                 suggestions=[f"Chart {top['Player']}'s EPS over time", f"Analyze {top['Player']}"])


def _average(question: str, db: StatsDB, vocab: Vocab, now: datetime | None) -> Reply | None:
    """"My average kills per game": a count divided by the matches it's over."""
    q = interpret(re.sub(r"\b(per|a|each|every) (game|match)\b|\baverage\b|\bavg\b|\bon average\b", " ", question,
                         flags=re.I), vocab, now)
    metric = next((m for m in q.metrics if METRICS[m].kind == "count" and m not in ("matches", "rounds")), None)
    if metric is None or q.group:
        return None
    rows = _aggregate(db, q, vocab, [metric, "matches"], None, level=q.level)
    if not rows or not rows[0].get("matches"):
        return None
    r = rows[0]
    per = (r[metric] or 0) / r["matches"]
    mine = q.who == "me" or q.players == [vocab.me]
    who = "You" if mine else {"my_team": "Your team", "everyone": "Everyone"}.get(q.who) or (
        _name(vocab, q.players[0]) if q.players else "They")
    verb = "average" if who in ("You", "Everyone", "They") else "averages"
    whose = "my" if mine else "our" if q.who == "my_team" else f"{who}'s"
    return Reply(f"{who} {verb} **{per:.1f} {METRICS[metric].phrase}** per match ({r[metric]} over {r['matches']} "
                 f"matches).", "stats", suggestions=[f"Chart {whose} {METRICS[metric].phrase} over time"])


# ---------------------------------------------------------------- fallback --

def example_questions(vocab: Vocab, db: StatsDB) -> list[str]:
    """Questions it can answer, to suggest the closest ones."""
    base = suggestions(vocab, db, count=20) + [
        "Analyze my stats", "What should I work on?", "Analyze my team", "Analyze my last match",
        "My win streak", "Who do I win most with?", "When did I last play?", "What is KOST?", "What is EPS?",
        "How do I add my matches?", "Where are my replays?", "My K/D on attack", "Best operators",
        "Who has the most clutches?", "My record in scrims", "Ranked vs unranked win rate",
        "My headshot rate over time", "How many aces do I have?", "My worst map", "Top fraggers"]
    return list(dict.fromkeys(base))


def _closest(question: str, vocab: Vocab, db: StatsDB, n: int = 3) -> list[str]:
    pool = example_questions(vocab, db)
    folded = {fold(q): q for q in pool}
    close = difflib.get_close_matches(fold(question), list(folded), n=n, cutoff=0.3)
    found = [folded[c] for c in close]
    words = set(re.findall(r"[a-z]{4,}", fold(question)))
    for q in pool:  # questions sharing a word with it
        if len(found) >= n:
            break
        if q not in found and words & set(re.findall(r"[a-z]{4,}", fold(q))):
            found.append(q)
    for q in pool:
        if len(found) >= n:
            break
        if q not in found:
            found.append(q)
    return found


def _best_guess(question: str, db: StatsDB, vocab: Vocab, notes: list[str]) -> Reply:
    """Something useful for a question nothing else could read."""
    entities, _ = vocab.find(question)
    if topic := kb.guide(question, any_wording=True):
        return _topic_reply(topic, question)
    text = _norm(question)
    glossary = max(kb.GLOSSARY, key=lambda t: kb._score(t, kb._norm(question)))
    if kb._score(glossary, kb._norm(question)) >= 3 and len(text.split()) <= 4:
        return _topic_reply(glossary, question, "define")
    if entities:  # it knows a name in it: say what it knows about that
        e = entities[0]
        lookup = {"player": f"How is {e.display} doing?", "team": f"How is {e.display} doing?",
                  "map": f"How do I do on {e.display}?", "operator": f"How do I do as {e.display}?"}[e.kind]
        answer = ask(lookup, db, vocab=vocab)
        if answer.ok:
            extra = (" I don't have guides to operators themselves, but" if e.kind == "operator" else
                     " I don't have guides to maps themselves, but" if e.kind == "map" else "")
            return Reply(f"I'm not sure exactly what you're after.{extra} here's what your stats say about "
                         f"**{e.display}**: {answer.headline}", "fallback", answered=False, answer=answer,
                         resolved=lookup, suggestions=_closest(question, vocab, db))
    lines = ["I couldn't work that one out."]
    if notes:
        lines.append(" ".join(notes))
    lines.append("I answer questions about your matches, analyze players and teams, explain stats and show you "
                 "around the app. Here are questions close to yours. If it's something I should know, press "
                 "**Report** and the developers can add it.")
    return Reply(" ".join(lines), "fallback", answered=False, suggestions=_closest(question, vocab, db))


def _topic_reply(topic: kb.Topic, question: str, kind: str = "guide") -> Reply:
    return Reply(f"**{topic.title}**\n\n{topic.text}", kind, links=[(topic.page, f"Open {topic.title}")]
                 if topic.page else [], suggestions=list(topic.follow_ups), question=question)


def _small_talk(text: str) -> Reply | None:
    if _GREETING.search(text) and len(text.split()) <= 4:
        return Reply("Hey! Ask me about your matches, ask me to analyze a player or your team, or ask how to do "
                     "something in the app.", "smalltalk",
                     suggestions=["Analyze my stats", "What's my best map?", "How do I add my matches?"])
    if _HOW_ARE_YOU.search(text):
        return Reply("Doing well, and ready to dig into your matches. What would you like to know?", "smalltalk",
                     suggestions=["Analyze my stats", "My win streak"])
    if _THANKS.search(text) and len(text.split()) <= 6:
        return Reply("Any time. Anything else?", "smalltalk")
    if _BYE.search(text):
        return Reply("Good luck in your next match! I'm here when you need me.", "smalltalk")
    if _JOKE.search(text):
        return Reply("Why do Mute players never get invited to parties? They jam every conversation. …I'll stick to "
                     "stats.", "smalltalk", suggestions=["Analyze my stats"])
    if _YES_NO.match(text):
        return Reply("Got it. Ask me anything about your matches, or pick one of these.", "smalltalk",
                     suggestions=["Analyze my stats", "What should I work on?", "My record this week"])
    return None


# ---------------------------------------------------------- the one entry --

class Asked:
    """One question as it's being answered: what was asked, and what's worked out about it. Each piece
    is worked out when a handler first needs it, so "hi" never opens the stats or reads the question."""

    def __init__(self, question: str, db: StatsDB, vocab: Vocab | None, now: datetime | None, page: str | None):
        self.db, self.now, self.page = db, now, page
        self._vocab = vocab
        self.rephrase(question)

    def rephrase(self, question: str) -> None:
        """Answer it as `question` from here on ("how was last night?" as "how did I do last night")."""
        self.question = question
        self.text = _norm(question)

    @cached_property
    def matches(self) -> int:
        return self.db.summary()["matches"]

    @cached_property
    def vocab(self) -> Vocab | None:
        """The names the stats know; read from them only when there are matches."""
        return (self._vocab or Vocab.from_db(self.db)) if self.matches else self._vocab

    @cached_property
    def q(self) -> Query | None:
        """The question as the Ask engine reads it (None with no matches)."""
        return interpret(self.question, self.vocab, self.now) if self.matches else None

    @cached_property
    def stats_kind(self) -> bool:
        return self.q is not None and self.q.kind in ("rank", "trend", "compare", "count", "value")

    @cached_property
    def clean_metrics(self) -> list:
        """The stats it names, with the names of players, maps and so on taken out."""
        return _find_metrics(_clean(self.question, [])) if self.matches else []

    @cached_property
    def context(self) -> bool:
        """Whether it says whose stats or which matches: then "what is KOST?" wants a number."""
        q = self.q
        return bool(q and (q.players or q.team or q.won is not None or q.since or q.maps or q.side or q.operators
                           or q.match_type or q.tag or q.stage or q.events or q.last_matches)) or bool(_STATS_CONTEXT.search(self.text))

    @cached_property
    def who(self) -> tuple[str | None, str | None]:
        return _who(self.question, self.vocab) if self.matches else (None, None)

    @cached_property
    def asking(self) -> str:
        """The text without "tell me" / "show me": the "me" asking isn't whose stats."""
        return re.sub(r"\b(tell|show|give|get) me\b", " ", self.text)


# Each handler answers one kind of question, or returns None to let the next one try. HANDLERS
# tries them in order; the order matters ("what is KOST?" is a definition, "what is my KOST?" a stat).

def _on_empty(a: Asked) -> Reply | None:
    if not a.question:
        return Reply("Ask me anything about your matches, or how to use the app.", "empty", answered=False)


def _on_small_talk(a: Asked) -> Reply | None:
    return _small_talk(a.text)


def _on_arithmetic(a: Asked) -> Reply | None:
    value = _arithmetic(a.question)
    return None if value is None else Reply(f"**{value:g}**", "smalltalk")


def _on_this_page(a: Asked) -> Reply | None:
    if re.search(r"\b(this page|this tab|here|current page)\b", a.text) and a.page and (t := kb.page_topic(a.page)):
        return _topic_reply(t, a.question)


def _rephrase_how_was(a: Asked) -> None:
    """ "How was last night?" is asked as "how did I do last night" (never answers by itself)."""
    if m := _HOW_WAS.match(a.text):
        period = m.group("period")
        a.rephrase(f"how did I do {'in ' if re.fullmatch(_MONTH, period) else ''}{period}")


def _on_open_page(a: Asked) -> Reply | None:
    """ "Open the players page": what's there, and a link."""
    if _OPEN_PAGE.search(a.text) and (topic := kb.guide(a.question, any_wording=True)) and topic.page:
        return _topic_reply(topic, a.question)


def _on_schedule(a: Asked) -> Reply | None:
    """Match day has the schedule; the stats don't."""
    if _SCHEDULE.search(a.text):
        return _topic_reply(kb.topic("matchday"), a.question)


def _on_define(a: Asked) -> Reply | None:
    """A stat explained: "what is KOST?" (not "what is my KOST?")."""
    if (topic := kb.define(a.question)) and not (_ME.search(a.text) or a.context):
        reply = _topic_reply(topic, a.question, "define")
        reply.suggestions = [f"My {topic.title} over time" if topic.key in METRIC_WORDS else "Analyze my stats"]
        return reply


def _on_recap(a: Asked) -> Reply | None:
    """A session's recap: "how did I do last night?" (not the time of day, nor "where's the session recap?").
    A teammate named ("how did Typhoon do last night?") is their numbers, from Ask."""
    kind, key = a.who
    if a.matches and _RECAP.search(a.text) and not _HOW_TO.search(a.text) and (kind != "player" or key == a.vocab.me):
        return _session_recap(a.db, a.vocab)


def _on_app_guide(a: Asked) -> Reply | None:
    """The app: "how do I add my matches?" (but "how many kills do I have" is a stat)."""
    if (topic := kb.guide(a.question)) and (topic.key in ("about", "privacy") or not (
            a.stats_kind and (a.clean_metrics or a.q.kind in ("rank", "compare", "count")))):
        return _topic_reply(topic, a.question)


def _on_nothing_yet(a: Asked) -> Reply | None:
    """No matches in the stats: how to add them."""
    if not a.matches and (_ANALYZE.search(a.text) or a.q is None):
        reply = _topic_reply(kb.topic("load"), a.question)
        reply.text = "There are no matches in your stats yet, so there's nothing to look at. " + reply.text
        return reply


def _on_chart(a: Asked) -> Reply | None:
    """A chart: "chart my K/D over time", "pie of the operators I play" ("how do charts work?" is the guide)."""
    if _CHART.search(a.text) and not kb.guide(a.question):
        return chart_reply(a.question, a.db, a.vocab, a.now)


def _on_scout(a: Asked) -> Reply | None:
    """ "Scout Metro Tech", not "tell me about my stats against them"."""
    q = a.q
    if _SCOUT.search(a.text) and q and len(q.opponents) == 1 and not a.clean_metrics and not _ME.search(a.asking) \
            and not re.search(r"\bstats\b", a.text):
        report = scouting.scout(a.db, q.opponents[0])
        return Reply(report.headline, "stats", rows=report.ours, columns=list(report.ours[0]) if report.ours else [],
                     links=[("matchday", "Their full scouting report on Match day")],
                     suggestions=[f"My stats vs {report.opponent}", "Which opponent is the hardest?"])


def _on_goals(a: Asked) -> Reply | None:
    """ "How am I doing on my goals?" """
    if _GOALS.search(a.text) and a.matches and not kb.guide(a.question):
        return _goals(a.question, a.db, a.vocab)


def _on_analysis(a: Asked) -> Reply | None:
    """ "Analyze my team", "what should I work on?" (but "analyze my KD trend" is a trend)."""
    if _ANALYZE.search(a.text) and not (a.stats_kind and a.clean_metrics and a.q.kind in ("trend", "rank")):
        return _analysis(a.question, a.db, a.vocab)


def _on_streak(a: Asked) -> Reply | None:
    if _STREAK.search(a.text):
        return _streaks(a.question, a.db, a.vocab)


def _on_situation(a: Asked) -> Reply | None:
    """ "Our post-plant win rate" too: it names a stat, but one only rounds can tell."""
    if _SITUATION.search(a.text):
        return _situations(a.text, a.db, a.vocab, a.q)


def _on_bench(a: Asked) -> Reply | None:
    if _BENCH.search(a.text):
        return _bench(a.db, a.vocab)


def _on_opponents(a: Asked) -> Reply | None:
    if _OPPONENTS.search(a.text) and not _HOW_TO.search(a.text):
        return _opponents(a.text, a.db, a.vocab)


def _on_round_best(a: Asked) -> Reply | None:
    if _ROUND_BEST.search(a.text) and not _ROUND_RESULT.search(a.text) and not _HOW_TO.search(a.text):
        return _round_best(a.question, a.db, a.vocab, a.q)


def _on_last_played(a: Asked) -> Reply | None:
    """ "When did I last play?", "how did my last match go?" (not "my last 5 matches")."""
    one_last = _LAST_RESULT.search(a.text) and not re.search(
        r"\blast (\d+|two|three|four|five|six|seven|eight|nine|ten)\b", a.text) and not (a.q and a.q.operators)
    if one_last or _LAST_PLAYED.search(a.text):
        return _last_played(a.question, a.db, a.vocab, q=a.q)


def _on_first_played(a: Asked) -> Reply | None:
    if _FIRST_PLAYED.search(a.text) and not a.clean_metrics:
        return _last_played(a.question, a.db, a.vocab, first=True, q=a.q)


def _on_duo(a: Asked) -> Reply | None:
    if _DUO.search(a.text):
        return _duos(a.question, a.db, a.vocab)


def _on_pick(a: Asked) -> Reply | None:
    """ "What should we pick?" on a map is asked as "my best operators"."""
    if _BAN_LOOSE.search(a.text) and (_NOT_MAPS.search(a.text) or (a.q and a.q.maps)) and a.matches:
        picks = re.sub(r"\bwhat (should|do) (we|i) pick\b|\bpick (suggestions?|advice|ideas?)\b", "my best operators",
                       a.question, flags=re.I)
        if picks != a.question:
            return answer_anything(picks, a.db, vocab=a.vocab, now=a.now, page=a.page)


def _on_ban(a: Asked) -> Reply | None:
    if _BAN.search(a.text) or (_BAN_LOOSE.search(a.text) and not _NOT_MAPS.search(a.text) and not (a.q and a.q.maps)):
        return _ban(a.question, a.db, a.vocab)


def _on_improving(a: Asked) -> Reply | None:
    if _IMPROVING.search(a.text):
        return _improving(a.db, a.vocab, decline=bool(_DECLINE.search(a.text)))


def _on_consistent(a: Asked) -> Reply | None:
    if _CONSISTENT.search(a.text):
        return _consistency(a.question, a.db, a.vocab)


def _on_time_of_day(a: Asked) -> Reply | None:
    if _TIME_OF_DAY.search(a.text) and not (a.q and a.q.since):
        return _when_best(a.question, a.db, a.vocab)


def _on_average(a: Asked) -> Reply | None:
    if _AVERAGE.search(a.text) and a.clean_metrics:
        return _average(a.question, a.db, a.vocab, a.now)


def _on_game_guide(a: Asked) -> Reply | None:
    """ "How do I play Thermite?", "tips for Bank": the game, with your own numbers."""
    if _GAME_GUIDE.search(a.text) and (ops := [e for e in a.vocab.find(a.question)[0] if e.kind in ("operator", "map")]):
        return _game_guide(ops[0], a.db, a.vocab)


def _ask_or_guess(a: Asked) -> Reply:
    """Anything the Ask engine answers; else a best guess. Always answers, so it comes last."""
    answer = ask(a.question, a.db, now=a.now, vocab=a.vocab)
    if not (answer.ok or (answer.understood and answer.query and answer.query.kind != "unknown")):
        return _best_guess(a.question, a.db, a.vocab, answer.notes)
    reply = Reply(answer.headline, "stats", answered=True, answer=answer, suggestions=_next_questions(answer, a.vocab))
    q = answer.query
    if answer.ok and q and q.kind == "compare" and q.compare == "player" and len(q.players) == 2:
        reply.links.append(("players", "See them side by side on Players", {"player": q.players[0], "vs": q.players[1]}))
    elif answer.ok and q and q.kind == "summary" and not q.group:  # "tell me about Sacri", "my profile"
        key = q.players[0] if q.who == "players" and len(q.players) == 1 else a.vocab.me if q.who == "me" else None
        if key:
            reply.links.append(("players", "Full profile on Players", {"player": key}))
    return reply


HANDLERS = (
    _on_empty, _on_small_talk, _on_arithmetic, _on_this_page, _rephrase_how_was, _on_open_page, _on_schedule,
    _on_define, _on_recap, _on_app_guide, _on_nothing_yet, _on_chart, _on_scout, _on_goals, _on_analysis,
    _on_streak, _on_situation, _on_bench, _on_opponents, _on_round_best, _on_last_played, _on_first_played,
    _on_duo, _on_pick, _on_ban, _on_improving, _on_consistent, _on_time_of_day, _on_average, _on_game_guide,
)


def answer_anything(question: str, db: StatsDB, *, vocab: Vocab | None = None, now: datetime | None = None,
                    page: str | None = None) -> Reply:
    """An answer to anything: the first of HANDLERS that answers, else the Ask engine or a best guess."""
    asked = Asked((question or "").strip(), db, vocab, now, page)
    reply = next((r for handler in HANDLERS if (r := handler(asked)) is not None), None) or _ask_or_guess(asked)
    reply.question = asked.question
    return reply


def chart_reply(question: str, db: StatsDB, vocab: Vocab, now: datetime | None = None) -> Reply:
    """A chart of what was asked for."""
    spec = chart_engine.parse(question, vocab, now)
    chart = chart_engine.build(spec, db, vocab)
    if not chart.ok:
        return Reply(f"I couldn't draw that: {' '.join(chart.notes)}", "chart", answered=False,
                     links=[("charts", "Build it on Charts")])
    return Reply(f"**{chart.title}**. {chart_engine.describe(chart)}", "chart", chart=chart,
                 links=[("charts", "Open on Charts to change it")],
                 suggestions=["Pie of the operators I play", "Heatmap of win rate by map and side"])


def _with_question(reply: Reply, question: str) -> Reply:
    reply.question = question
    return reply


def _next_questions(answer: Answer, vocab: Vocab) -> list[str]:
    """What to ask next after a stats answer."""
    q = answer.query
    if q is None:
        return []
    out = []
    if q.kind == "summary" and q.who in ("me", "players"):
        mine = q.who == "me" or q.players == [vocab.me]
        out.append("Analyze my stats" if mine else f"Analyze {vocab.players.get(q.players[0], '')}")
    trendable = [m for m in q.metrics if m not in ("matches", "rounds", "wins", "losses")]
    whose = "my" if q.who == "me" or q.players == [vocab.me] else         f"{vocab.players.get(q.players[0], q.players[0])}'s" if q.who == "players" and len(q.players) == 1 else         f"{q.team}'s" if q.who == "team" and q.team else "our" if q.who == "my_team" else None
    if q.kind != "trend" and trendable and whose:
        out.append(f"How has {whose} {METRICS[trendable[0]].phrase} changed over time?")
    if q.group != "map":
        out.append("What about on defense?" if q.side != "defense" else "What about on attack?")
    return out[:3]


# ------------------------------------------------------------ conversation --

class Conversation:
    """A chat: replies that remember what came before, so follow-ups work. `state` is any dict that
    survives between messages (the Session keeps it)."""

    def __init__(self, state: dict[str, Any] | None = None):
        self.state = state if state is not None else {}

    def reply(self, message: str, db: StatsDB, *, page: str | None = None, now: datetime | None = None) -> Reply:
        message = (message or "").strip()
        last = self.state.get("last_question")
        if last and _WHY.match(message):
            return Reply(self.state.get("last_why") or "That came straight from the matches in your stats.",
                         "smalltalk", question=message)
        if last and _MORE.match(message):
            return Reply("Here's the full answer on the Ask page, with a table and a chart.", "smalltalk",
                         links=[("ask", "Open it on Ask")], question=message, resolved=last)
        vocab = Vocab.from_db(db) if db.summary()["matches"] else None
        resolved = self.resolve(message, vocab) if vocab else message
        reply = answer_anything(resolved, db, vocab=vocab, now=now, page=page)
        if resolved != message:
            reply.question, reply.resolved = message, resolved
        if reply.kind in ("stats", "analysis") and reply.answered:
            self.state["last_question"] = resolved
            if reply.answer and reply.answer.understood:
                notes = " ".join(reply.answer.notes)
                self.state["last_why"] = (f"I looked up {reply.answer.understood[:1].lower()}"
                                          f"{reply.answer.understood[1:]}, from the matches in your stats."
                                          + (f" {notes}" if notes else ""))
            else:
                self.state["last_why"] = "It's worked out from every match in your stats, measured against the " \
                                         "average of every player in your stats."
            if vocab:
                found, _ = vocab.find(resolved)
                person = next((e for e in found if e.kind == "player"), None)
                answer = reply.answer
                top = answer.rows[0].get("Player") if answer and answer.ok and answer.rows and answer.query and \
                    answer.query.kind == "rank" and answer.query.group == "player" else None
                if person and person.value == vocab.me:  # "compare me and Paltry": "him" is Paltry, not you
                    person = next((e for e in found if e.kind == "player" and e.value != vocab.me), person)
                # "who should I bench?" then "analyze him": the player the answer named, before the one asked about
                if subject := reply.subject or top or (person.display if person else None):
                    self.state["last_player"] = subject
                # "it", "that map": the map or operator the answer named ("your best map is Bank"), or the question did
                columns = {"map": "Map", "operator": "Operator", "opponent": "Opponent"}
                named = answer.rows[0].get(columns[answer.query.group]) if answer and answer.ok and answer.rows \
                    and answer.query and answer.query.kind == "rank" and answer.query.group in columns else None
                thing = next((e.display for e in found if e.kind in columns), None)
                if named or thing:
                    self.state["last_thing"] = named or thing
        return reply

    def resolve(self, message: str, vocab: Vocab) -> str:
        """A follow-up read as a whole question: "and Paltry?" after "my K/D on Bank" is "Paltry K/D on Bank"."""
        last = self.state.get("last_question")
        if (name := self.state.get("last_player")) and _PRONOUNS.search(message):
            message = _PRONOUNS.sub(lambda m: f"{name}'s" if m.group(1).lower() in ("his", "her", "their", "hers",
                                                                                     "theirs") else name, message)
        if (thing := self.state.get("last_thing")) and _IT.search(message):
            message = _IT.sub(lambda m: f"{m.group(1)} {thing}" if m.group(1) else thing, message)
        if not last:
            return message
        opener = _FOLLOW_UP.match(message) or re.search(r"\binstead\b", message, re.I)
        rest = message[opener.end():] if opener and opener.start() == 0 else message
        rest = re.sub(r"\s*\binstead\b", "", rest, flags=re.I)
        alone = interpret(rest, vocab)
        short = len(_norm(rest).split()) <= 4
        if not opener and not (short and alone.kind in ("unknown", "summary") and not _ANALYZE.search(_norm(rest))):
            return message
        if opener is None and alone.kind == "summary" and (alone.players or alone.team):
            return message  # "Paltry" on its own: how they're doing
        if opener is None and kb.guide(rest):
            return message  # "is it safe?": a question about the app, not about the last answer
        entities, _ = vocab.find(rest)
        if _ANALYZE.search(_norm(last)) and not _ANALYZE.search(_norm(rest)) and alone.kind not in ("unknown", "summary"):
            # "analyze Kanto" then "and his worst map?": a question of its own about the same player, not the analysis again
            rest = rest.rstrip("?!. ")
            subject = next((last[e.start:e.end] for e in vocab.find(last)[0] if e.kind in ("player", "team")), None)
            if subject and not any(e.kind in ("player", "team") for e in entities) \
                    and not re.search(r"\b(my|me|i|our|we|us|mine)\b", rest, re.I):
                return f"{subject} {re.sub(r'^(their|his|her)\s+', '', rest, flags=re.I)}"
            return rest
        base = last
        if any(e.kind in ("player", "team") for e in entities):  # a new subject replaces "my"
            base = re.sub(r"\b(my|me|i|our|we|us|mine|i'm|im)\b", " ", base, flags=re.I)
            for e in vocab.find(last)[0]:
                if e.kind in ("player", "team"):
                    base = base.replace(last[e.start:e.end], " ")
        for kind in ("opponent", "map", "operator"):  # "what about against Harbor State?": instead of Metro Tech
            if any(e.kind == kind for e in entities):
                for e in vocab.find(last)[0]:
                    if e.kind == kind:  # the name and the word before it: "on Bank", "vs Metro Tech"
                        base = re.sub(r"(\b(vs|versus|against|on|as)\s+)?" + re.escape(last[e.start:e.end]), " ", base,
                                      flags=re.I)
        superlative = r"\b(best|worst|hardest|easiest|toughest|strongest|weakest|highest|lowest|most|least|top|bottom)\b"
        only = re.fullmatch(r"(?:(?:my|our|the|your|his|her|their)\s+)?" + superlative + r"(?:\s+one)?",
                            rest.rstrip("?!. ").strip(), re.I)
        if only and re.search(superlative, last, re.I):  # "and my worst?" after "my best map": "my worst map"
            return re.sub(superlative, only.group(1).lower(), last, count=1, flags=re.I)
        if re.search(superlative, rest, re.I):  # "and the easiest?" after "the hardest"
            base = re.sub(superlative, " ", base, flags=re.I)
        if _find_metrics(_clean(rest, entities)):  # a new stat replaces the old one
            for phrase in sorted((p for ps in METRIC_WORDS.values() for p in ps), key=len, reverse=True):
                base = re.sub(r"\b" + re.escape(phrase) + r"\b", " ", base, flags=re.I)
            base = re.sub(r"\bk\s*/\s*d\b", " ", base, flags=re.I)
        rest = rest.rstrip("?!. ")
        return re.sub(r"\s+", " ", f"{rest} {base}" if entities else f"{base.rstrip('?!. ')} {rest}").strip()


# --------------------------------------------------------- page suggestions --

PAGE_STARTERS: dict[str, list[str]] = {
    "dashboard": ["Analyze my last match", "How do I add my matches?", "What is EPS?"],
    "ask": ["Analyze my stats", "What should I work on?", "My win streak"],
    "charts": ["Chart my K/D over time", "Pie of the operators I play", "Heatmap of win rate by map and side"],
    "history": ["Show my last 5 matches", "My record in scrims", "When did I last play?"],
    "teams": ["Analyze my team", "Who do I win most with?", "What's my best map?"],
    "operators": ["My best operators", "Which operators do I play most?", "My K/D on attack"],
    "matchday": ["Analyze my team", "What's my best map?", "How does match day work?"],
    "board": ["How does the team board work?", "Analyze my team", "What's my best map?"],
    "team": ["How does the team hub work?", "Analyze my team"],
    "league": ["How do I pick my team?", "Analyze my team"],
    "theme": ["How do I change the colors?", "Analyze my stats"],
    "download": ["Where are my replays?", "Is it safe to use?", "How do updates work?"],
}


def starters(page: str | None) -> list[str]:
    """Questions to offer when the chat opens on a page."""
    return PAGE_STARTERS.get(page or "", ["Analyze my stats", "What can you do?", "How do I add my matches?"])
