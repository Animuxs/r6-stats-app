"""
assistant_tasks.py
==================
Simple things the assistant does for you when asked, besides answering:

    open a page        "take me to Team Analytics", "open Match History" (assistant.py's open-page answer)
    open a match       "open my last match", "show my last match on Bank": on the Dashboard
    match types        "mark my last match as a scrim", "my last 3 matches were playoffs", "set tonight's matches
                       to game day", "this match was a semifinal" (on the Dashboard: the match shown)
    notes              "add a note to my last match: work on retakes"
    goals              "set my K/D goal to 1.2", "set a goal of 60% KOST"
    the app            "show me the tour", "start the demo season", "leave the demo", "clear the chat",
                       "dock left", "undock", "check for updates"
    how it looks       "make the text bigger", "smaller text", "turn on high contrast", "use colorblind colors",
                       "turn off animations" (Display & accessibility: display_settings.py)

read() turns a message into what to say and a task (a plain dict, so the chat can keep it), or None when the
message isn't one of these. The chat panel (assistant_ui.py) carries a task out with run(): straight away when it
only moves around the app, or once its button is pressed when it changes your stats (a match's type, a note, a
goal), so a misread message changes nothing. Nothing here is sent anywhere.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

from ask_engine import METRICS, Vocab, fmt, fold
from stats_db import STAGES, StatsDB, nice_time
from ui import md

# what's typed before a task, politely: "can you mark my last match as a scrim please"
_POLITE = re.compile(r"^(?:(?:hey|ok|okay|yo)[, ]+)?(?:(?:can|could|would|will) you |please |pls |plz |i want to |"
                     r"i'd like to |let's |lets |help me )+|[ ,]*(?:please|pls|plz|thanks|thank you)[.!?]*$",
                     re.IGNORECASE)
_QUESTION = re.compile(r"^(how|what|whats|what's|who|whos|which|did|do|does|is|was|were|are|when|where|why|should)\b")
_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
            "ten": 10}
# which matches: "my last match", "the last 3 games", "tonight's matches", "this match"
_WHICH = re.compile(
    r"(?:(?:my|our|the) )?(?:(?P<last>last|latest|most recent|previous|newest)(?: (?P<n>\d+|" + "|".join(_NUMBERS)
    + r"))? (?P<what>matches|match|games|game|maps|map)|(?P<day>today|tonight|yesterday|last night)'?s? "
    r"(?:matches|match|games|game|maps)|(?:(?:the|my|our) )?(?:matches|games|maps) (?:from |of )?"
    r"(?P<day2>today|tonight|yesterday|last night)|(?P<this>this|that|the current) (?:match|game|map))")
_NIGHT = timedelta(hours=5)  # before 5 AM is the evening before (as Match History groups them)

# a match type in a message, longest first so "game day" isn't "game"
_TYPES = {"game days": "Game day", "game day": "Game day", "gameday": "Game day", "game-day": "Game day",
          "league match": "Game day", "league game": "Game day", "official": "Game day", "scrims": "Scrim",
          "scrimmage": "Scrim", "scrim": "Scrim", "practice": "Practice", "ranked": "Ranked", "casual": "Casual"}
_STAGES = {"preseason": "Preseason", "pre-season": "Preseason", "regular season": "Regular season",
           "group stage": "Group stage", "groups": "Group stage", "round robin": "Round robin",
           "swiss stage": "Swiss stage", "swiss": "Swiss stage", "play-ins": "Play-ins", "play ins": "Play-ins",
           "playins": "Play-ins", "round of 16": "Playoffs: Round of 16", "ro16": "Playoffs: Round of 16",
           "quarterfinals": "Playoffs: Quarterfinals", "quarterfinal": "Playoffs: Quarterfinals",
           "quarter finals": "Playoffs: Quarterfinals", "quarters": "Playoffs: Quarterfinals",
           "semifinals": "Playoffs: Semifinals", "semifinal": "Playoffs: Semifinals",
           "semi finals": "Playoffs: Semifinals", "semis": "Playoffs: Semifinals",
           "third place": "Playoffs: Third place", "3rd place": "Playoffs: Third place",
           "grand finals": "Playoffs: Finals", "grand final": "Playoffs: Finals", "finals": "Playoffs: Finals",
           "final": "Playoffs: Finals", "playoffs": "Playoffs", "playoff": "Playoffs"}
assert set(_STAGES.values()) <= set(STAGES)
# asked to set: "mark my last match as a scrim", "my last 3 matches were playoffs" (not "count my kills in ranked
# in my last match", nor "my record in my last 5 matches": those are stats)
_SET = re.compile(r"^(mark|set|label|tag|change|call|put|make)\b|\b(was|were|is|are)( all| both)?( an?| the| our| my)? "
                  r"(?=" + "|".join(re.escape(w) for w in sorted({**_TYPES, **_STAGES}, key=len, reverse=True)) + r")")

# goals: the stat's names, as Players offers them (player_profile.GOAL_STATS)
_GOAL_WORDS = {"k/d": "kd", "kd": "kd", "k d": "kd", "kill death": "kd", "eps": "eps", "rating": "eps",
               "kpr": "kpr", "kills per round": "kpr", "headshot %": "hs", "headshots": "hs", "headshot": "hs",
               "hs %": "hs", "hs": "hs", "kost": "kost", "survival": "survival", "entry": "entry",
               "win rate": "win_rate", "win %": "win_rate", "deaths per round": "dpr", "dpr": "dpr",
               "clutches": "clutches", "trade kills": "trade_kills", "trades": "trade_kills"}
_STAT = "|".join(re.escape(w) for w in sorted(_GOAL_WORDS, key=len, reverse=True))
_GOAL = re.compile(rf"^(?:set |make |add )?(?:(?P<who>my|[\w .-]+?'s) |a |the )?(?:(?P<stat>{_STAT}) goal|goal)"
                   rf"(?: for (?:my )?(?P<stat2>{_STAT}))?(?: to| of| at| =|:| is)? (?P<n>\d+(?:\.\d+)?) ?%?"
                   rf"(?: (?:for )?(?P<stat3>{_STAT}))?$|^my (?P<stat4>{_STAT}) goal is (?P<n2>\d+(?:\.\d+)?) ?%?$")

_NOTE = re.compile(r"^(?:add|write|save|put|leave|make|attach|take)? ?(?:a |this )?note (?:to|on|for|about) "
                   r"(?P<which>.+?) ?(?::|-|—|,|saying|that says|that) ?(?P<text>.+)$", re.IGNORECASE | re.DOTALL)
_OPEN_MATCH = re.compile(r"^(?:open|pull up|bring up|load|go to|take me to|replay) (?P<which>.+?)"
                         r"(?: on (?P<map>(?!the dashboard)[a-z' ]+?))?(?: on the dashboard| in the dashboard)?$|"
                         r"^show(?: me)? (?P<which2>.+?)(?: on (?P<map2>(?!the dashboard)[a-z' ]+?))? "
                         r"(?:on|in) the dashboard$")
_TOUR = re.compile(r"\b(show|take|give|start|open|run|play|do|redo|restart|see)\b.*\b(tour|tutorial|walkthrough|"
                   r"walk through|intro|introduction|onboarding)\b|^(tour|tutorial|walkthrough)$")
_DEMO_ON = re.compile(r"^(?:start|try|open|turn on|load|show me|use|enter|switch to) (?:the |a )?demo(?: season)?$")
_DEMO_OFF = re.compile(r"^(?:leave|exit|stop|close|end|turn off|quit|get out of) (?:the )?demo(?: season)?$")
_CLEAR = re.compile(r"^(?:clear|reset|wipe|erase|delete) (?:the |this |our |my )?(?:chat|conversation|history of the "
                    r"chat|messages)$|^(?:start over|new conversation|new chat)$")
_DOCK = re.compile(r"^(?:dock|snap|pin)(?: the app| the window| this| it)?(?: to)?(?: the)? (?P<edge>left|right)"
                   r"(?: side| edge)?(?: of the screen)?$|^(?P<undock>undock|un-dock)(?: the app| the window| it)?$")
_UPDATES = re.compile(r"\b(check for (an )?updates?|is there an? (update|newer version|new version)|any updates?|"
                      r"update the app|update (this|the) app|get the (latest|newest) version|(is|am i on) the latest "
                      r"version|newest version|latest version|(get|try|install|download) the beta|is there a beta|"
                      r"beta version)\b")

# how the app looks (display_settings.py): a bigger or smaller text, contrast, colours for colour blindness, motion
_TEXT = r"(?:text|font|fonts|writing|words|letters|everything)(?: size)?"
_BIGGER = re.compile(rf"^(?:make |set |turn |change )?(?:the |my |all the )?{_TEXT} (?:a (?:bit|little|lot) |much )?"
                     rf"(?P<a>bigger|larger|smaller)$|^(?P<b>bigger|larger|smaller) {_TEXT}$|"
                     rf"^(?P<c>increase|decrease) (?:the )?{_TEXT}$|^zoom (?P<d>in|out)$")
_OFF = r"(?:turn off|switch off|disable|stop|no more|get rid of|remove)"
_ON = r"(?:turn on|switch on|enable|use|start|give me|i need|switch to|go to)"
_CONTRAST = re.compile(rf"^(?:(?P<off>{_OFF}|normal|standard|less|lower)|{_ON})? ?(?:the )?(?:high |higher |more )?"
                       r"contrast(?: mode)?(?: (?P<off2>off)| on)?$")
_COLORBLIND = re.compile(rf"^(?:(?P<off>{_OFF})|{_ON})? ?(?:the )?(?:colou?r ?blind(?:ness)?|cvd)(?: friendly| safe|"
                         r"-friendly|-safe)?(?: colou?rs| mode| palette)?(?: (?P<off2>off)| on)?$")
_MOTION = re.compile(rf"^(?:(?P<off>{_OFF}|reduce|less|fewer)|{_ON}|more)? ?(?:the |all )?(?:animations?|motion|"
                     r"transitions?)(?: (?P<off2>off)| on)?$")

# offline mode (connections.py): "go offline", "turn off offline mode", "go back online"
_OFFLINE = re.compile(rf"^(?:(?P<off>{_OFF}|leave|exit|quit)|{_ON}|go|stay|work)? ?(?:the )?offline(?: mode)?"
                      r"(?: (?P<off2>off)| on)?$|^(?P<online>go|go back|come back|get back|back) online$")


def _display(text: str) -> tuple[str, dict[str, Any]] | None:
    """A change to how the app looks, asked for: what to say and the task, or None (for a word on its own too:
    "contrast" asks what it is)."""
    if " " not in text:
        return None
    if m := _BIGGER.match(text):
        way = next(g for g in m.groups() if g)
        bigger = way in ("bigger", "larger", "increase", "in")
        return (f"Making the text {'bigger' if bigger else 'smaller'}.",
                {"do": "display", "changes": {"text": 1 if bigger else -1}, "label": "Text size"})
    for pattern, setting, on, off, said in (
            (_CONTRAST, "contrast", "High", "Standard", ("Turning on high contrast.", "Back to standard contrast.")),
            (_COLORBLIND, "results", "Blue and orange", "Green and red",
             ("Showing a win and a loss in blue and orange, which stay apart for red-green colour blindness.",
              "Back to green and red for a win and a loss.")),
            (_MOTION, "motion", True, False, ("Turning animations on.", "Turning animations off."))):
        if m := pattern.match(text):
            stop = bool(m.group("off") or m.group("off2"))
            return said[stop], {"do": "display", "changes": {setting: off if stop else on}, "label": "Display"}
    return None


def _offline(text: str) -> tuple[str, dict[str, Any]] | None:
    """Offline mode turned on or off, asked for: what to say and the task, or None ("offline" on its own asks
    what it is)."""
    if " " not in text or not (m := _OFFLINE.match(text)):
        return None
    on = not (m.group("off") or m.group("off2") or m.group("online"))
    return ("Turning on offline mode: nothing goes online until you turn it off." if on else
            "Turning off offline mode.", {"do": "offline", "on": on, "label": "Offline mode"})


def _clean(question: str) -> str:
    text = re.sub(r"\s+", " ", fold(question)).strip().rstrip(".!?")
    return _POLITE.sub("", _POLITE.sub("", text)).strip()


def _plural(n: int, one: str) -> str:
    return f"{n} {one}{'es' if one.endswith('ch') and n != 1 else 's' if n != 1 else ''}"


# ---------------------------------------------------------------- matches --

def _matches(db: StatsDB, which: re.Match, here: str | None, map_name: str | None = None,
             now: datetime | None = None) -> tuple[list[dict[str, Any]], str] | None:
    """The matches a _WHICH phrase means, newest first, and how to say them ("your last match"); None when it's
    "this match" off the Dashboard."""
    rows = db.query("SELECT match_id, source, played_at, map, score0, score1 FROM matches"
                    f"{' WHERE map = ? COLLATE NOCASE' if map_name else ''} ORDER BY played_at DESC, match_id",
                    [map_name] if map_name else [])
    on = f" on {map_name.title()}" if map_name else ""
    if which.group("this"):
        if not here:
            return None
        return [r for r in rows if r["match_id"] == here], "this match"
    if day := which.group("day") or which.group("day2"):
        evening = ((now or datetime.now()) - _NIGHT).date() - timedelta(days=day in ("yesterday", "last night"))
        found = [r for r in rows if _evening(r["played_at"]) == evening]
        return found, f"{day}'s matches{on}"
    n = which.group("n")
    if not n and which.group("what") in ("matches", "games", "maps") and rows:  # "my last matches": that evening's
        evening = _evening(rows[0]["played_at"])
        found = [r for r in rows if _evening(r["played_at"]) == evening]
        return found, (f"your last {_plural(len(found), 'match')}" if len(found) > 1 else "your last match") + on
    count = max(1, min(int(n) if n and n.isdigit() else _NUMBERS.get(n or "", 1), 50))
    return rows[:count], (f"your last {_plural(count, 'match')}" if count > 1 else "your last match") + on


def _evening(stamp: str | None):
    """The evening a match was played (one started before 5 AM is the evening before's), or None."""
    try:
        return (datetime.strptime(stamp or "", "%Y-%m-%d %H:%M:%S") - _NIGHT).date()
    except ValueError:
        return None


def _describe(rows: list[dict[str, Any]]) -> str:
    """ "Bank · Sep 25, 10:55 PM · 7–3" for one match, "Sep 24 to Sep 25" for more."""
    if len(rows) == 1:
        r = rows[0]
        score = f"{r['score0']}–{r['score1']}" if r["score0"] is not None and r["score1"] is not None else ""
        return " · ".join(x for x in (r["map"] or "", nice_time(r["played_at"]), score) if x)
    days = [nice_time(r["played_at"]).split(",")[0] for r in sorted(rows, key=lambda r: r["played_at"] or "")
            if r["played_at"]]
    return (f"{days[0]} to {days[-1]}" if days[0] != days[-1] else days[0]) if days else f"{len(rows)} matches"


def _kind(text: str) -> tuple[str | None, str | None]:
    """The match type and stage a message names ("scrim", "the semifinals"), either None."""
    def find(words: dict[str, str]) -> str | None:
        for word in sorted(words, key=len, reverse=True):
            if re.search(rf"\b{re.escape(word)}\b", text):
                return words[word]
        return None
    return find(_TYPES), find(_STAGES)


# ------------------------------------------------------------------ read --

def read(question: str, db: StatsDB, vocab: Vocab | None, here: str | None = None,
         now: datetime | None = None) -> tuple[str, dict[str, Any] | None] | None:
    """What to say and the task to do for a message that asks for one (the task None when it can't be done, with
    the reason said), or None when the message isn't a task. here: the match the Dashboard shows, for "this
    match"."""
    raw = re.sub(r"\s+", " ", question).strip()
    text = _clean(question)
    if not text:
        return None
    if _TOUR.search(text) and not _QUESTION.match(text):
        return "Here's the tour of the app.", {"do": "tour", "label": "Take the tour"}
    if _DEMO_ON.match(text):
        return ("Starting the demo season: twelve made-up matches, so you can try every page. Your own stats "
                "aren't touched.", {"do": "demo", "label": "Start the demo season"})
    if _DEMO_OFF.match(text):
        return "Leaving the demo season: back to your own stats.", {"do": "leave_demo", "label": "Leave the demo"}
    if _CLEAR.match(text):
        return "Starting a new conversation.", {"do": "clear", "label": "Clear the chat"}
    if m := _DOCK.match(text):
        edge = m.group("edge")
        return (f"Docking the app to the {edge} of your screen." if edge else "Undocking the app.",
                {"do": "dock" if edge else "undock", "edge": edge, "label": f"Dock {edge}" if edge else "Undock"})
    if found := _display(text) or _offline(text):
        return found
    if _UPDATES.search(text) and not re.search(r"\b(match|matches|stats|replays?)\b", text):
        return "Checking for a newer version…", {"do": "updates", "label": "Check for updates"}
    if (note := _NOTE.match(_POLITE.sub("", raw).strip())) and (which := _WHICH.fullmatch(fold(note["which"]).strip())):
        return _note(db, which, note["text"].strip().strip("\"“”'"), here)
    if m := _GOAL.match(text):
        return _goal(db, vocab, m)
    if _QUESTION.match(text):
        return None  # "was my last match a scrim?" asks; it doesn't set anything
    if (m := _OPEN_MATCH.match(text)) and (which := _WHICH.fullmatch(m["which"] or m["which2"])) and (
            which["this"] or which["what"] in ("match", "game", "map") and not which["n"]):  # one match
        return _open(db, which, here, m["map"] or m["map2"], now)
    if (which := _WHICH.search(text)) and _SET.search(text):
        kind, stage = _kind(text[:which.start()] + " " + text[which.end():])
        if kind or stage:
            return _set_type(db, which, kind, stage, here, now)
    return None


def _open(db: StatsDB, which: re.Match, here: str | None, map_name: str | None,
          now: datetime | None) -> tuple[str, dict[str, Any] | None]:
    found = _matches(db, which, here, map_name, now)
    if found is None:
        return "Open a match on the **Dashboard** first, then ask about “this match”.", None
    rows, said = found
    if not rows:
        return f"I can't find {said} in your stats.", None
    r = rows[0]
    return (f"Opening {said} on the **Dashboard**: {_describe([r])}.",
            {"do": "open_match", "source": r["source"], "label": "Open it on the Dashboard"})


def _set_type(db: StatsDB, which: re.Match, kind: str | None, stage: str | None, here: str | None,
              now: datetime | None) -> tuple[str, dict[str, Any] | None]:
    found = _matches(db, which, here, None, now)
    if found is None:
        return "Open a match on the **Dashboard** first, then ask me to set “this match”.", None
    rows, said = found
    if not rows:
        return f"I can't find {said} in your stats.", None
    what = " · ".join(x for x in (kind, stage) if x)
    one = len(rows) == 1
    return (f"{said[0].upper()}{said[1:]} ({_describe(rows)}): mark {'it' if one else 'them'} as **{what}**?",
            {"do": "set_type", "ids": [r["match_id"] for r in rows], "type": kind, "stage": stage,
             "label": f"Mark {'it' if one else 'them'} as {what}", "confirm": True,
             "done": f"Marked {said} as **{what}**."})


def _note(db: StatsDB, which: re.Match, text: str, here: str | None) -> tuple[str, dict[str, Any] | None]:
    found = _matches(db, which, here)
    if found is None:
        return "Open a match on the **Dashboard** first, then ask me to add a note to “this match”.", None
    rows, said = found
    if len(rows) != 1:
        return "A note goes on one match: say which, like “add a note to my last match: …”.", None
    if not text:
        return "What should the note say? Try “add a note to my last match: work on retakes”.", None
    r = rows[0]
    old = db.notes().get(r["match_id"], {})
    keep = (old.get("note") or "").strip()
    return (f"Add this note to {said} ({_describe(rows)})?\n\n> {md(text)}" + (
        "\n\nIt goes under the note it already has." if keep else ""),
            {"do": "note", "id": r["match_id"], "note": f"{keep}\n{text}" if keep else text,
             "vod": old.get("vod") or "", "label": "Add the note", "confirm": True,
             "done": f"Added the note to {said}. It's on Match History."})


def _goal(db: StatsDB, vocab: Vocab | None, m: re.Match) -> tuple[str, dict[str, Any] | None]:
    word = next((m[g] for g in ("stat", "stat2", "stat3", "stat4") if m[g]), None)
    if not word:
        return "Which stat is the goal for? Try “set my K/D goal to 1.2”.", None
    stat, target = _GOAL_WORDS[word], float(m["n"] or m["n2"])
    who = (m["who"] or "my").strip()
    if who == "my":
        player = vocab.me if vocab else None
        if not player:
            return "I need to know which player is you first: add a match you recorded.", None
        whose = "your"
    else:
        name = who[:-2].strip()
        players = vocab.players if vocab else {}
        player = next((key for key, shown in players.items() if fold(shown) == name or key == name), None)
        if not player:
            return f"I don't know a player called {name} in your stats.", None
        whose = f"{players[player]}'s"
    metric = METRICS[stat]
    shown = fmt(target, metric.kind)
    return (f"Set {whose} {metric.label} goal to **{shown}**? It's measured over the newest 10 matches on "
            "**Players**.",
            {"do": "goal", "player": player, "stat": stat, "target": target, "label": f"Set the goal: {shown}",
             "confirm": True, "done": f"Set {whose} {metric.label} goal to **{shown}**. It's on Players."})


# ------------------------------------------------------------------- run --

def run(task: dict[str, Any], session) -> dict[str, Any]:
    """Do a task (read()'s) in this session: {"text": what was done, "kind": "success" or "warning", "go": a page
    to show next (a key of tab.PAGES) or None, "rerun": whether the whole app should be drawn again}."""
    do, out = task.get("do"), {"text": "", "kind": "success", "go": None, "rerun": False}
    try:
        if do == "go":
            out.update(go=task["page"])
        elif do == "open_match":
            source = session.replays
            if source is None or not source.has(task["source"]):
                out.update(kind="warning", text="Its replay isn't open here: open the replay folder it's in on the "
                                                "**Dashboard**, then ask again.", go="dashboard")
            else:
                session.open_on_dashboard(task["source"])
                out.update(go="dashboard")
        elif do in ("set_type", "note", "goal"):
            with session.stats() as db:
                if do == "set_type":
                    db.set_type(task["ids"], task.get("type"), task.get("stage"))
                elif do == "note":
                    db.save_note(task["id"], task["note"], task.get("vod") or "")
                else:
                    db.save_goal(task["player"], task["stat"], task["target"])
            out.update(text=task.get("done") or "Done.", rerun=True)
        elif do == "tour":
            import welcome

            welcome.open_tour()
            out.update(rerun=True)
        elif do in ("demo", "leave_demo"):
            from sources import demo_active, start_demo, stop_demo

            if do == "demo" and not demo_active():
                start_demo()
            elif do == "leave_demo" and demo_active():
                stop_demo()
            out.update(rerun=True)
        elif do in ("dock", "undock"):
            from app_info import can_dock, send_window_command

            if not can_dock():
                out.update(kind="warning", text="Docking is for the Windows app: it keeps the app at the edge of your "
                                                "screen, next to the game.")
            else:
                send_window_command("dock", edge=task["edge"]) if do == "dock" else send_window_command("undock")
        elif do == "display":
            import display_settings

            now = display_settings.adjust(task["changes"])
            out.update(text=f"Done. Text size: **{now.text}**." if "text" in task["changes"] else "Done.",
                       rerun=True)
        elif do == "offline":
            from connections import set_offline

            kept = "Kept on this computer." if set_offline(task["on"]) else "Kept for this visit."
            out.update(text=("Done: offline mode is on, so nothing goes online. " if task["on"] else
                             "Done: offline mode is off. ") + kept, rerun=True)
        elif do == "updates":
            out.update(_updates())
        else:
            out.update(kind="warning", text="I can't do that one.")
    except Exception as error:  # noqa: BLE001 - say what went wrong, never take the page down
        out.update(kind="warning", text=f"That didn't work: {error}", go=None, rerun=False)
    return out


def _updates() -> dict[str, Any]:
    from app_info import APP_VERSION, RELEASES_URL, is_windows_app

    if not is_windows_app():
        return {"kind": "success", "text": f"You're on version {APP_VERSION}. The website is always the newest; "
                                           "the Windows app tells you on the Dashboard when there's an update."}
    import updates
    from connections import OFFLINE_NOTE, offline

    if offline():
        return {"kind": "warning", "go": "privacy",
                "text": f"You're on version {APP_VERSION}. " + OFFLINE_NOTE.format("I can check for a newer one")}
    update, beta = updates.available()
    if update:
        kind = " (a beta)" if update.get("beta") else ""
        return {"kind": "success", "go": "download",
                "text": f"Version {update['version']}{kind} is out (you have {APP_VERSION}). Get it on **Get the "
                        f"Windows app**, or from [its release page]({update['url']})."}
    found = updates.releases()
    if not found.get("stable"):
        return {"kind": "warning", "text": f"I couldn't reach GitHub to check. You're on {APP_VERSION}: see "
                                           f"[the releases]({RELEASES_URL})."}
    text = f"You're on the newest version, {APP_VERSION}."
    if beta:
        text += (f" There's a beta, {beta['version']}, if you'd like to try what's next (it's still being tested): "
                 "it's on **Get the Windows app**.")
    return {"kind": "success", "text": text}
