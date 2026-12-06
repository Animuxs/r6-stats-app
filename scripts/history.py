"""Match History: the matches you've added to your stats, newest first, with your result in each,
the players tracked in it, what kind of match it was and what you wrote about it; and the matches an
earlier version added on its own, to check."""

from __future__ import annotations

import streamlit as st

import match_types
import older_matches
from ask_engine import named_team
from metrics_engine import eps_from_rating, round_eps, rows_csv
from recap import headline, recap, sittings
from session import Session
from sources import match_label
from stats_db import EVENT, MAX_NOTE, MAX_VOD, BadNote, NotAdded, nice_time
from tab import Tab
from ui import md


def _note(kind: str, text: str) -> None:
    Session().leave_note("history", kind, text)


def _keep(match_id: str) -> None:
    players = [p for team in (0, 1) for p in Session().get(f"check:{match_id}:{team}", [])]
    try:
        with Session().stats() as db:
            db.confirm_checked(match_id, players)
    except NotAdded as e:
        _note("error", str(e))
        return
    _note("success", f"Added, with {len(players)} player{'s' if len(players) != 1 else ''}: {', '.join(players)}.")


def _remove(match_id: str, label: str) -> None:
    with Session().stats() as db:
        db.remove_match(match_id)
    _note("success", f"Removed {label} from your stats.")


def _save_note(match_id: str, label: str) -> None:
    session = Session()
    try:
        with session.stats() as db:
            db.save_note(match_id, session.get(f"note_text_{match_id}", ""), session.get(f"note_vod_{match_id}", ""))
    except BadNote as e:
        _note("error", str(e))
        return
    _note("success", f"Saved your note on {label}.")


def _opponent(r: dict) -> str:
    """Who a match was against: the other team, when you played and it has a name of its own (not Ranked's
    "ENEMY TEAM"); both teams when you didn't."""
    names = [r.get("team0"), r.get("team1")]
    if r.get("player"):
        other = names[1 - (r.get("team") or 0)]
        return other if named_team(other) else ""
    return " vs ".join(names) if all(named_team(n) for n in names) else ""


def _keep_recorders() -> None:
    """Every match waiting to be checked, with just the player who recorded it: that's you, and
    your own numbers from your own replay are always right."""
    with Session().stats() as db:
        kept, left = db.keep_recorders()
    _note("success", f"Kept your own stats in {kept} match{'es' if kept != 1 else ''}."
          + (f" {left} didn't have you in them, so they're still waiting." if left else ""))


def _remove_all_waiting() -> None:
    with Session().stats() as db:
        waiting = db.to_check()
        db.remove_match(*[row["match_id"] for row in waiting])
    _note("success", f"Removed {len(waiting)} match{'es' if len(waiting) != 1 else ''}.")


def check_earlier(waiting: list[dict]) -> None:
    """The matches an earlier version added on its own, one at a time: keep the players you track
    in it, or remove it."""
    n = len(waiting)
    st.warning(f"**{n} match{'es' if n != 1 else ''} added by an earlier version {'don' if n != 1 else 'doesn'}'t "
               "count yet.** The app used to add every replay on its own, with everyone in it, so a stranger on "
               "your team in Ranked counted as your teammate. Check each one and keep only the players you track.",
               icon="🔎")
    with st.expander(f"Check earlier matches ({n})", expanded=True):
        by_id = {r["match_id"]: r for r in waiting}

        def label(match_id: str) -> str:
            row = by_id[match_id]
            return " · ".join(x for x in (match_label(row["source"], row), row["match_type"]) if x)

        pick = st.selectbox("Match", list(by_id), format_func=label, key="check_match")
        row = by_id[pick]
        picked = []
        for team, column in enumerate(st.columns(2)):
            names = [p for p, t in row["players"] if t == team]
            if names:
                picked += column.multiselect(row[f"team{team}"] or f"Team {team + 1}", names,
                                             key=f"check:{pick}:{team}", placeholder="Players to track")
        keep, remove = st.columns(2)
        keep.button("Keep these players", type="primary", on_click=_keep, args=(pick,), width="stretch",
                    disabled=not picked)
        remove.button("Remove this match", on_click=_remove, args=(pick, label(pick)), width="stretch")
        st.caption("Or all at once:")
        mine, everything = st.columns(2)
        mine.button(f"Keep just your own stats in all {n}", on_click=_keep_recorders, width="stretch",
                    help="Keeps only the player who recorded each replay: you. Your own numbers are always right.")
        with everything.popover(f"Remove all {n}", width="stretch"):
            st.write(f"Remove all {n} from your stats? Matches whose replays the game has deleted can't be added "
                     "back.")
            st.button(f"Yes, remove all {n}", on_click=_remove_all_waiting, type="primary")


