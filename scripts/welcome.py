"""
welcome.py
==========
The tour for someone who's just installed the app, and a short "what's new" for someone who's just updated it.

The Windows app shows one of them by itself the first time it starts after an install or an update: the tour when
nothing's been done in the app yet (no matches in the stats, no replay folder chosen), else what's new in this
version, once per version (a beta and its fixes are the same version here; its release shows it once more, with
whatever was added after the betas). Both open from the sidebar any time,
and from the assistant ("show me the tour", "what's new?"). desktop-settings.json keeps the version they were last
shown for (welcome_version).
"""

from __future__ import annotations

from typing import Callable

import streamlit as st

from app_info import APP_NAME, APP_VERSION, desktop_data_dir, is_beta, is_windows_app, release_label
from desktop_settings import save_text_setting, text_setting
from session import Session

_OPEN, _STEP, _SEEN = "welcome_open", "welcome_step", "welcome_version"

# What's new in each version (its first two numbers), newest first: a title and a few lines. A version without an
# entry (a fix) shows nothing.
WHATS_NEW: dict[str, tuple[str, list[str]]] = {
    "1.12": ("A coach that shows its work, and more on who you play with and against", [
        "**Coach**: the few things to work on next, each from a gap in your own matches that's too big to be "
        "chance (with how many matches and rounds it's from), the matches behind it, and what to practice. "
        "Click a round to watch it in **Round replay**. Ask the assistant “what should I work on?” for the same.",
        "**Team chemistry** on **Team Analytics**: the duos and trios who win more rounds together than apart, "
        "and whether the gap is clear or could be chance.",
        "**Their tendencies** in the scouting report on **Match day**: how they do on attack and defense, in "
        "opening duels and with the plant, the sites they defend, and the operators they play.",
        "**Next milestones** on **Players**: your next round number of kills, wins, clutches and more, and about "
        "how many matches away each one is.",
        "**Form you can trust**: **Players** says you're trending up or down only when the change is bigger than "
        "chance, with the same check as **Coach**.",
        "**The browser edition works offline** once Python has loaded: its fonts and its zip reader are inside "
        "the page, so it fetches nothing else from other sites. Its pages read like the Windows app's too: the "
        "same tables and numbers, scores from your side, and your record against each upcoming opponent. Its "
        "**Ask** answers with the same assistant as this app, charts included.",
    ]),
    "1.11": ("Your stats on every PC, out to any spreadsheet, and the app the way you read best", [
        "**Sync & devices**: pick a folder in your own OneDrive, Google Drive, Dropbox or iCloud, and every PC you "
        "use the app on keeps one collection of matches, notes, teams and goals. It's encrypted with a passphrase "
        "you choose, so the cloud drive (and the developers) can't read it. No account with us.",
        "**Export & share**: the season as one Excel workbook (a sheet each for matches, players, maps, operators "
        "and rounds), CSV files or JSON. Every table has an **Export** button too: Excel, CSV, or copied to paste "
        "into Google Sheets or lined up in Discord.",
        "**Share with your team**: a scouting report on **Match day** goes out as a workbook or one Discord "
        "message, and **Players** exports a whole profile next to its Player card.",
        "**Map veto** on **Match day**: the map to pick and the one to ban against your next opponent, from your "
        "team's map pool, even for a team you've never played, and a picture of it to post. **Add to calendar** "
        "puts your upcoming matches in Google Calendar, Outlook or Apple Calendar, at the right time for each "
        "teammate, and **Post the plan** tells the team chat the next match, the map veto, who's in and your notes.",
        "**Teammates on a Mac or a phone**: the browser edition (on **Get the Windows app**) has the same Players "
        "profiles and comparisons, Charts, Match day scouting report, map veto, calendar file and team plan, and downloads a "
        "match, a profile or the season as Excel.",
        "**Display & accessibility**: bigger text, high contrast, blue and orange for a win and a loss (for "
        "red-green colour blindness), plain headings, roomier lines, no animations, a centered page, the menu in "
        "the sidebar, the page the app opens on, and pages you don't use taken out of the menu.",
        "**Privacy & offline**: what the app keeps and where, and an offline mode where nothing goes online at all.",
        "**Any email for a team login**: school, personal or work, for any league or none.",
        "**Ask answers more**: “how do we do in overtime?”, “how often do we win a 4v5?”, “who has the most "
        "3Ks?”, “my K/D in wins vs losses”, “what hour do I play best?”. Overtime is on **Team Analytics** too, "
        "and older matches get theirs in one click on Match History.",
        "**A teammate who changes their name is still one player**: every match under each name counts for them, "
        "on every PC you sync. **Players** shows their other names, and links two names by hand (a second "
        "account) or unlinks them.",
        "**The assistant does more**: “make the text bigger”, “turn on high contrast”, “use colorblind colors”, "
        "“turn off animations”, “go offline”.",
    ]),
    "1.10": ("Opening duels, clutches and an assistant that does things for you", [
        "**The assistant does simple tasks**: “open my last match”, “mark my last match as a scrim”, “add a note "
        "to my last match: …”, “take me to Team Analytics”, “set my K/D goal to 1.2”. Ask it “what can you do?”",
        "**Opening duels**: who won each round's first fight, and how often that won the round: on Team Analytics, "
        "the map pool, the Dashboard and Ask. Older matches get theirs in one click on Match History.",
        "**Clutches, won and lost**: “my clutch win rate” and “how often do I win 1v2s” on Ask, and on each "
        "player's profile.",
        "**Momentum and first rounds**: how your team does after a won or lost round, and in the map's first round "
        "(Team Analytics).",
        "**Matchups**: the kills each way between every two players, on the Dashboard.",
        "**Filters on every page**: match type, tournament, stage and map buttons on Players, Operator Analytics, "
        "Match History and the Replays pages.",
        "**Missing rounds**: the Dashboard says when a replay is missing some, and Match History updates those "
        "matches in one click once they're there.",
        "**Updates on the Dashboard**: it says when there's a newer version, and when there's a beta to try.",
        "**Advanced charts**: turn on **Advanced** on Charts for every stat (post-plant, retakes, man down), per "
        "match or per round, a stat of your own (kills minus deaths), any round (the score, the opening duel, round "
        "numbers), periods side by side, and lines across, trend lines and values. Or just type it: “my K/D when "
        "we're behind, by map”.",
    ]),
}

# the tour: (icon, title, what to say)
TOUR: list[tuple[str, str, str]] = [
    (":material/waving_hand:", f"Welcome to {APP_NAME}",
     "This app turns the match replays Siege saves into stats: scoreboards for every match, and your form, maps, "
     "operators and team over a whole season.\n\n"
     "It only reads replay files the game has already saved, and everything stays on this computer. Here's how it "
     "works."),
    (":material/folder_open:", "Add your matches",
     "Matches get into your stats from the **Dashboard**. The Windows app finds Siege's replay folder by itself. "
     "If yours isn't found, open the **MatchReplay** folder in the game's install folder.\n\n"
     "No replays there? Turn on **Match Replay** in the game's options and play a match."),
    (":material/how_to_reg:", "Confirm who's who",
     "Check a match's scoreboard, then press **Confirm match and players** and tick the players whose stats to "
     "keep: you and your teammates. Strangers from Ranked aren't counted unless you tick them."),
    (":material/insights:", "Explore your stats",
     "- **Ask**: questions in plain English, like “my K/D on Bank” or “who's our best entry?”\n"
     "- **Match History**: every match, with its type, stage and notes\n"
     "- **Players** and **Team Analytics**: form, maps, operators, opening duels and clutches\n"
     "- **Charts** and the **Replays** pages: any stat over time, and rounds played back on the map\n"
     "- **Export & share**: the season as an Excel workbook for Google Sheets or Excel, or a table for Discord"),
    (":material/groups:", "Set up your team",
     "Save your team on **Team Analytics** to see its season, and pick your league on **League & Team** for its "
     "schedule and your team's colors. **Match day** keeps your next match in the corner."),
    (":material/tune:", "Make it yours",
     "**Display & accessibility** sets the text size, contrast, colors and where things are. **Sync & devices** "
     "keeps one collection of matches on every PC you use, through your own cloud drive, encrypted with your "
     "passphrase. **Privacy & offline** shows what's kept where, and turns everything online off."),
    (":material/forum:", "Ask the assistant",
     "The **Assistant** button in the corner answers questions about your matches, explains stats, and does "
     "simple tasks for you: “open my last match”, “mark my last match as a scrim”, “take me to Match History”.\n\n"
     "This tour is in the sidebar any time. Ready?"),
]


def whats_new(version: str = APP_VERSION) -> tuple[str, list[str]] | None:
    """What's new in a version (title, lines), or None for one without anything to say (a fix)."""
    return WHATS_NEW.get(_minor(version))