def missing_rounds(found: list[dict]) -> None:
    """The matches in your stats missing rounds (StatsDB.round_files' rows): those whose replay folder has more round
    files now than when they were added, with a button to update them all, and those whose score says more rounds were
    played than they have."""
    source = Session().replays
    grown = [r for r in found if source is not None and source.adds_to_stats and source.has(r["source"])
             and source.round_files(r["source"]) > r["files"]]
    short = [r for r in found if (r["score0"] or 0) + (r["score1"] or 0) > r["rounds"] and r not in grown]
    if grown:
        n, one = len(grown), len(grown) == 1
        text, button = st.columns([3, 1], vertical_alignment="center")
        text.info(f"**{match_types.matches(n).capitalize()}** in your stats {'has' if one else 'have'} more rounds in "
                  f"your replay folder than when {'it was' if one else 'they were'} added. Update "
                  f"{'it' if one else 'them'} to add the rest: the players you picked, what you said "
                  f"{'it was' if one else 'they were'} and your notes stay.", icon=":material/library_add:")
        if button.button(f"Update {match_types.matches(n)}", key="history_update_rounds", type="primary",
                         icon=":material/sync:", width="stretch",
                         help="Reads these matches again from their replays, with the same players, and in the "
                              "seasons they're saved to."):
            _update(grown)
            st.rerun()
    if short:
        n, one = len(short), len(short) == 1
        st.warning(f"**{match_types.matches(n).capitalize()} in your stats {'is' if one else 'are'} missing rounds.** "
                   f"{'Its' if one else 'Their'} score says more rounds were played than "
                   f"{'its replay has' if one else 'their replays have'}, so the stats leave those rounds out. If you "
                   "downloaded your replays in parts (Google Drive splits a big download into several zip files), "
                   "unzip every part into the same folder and open it on the **Dashboard**: then update them here in "
                   "one click.", icon="⚠️")
        with st.expander(f"Which {'one' if one else 'ones'}"):
            st.dataframe([{"When": nice_time(r["played_at"]), "Map": r["map"] or "",
                           "Score": f"{r['score0']}–{r['score1']}",
                           "Rounds": f"{r['rounds']} of {r['score0'] + r['score1']}"} for r in short], hide_index=True)
            st.caption("A replay that began recording partway through its match can't get the rounds before: the "
                       "game may have saved those as a match of their own.")


def counted_since(older: list[dict]) -> None:
    """The matches added before their opening duels or clutch attempts were counted (StatsDB.to_fill's rows), with
    a button to count them from their replays in one go (or, when those aren't open here, where to open them)."""
    if not older:
        return
    n, one = len(older), len(older) == 1
    said = (f"**{match_types.matches(n).capitalize()}** in your stats {'was' if one else 'were'} added before "
            f"{older_matches.lacking(older)} were counted, so those numbers leave {'it' if one else 'them'} out.")
    readable = older_matches.readable(older)
    if not readable:
        st.caption(f"{said} To count them, open the replay folder they're in on the **Dashboard**, then come back "
                   "here.")
        return
    text, button = st.columns([3, 1], vertical_alignment="center")
    text.info(f"{said} Count them from their replays: the players you picked and their numbers stay as they are.",
              icon=":material/calculate:")
    if button.button(f"Count {match_types.matches(len(readable))}", key="history_count_older",
                     icon=":material/calculate:", width="stretch",
                     help="Reads these matches again from their replays and counts what they're missing. Nothing "
                          "else about them changes."):
        older_matches.count(readable, "history")
        st.rerun()