def whats_new_text(version: str = APP_VERSION) -> str:
    """What's new in a version as Markdown, for the assistant."""
    found = whats_new(version)
    if not found:
        return f"Version {version} fixes a few things: nothing new to learn. See the release notes for what changed."
    title, lines = found
    return f"**What's new in {_minor(version)}: {title}**\n" + "\n".join(f"- {line}" for line in lines)


def _minor(version: str) -> str:
    """"1.10.0-beta.2" -> "1.10": the version a beta, its release and their fixes share here."""
    return ".".join(release_label(version).partition("-")[0].split(".")[:2])


# ---------------------------------------------------------------- opening --

def open_tour() -> None:
    session = Session()
    session.set(_OPEN, "tour")
    session.set(_STEP, 0)


def open_whats_new() -> None:
    Session().set(_OPEN, "new")


def _close() -> None:
    Session().pop(_OPEN, None)


def first_launch(used: Callable[[], bool]) -> None:
    """The Windows app, the first time it starts after an install or an update: open the tour when nothing has
    been done in it yet (used() says whether something has), else what's new in this version, if there's anything
    to say. Remembered as soon as it's opened, so closing it any way keeps it closed."""
    session = Session()
    if not is_windows_app() or session.get("welcome_checked"):
        return
    session.set("welcome_checked", True)  # once per start
    folder = desktop_data_dir()
    seen = text_setting(folder, _SEEN)
    if _minor(seen) == _minor(APP_VERSION) and not (is_beta(seen) and not is_beta(APP_VERSION)):
        return  # seen for this version already (a beta's news and its release's are told once more)
    if not seen and not used():
        open_tour()
    elif whats_new():
        open_whats_new()
    try:
        save_text_setting(folder, _SEEN, APP_VERSION)
    except OSError:
        pass  # shown again next time: better than never


def show() -> None:
    """The tour or what's new, when one's open (call on every run of the app)."""
    which = Session().get(_OPEN)
    if which == "tour":
        _tour()
    elif which == "new":
        _new()


def sidebar() -> None:
    """The sidebar's buttons that open them."""
    left, right = st.columns(2)
    left.button("Take the tour", key="welcome_tour", icon=":material/tour:", on_click=open_tour, width="stretch",
                help="A short walk through the app: adding matches, the pages, your team and the assistant.")
    if whats_new():
        right.button("What's new", key="welcome_new", icon=":material/new_releases:", on_click=open_whats_new,
                     width="stretch", help=f"What's new in version {_minor(APP_VERSION)}.")


# ---------------------------------------------------------------- dialogs --

def _go(step: int) -> None:
    Session().set(_STEP, step)


@st.dialog("Quick tour", width="large", on_dismiss=_close)
def _tour() -> None:
    session = Session()
    step = min(max(int(session.get(_STEP, 0) or 0), 0), len(TOUR) - 1)
    icon, title, text = TOUR[step]
    st.subheader(f"{icon} {title}", anchor=False)
    st.markdown(text)
    st.progress((step + 1) / len(TOUR), text=f"{step + 1} of {len(TOUR)}")
    back, skip, ahead = st.columns(3)
    if step:
        back.button("Back", key="welcome_back", icon=":material/arrow_back:", on_click=_go, args=(step - 1,),
                    width="stretch")
    if step < len(TOUR) - 1:
        if skip.button("Skip the tour", key="welcome_skip", type="tertiary", width="stretch"):
            _close()
            st.rerun()
        ahead.button("Next", key="welcome_next", icon=":material/arrow_forward:", on_click=_go, args=(step + 1,),
                     type="primary", width="stretch")
        return
    from sources import demo_active, start_demo
    from tab import switch_to

    if not demo_active() and skip.button(
            "Try the demo season", key="welcome_demo", icon=":material/science:", width="stretch",
            help="A season of made-up matches, to see every page before adding yours. Leave it from the sidebar."):
        _close()
        start_demo()
        st.rerun()
    if ahead.button("Add my matches", key="welcome_done", icon=":material/check:", type="primary",
                    width="stretch", help="Takes you to the Dashboard, where your matches go in."):
        _close()
        switch_to("dashboard")


@st.dialog("What's new", width="large", on_dismiss=_close)
def _new() -> None:
    title, lines = whats_new() or ("", [])
    st.subheader(f"Version {_minor(APP_VERSION)}: {title}", anchor=False)
    st.markdown("\n".join(f"- {line}" for line in lines))
    if st.button("Got it", key="welcome_got_it", type="primary"):
        _close()
        st.rerun()