def _update(grown: list[dict]) -> None:
    """Read these matches (StatsDB.round_files' rows) again from their replays, which have more rounds now: with the
    players picked for each and the team names each was added with, and again in each season it's saved to. Says how
    it went on the next run."""
    session = Session()
    source = session.replays
    with session.stats() as db:
        kept = db.players_by_match()
    bar = st.progress(0.0, text="Reading the matches again from your replays…")
    updated, failed, seasons = 0, [], set()
    for done, r in enumerate(grown):
        bar.progress(done / len(grown))
        parsed, players = source.open(r["source"]), kept.get(r["match_id"], [])
        if isinstance(parsed, Exception) or not players:
            failed.append(match_label(r["source"], r))
            continue
        names = parsed[0].get("team_names") or ["", ""]
        match = dict(parsed[0], team_names=[r["team0"] or names[0], r["team1"] or names[1]])
        try:
            with session.stats() as db:
                db.import_match(r["source"], match, files=source.round_files(r["source"]), players=players)
        except NotAdded:
            failed.append(match_label(r["source"], r))
            continue
        updated += 1
        seasons |= _save_again(r["match_id"], match, players)
    bar.empty()
    has = "its replay has" if updated == 1 else "their replays have"
    text = f"Updated {match_types.matches(updated)} with every round {has} now." if updated else "No matches were updated."
    if seasons:
        text += f" Saved to {', '.join(sorted(seasons))} too."
    if failed:
        text += f" Couldn't update {match_types.matches(len(failed))}: " + "; ".join(failed[:5]) + (
            "…" if len(failed) > 5 else ".")
    _note("warning" if failed else "success", text)


def _save_again(match_id: str, match: dict, players: list[str]) -> set[str]:
    """Save a match again, with every round it has now, to each season it was saved to: those seasons' names."""
    session = Session()
    if session.tracker_off:
        return set()
    with session.tracker() as tracker:
        seasons = tracker.seasons_of(match_id)
    for season in seasons:
        with session.tracker(season) as tracker:
            tracker.remove_match(match_id)
            tracker.log_match(match, match_id=match_id, players=players)
    return set(seasons)


class HistoryTab(Tab):
    """The matches in your stats, newest first, and the ones an earlier version added to check."""

    title, name = "Match History", "history"

    def render(self) -> None:
        with self.stats() as db:
            me = db.me()
            rows = db.match_list(me)
            tracked = db.players_by_match()
            waiting = db.to_check()
            notes = db.notes()
            found = db.round_files()
            older = db.to_fill()
            if not rows and not waiting:
                self.has_matches(db)
                return
        if waiting:
            check_earlier(waiting)
        missing_rounds(found)
        counted_since(older)
        if rows:
            self.summary(rows, me)
            self.matches(rows, tracked, notes)
            self.session_recap(me)

    def summary(self, rows: list[dict], me: str | None) -> None:
        mine = [r for r in rows if r["player"]]
        if mine:
            wins, losses = sum(r["won"] == 1 for r in mine), sum(r["won"] == 0 for r in mine)
            kills, deaths = sum(r["kills"] for r in mine), sum(r["deaths"] for r in mine)
            rounds = sum(r["player_rounds"] for r in mine)
            columns = st.columns(4)
            columns[0].metric("Matches", len(mine))
            columns[1].metric("Record", f"{wins}–{losses}", help="Wins–losses, from your team's side")
            columns[2].metric("K/D", f"{kills / deaths if deaths else kills:.2f}")
            eps = round_eps(100 * sum(r["rating"] * r["player_rounds"] for r in mine) / rounds) if rounds else "—"
            columns[3].metric("EPS", eps, help="Your average EPS, weighted by rounds played")
        st.caption((f"Your matches as **{md(me)}**, newest first. " if mine else "")
                   + "**Tracked** is who you picked when you added the match: only their stats are kept. "
                     "Tick one or more matches to say what they were (game day, scrim, playoffs...) and "
                     "which league or tournament they were for. Tick just one to "
                     "open it on the Dashboard, write a note, link its video or remove it.")

    def session_recap(self, me: str | None) -> None:
        """The matches played in one sitting: the newest session, or an earlier one picked."""
        with self.stats() as db:
            found = sittings(db)
            if not found:
                return
            # picked by position (newest first): two undated matches have the same label
            if self.session.get("history_sitting") not in range(len(found)):
                self.session.set("history_sitting", 0)  # the newest
            with st.expander("Session recap", icon=":material/nights_stay:", expanded=True):
                picked = st.selectbox("Session", range(len(found)), key="history_sitting",
                                      format_func=lambda i: found[i].label, label_visibility="collapsed",
                                      help="Matches with less than 4 hours between them are one session.")
                summary = recap(db, found[picked], me)
                st.markdown(f"**{md(headline(summary))}**")
                games, people = st.columns([2, 3])
                games.dataframe(summary.matches, hide_index=True)
                people.dataframe(summary.players, hide_index=True, column_config={
                    "K/D": st.column_config.NumberColumn(format="%.2f"),
                    "KOST %": st.column_config.NumberColumn(format="%d%%")})

    def matches(self, rows: list[dict], tracked: dict[str, list[str]], notes: dict[str, dict]) -> None:
        rows = match_types.filtered(rows, "history", maps=True)
        table = []
        for r in rows:
            row = {"When": nice_time(r["played_at"]), "Map": r["map"] or "", "Type": r["type"] or "",
                   "Stage": r["stage"] or "", EVENT: r["event"] or "", "Opponent": _opponent(r)}
            if r["player"]:
                own, other = (r["score0"], r["score1"]) if r["team"] == 0 else (r["score1"], r["score0"])
                row |= {"Result": {1: "Win", 0: "Loss"}.get(r["won"], "Draw"), "Score": f"{own}–{other}",
                        "K-D": f"{r['kills']}-{r['deaths']}", "EPS": eps_from_rating(r["rating"])}
            else:
                row |= {"Result": "—", "Score": f"{r['score0']}–{r['score1']}", "K-D": "", "EPS": None}
            row["Tracked"] = ", ".join(tracked.get(r["match_id"], []))
            note = notes.get(r["match_id"], {})
            row |= {"Note": note.get("note", ""), "VOD": note.get("vod") or None}
            table.append(row)
        key = match_types.rows_key("history", [r["match_id"] for r in rows])
        chosen = [rows[i] for i in match_types.ticked(table, key, column_config={
            "Note": st.column_config.TextColumn("Note", width="medium"),
            "VOD": st.column_config.LinkColumn("VOD", display_text="Watch")})]
        match_types.menu("history", [r["match_id"] for r in chosen])
        if len(chosen) == 1:
            self.selected(chosen[0], notes.get(chosen[0]["match_id"], {}))
        st.download_button("⬇ CSV", rows_csv(table).encode("utf-8"), file_name="match_history.csv", mime="text/csv")

    def selected(self, r: dict, note: dict) -> None:
        """What you can do with the match picked in the table: open it, write about it, or remove it."""
        name, label = r["source"], match_label(r["source"], r)
        source = self.session.replays  # any kind: a folder, uploads, the demo season
        on_hand = bool(source and source.has(name))
        opened, removed = st.columns([1, 1])
        if on_hand:
            if opened.button("Open on Dashboard", type="primary"):
                self.open_on_dashboard(name)
        else:
            opened.caption("This match's replay isn't in your replay folder anymore (the game deletes old ones), "
                           "but its stats are still here and on **Ask**.")
        with removed.popover("Remove from your stats"):
            st.write(f"Remove {md(label)} from your stats?"
                     + (" Its replay is still in your folder, so you can add it again from the Dashboard."
                        if on_hand and source.adds_to_stats else " Its replay is gone, so it can't be added back."
                        if not on_hand else ""))
            st.button("Yes, remove it", on_click=_remove, args=(r["match_id"], label), type="primary")
        self.note_form(r["match_id"], label, note)

    def note_form(self, match_id: str, label: str, note: dict) -> None:
        """A match's note and video link: they stay with it."""
        with st.form(f"note_form_{match_id}"):
            st.markdown(f"**Your notes on {md(label)}**")
            st.text_input("Video link", value=note.get("vod", ""), max_chars=MAX_VOD, key=f"note_vod_{match_id}",
                          placeholder="https://youtu.be/...")
            st.text_area("Note", value=note.get("note", ""), max_chars=MAX_NOTE, key=f"note_text_{match_id}",
                         placeholder="What worked, what to fix, who subbed in...")
            st.form_submit_button("Save note", on_click=_save_note, args=(match_id, label))


HistoryTab().run()
