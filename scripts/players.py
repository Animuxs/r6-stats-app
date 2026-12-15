"""The Players tab: one player's profile over every match they're in (headline numbers, recent
form, best maps, operators, attack and defense), or two players side by side: who's ahead on each
stat, and their record together and against each other. The match type, league or tournament, stage
and map buttons keep it all to some of those matches. The numbers come from player_profile.py."""

from __future__ import annotations

import streamlit as st

import match_types
from ask_engine import METRICS, fmt
from branding import current_theme
from player_profile import (GOAL_MATCHES, GOAL_STATS, HEADLINE, TREND, also_played, comparison, comparison_table,
                            form_trend, goal_progress, in_words, milestones, player_choices, profile, profile_sheets,
                            shared, side_line, streak_line, verdict)
from scoreboard_image import player_card_png
from session import Session
from stats_db import BadLink
from tab import Tab
from table_export import export_menu
from ui import md

NOBODY = "\x00nobody"  # "Compare with": no one (a username can't be this)


def _save_goal(player: str) -> None:
    session = Session()
    with session.stats() as db:
        db.save_goal(player, session.get("goal_stat"), session.get("goal_target"))


def _clear_goal(player: str, stat: str) -> None:
    with Session().stats() as db:
        db.save_goal(player, stat, None)


def _link(player: str) -> None:
    """Count the player picked as the same one as `player`: every match under either name is theirs."""
    session = Session()
    with session.stats() as db:
        try:
            db.link_players(player, session.get("players_same_as") or "")
        except BadLink as e:
            session.leave_note(PlayersTab.name, "warning", str(e))
            return
        names = db.names_of(player)
    session.leave_note(PlayersTab.name, "success", f"{in_words(names)} are one player now, shown as {names[0]}: every "
                                                   "match under each name counts for them.")


def _unlink(name: str, same_as: str) -> None:
    """Undo a link made by _link: the two names count as two players again, unless their replays say they're one."""
    session = Session()
    with session.stats() as db:
        shown = db.as_seen(name), db.as_seen(same_as)
        db.unlink_players(name, same_as)
        still = db.key_of(name) == db.key_of(same_as)
    session.leave_note(PlayersTab.name, "info" if still else "success",
                       f"{shown[0]} and {shown[1]} are still one player: their replays show the same Ubisoft account."
                       if still else f"{shown[0]} and {shown[1]} count as two players again.")


class PlayersTab(Tab):
    """One player's profile, or two players compared."""

    title, name = "Players", "players"

    def render(self) -> None:
        with self.stats() as db:
            # you, then the teammates you've played with most, then everyone else (the teams you've played)
            labels = dict(player_choices(db))
            if not labels:
                self.has_matches(db)
                return
            keys, label = list(labels), labels.__getitem__
            # opened from an answer ("compare me and Sacri"): those two, picked
            if (asked := db.key_of(st.query_params.get("player") or "")) in keys:
                self.session.set("players_first", asked)
                vs = db.key_of(st.query_params.get("vs") or "")
                self.session.set("players_second", vs if vs in keys and vs != asked else NOBODY)
            for param in ("player", "vs"):
                st.query_params.pop(param, None)
            # a pick from another database (the demo season, before it was left) isn't one of these players, nor is
            # one by a name they've changed since: that's them by their new one (set, not dropped: the picker on
            # screen only follows a value it's given)
            if (was := self.session.get("players_first")) not in keys:
                self.session.set("players_first", now if (now := db.key_of(str(was or ""))) in keys else keys[0])
            left, right = st.columns(2)
            first = left.selectbox("Player", keys, format_func=label, key="players_first")
            others = [NOBODY] + [k for k in keys if k != first]
            if self.session.get("players_second") not in others:  # the player just picked first
                self.session.set("players_second", NOBODY)
            second = right.selectbox("Compare with", others, key="players_second",
                                     format_func=lambda k: "Nobody: just this player" if k == NOBODY else label(k))
            pair = [first] + ([second] if second and second != NOBODY else [])
            # the buttons offer the types, tournaments, stages and maps of the matches either of them is in
            ids, picked = match_types.scope(db.team_matches(pair, 1), "players", maps=True)
            a = profile(db, first, ids)
            if len(pair) > 1:
                self.compare(a, profile(db, second, ids), shared(db, first, second, ids), picked)
            else:
                self.one(a, picked, labels)

    # ------------------------------------------------------------- one player --
    def one(self, p, picked: str = "", labels: dict[str, str] | None = None) -> None:
        """One player's profile; `picked` says which matches it's over ("Scrim · Playoffs"; "" for all of them),
        `labels` the players' as the picker shows them ({key: label}), for linking another name to them."""
        if not p.matches:
            st.info(md(f"{p.name} isn't in any of your matches."))
            return
        matches, rounds = f"{p.matches} match{'es' if p.matches != 1 else ''}", f"{p.stats.get('rounds') or 0} rounds"
        also = f" · {picked}" if picked else ""
        st.caption(md(f"{p.name} over {matches} and {rounds}{also}. {also_played(p)}".strip()))
        for row in (HEADLINE[:4], HEADLINE[4:]):
            for col, key in zip(st.columns(len(row)), row):
                col.metric(METRICS[key].label, p.show(key))
        card = player_card_png(p.name, f"{matches} · {rounds}{also}",
                               [(METRICS[k].label, p.show(k)) for k in HEADLINE],
                               [(b["label"], b["value"]) for b in p.bests], current_theme()["primary"])
        row = st.container(horizontal=True)  # side by side, wrapping on a phone
        row.download_button("⬇ Player card", card, file_name=f"{p.key}_player_card.png", mime="image/png",
                            help="This profile as a picture, in your Team Theme's color, to post in a team chat.")
        self.export(p, row)
        with row.popover("Other names", icon=":material/badge:",
                         help="Every name this player played under, and linking a second account to them."):
            self.names(p, labels or {})
        # the rest in tabs, so the page stays short: form first, the deep dives a click away
        form, bests, play, rivals = st.tabs(["Form", "Bests & goals", "Maps & operators", "Opponents"])
        with form:
            if trend := form_trend(p.form):
                st.caption(TREND[trend])
            st.dataframe([{k: v for k, v in r.items() if k != "match_id"} for r in p.form], hide_index=True,
                         column_config={"K/D": st.column_config.NumberColumn(format="%.2f")})
            if p.sides:
                for col, side, icon in zip(st.columns(2), ("attack", "defense"), ("⚔", "♜")):
                    numbers = p.sides.get(side)
                    with col:
                        st.markdown(f"**{icon} {side.title()}**")
                        if not numbers:
                            st.caption("No rounds on this side yet.")
                            continue
                        st.caption(side_line(numbers))
        with bests:
            self.bests(p)
            self.milestones(p)
            self.goals(p, picked)
        with play:
            maps, ops = st.columns(2)
            with maps:
                st.markdown("**Best maps**")
                if p.maps:
                    st.dataframe(p.maps[:5], hide_index=True, column_config={
                        "Win %": st.column_config.NumberColumn(format="%d%%"),
                        "K/D": st.column_config.NumberColumn(format="%.2f")})
                else:
                    st.caption("Play a map twice to see it here.")
            with ops:
                st.markdown("**Top operators**")
                if p.operators:
                    st.dataframe(p.operators, hide_index=True, column_config={
                        "Round win %": st.column_config.NumberColumn(format="%d%%"),
                        "K/D": st.column_config.NumberColumn(format="%.2f")})
                else:
                    st.caption("These replays don't include operator picks.")
        with rivals:
            if p.opponents:
                st.dataframe(p.opponents, hide_index=True, column_config={
                    "Win %": st.column_config.NumberColumn(format="%d%%"),
                    "K/D": st.column_config.NumberColumn(format="%.2f")})
            else:
                st.caption("No teams with names of their own yet: custom and league matches name them.")
        st.page_link("coach.py", label=f"What {md(p.name)} should work on, with the rounds that show it, on Coach",
                     icon=":material/sports:", query_params={"player": p.key})
        st.page_link("charts.py", label="Chart any of these over time on Charts", icon=":material/insights:")

    def names(self, p, labels: dict[str, str]) -> None:
        """The names a player played under, the ones linked by hand with a button to undo it, and linking another
        player to them (a second account, or a name the replays can't tell is theirs)."""
        st.markdown(f"**{md(p.name)}**")
        st.caption(also_played(p, bold=lambda n: f"**{md(n)}**") + " Every match under each name counts for them."
                   if p.other_names else "The only name they've played under in your stats.")
        st.caption("A player who changes their name stays one player: their replays say it's the same Ubisoft account "
                   "(for a match added before that was counted, press **Count** on Match History).")
        with self.stats() as db:
            linked = [(a, b, db.as_seen(a), db.as_seen(b)) for a, b in db.links() if db.key_of(a) == p.key]
        for a, b, first, second in linked:
            text, undo = st.columns([3, 1], vertical_alignment="center")
            text.markdown(f"**{md(first)}** = **{md(second)}**, linked by you")
            undo.button("Unlink", key=f"players_unlink_{a}\n{b}", on_click=_unlink, args=(a, b), type="tertiary")
        others = [k for k in labels if k != p.key]
        if not others:
            return
        pick, go = st.columns([3, 1], vertical_alignment="bottom")
        pick.selectbox("Same player as", others, format_func=labels.__getitem__, key="players_same_as", index=None,
                       placeholder="A second account, or an old name",
                       help="Every match under that name counts for this player, shown by whichever name played last.")
        go.button("Link", key="players_link", on_click=_link, args=(p.key,),
                  disabled=not self.session.get("players_same_as"))

    @staticmethod
    def export(p, where) -> None:
        """The profile as tables, to keep or send: its numbers, then form, maps, operators and opponents, a sheet
        each in the workbook."""
        sheets = profile_sheets(p)
        export_menu(sheets.pop("Profile"), f"{p.name} profile", key="player_export", sheet="Profile", where=where,
                    label="Export stats", extra=sheets)

    @staticmethod
    def bests(p) -> None:
        """Personal bests: their best single matches, aces and clutches, and their streaks."""
        st.markdown("**Personal bests**")
        if run := p.streak:
            st.caption(streak_line(md(p.name), run, bold=lambda s: f"**{s}**"))
        if not p.bests:
            st.caption("No full-length matches yet (5 rounds or more).")
            return
        for start in range(0, len(p.bests), 4):
            row = p.bests[start:start + 4]
            for col, best in zip(st.columns(4), row):
                where = " · ".join(x for x in (best["when"], best["map"]) if x)
                col.metric(best["label"], best["value"], help=where or None)

    def milestones(self, p) -> None:
        """Their next career milestones (over every match they're in), the nearest first."""
        with self.stats() as db:
            found = milestones(db, p.key)
        if not found:
            return
        st.markdown("**Next milestones**")
        st.caption(md(f"Over every match {p.name} is in, at their pace so far."))
        for m in found:
            st.progress(m.progress, text=m.text)

    def goals(self, p, picked: str = "") -> None:
        """The player's goals, each measured over their newest matches (of the ones picked), and a form to set or
        clear one."""
        st.markdown("**Goals**")
        with self.stats() as db:
            progress = goal_progress(db, p.key, p.match_ids)
        if progress:
            st.caption(md(f"Measured over {p.name}'s last {GOAL_MATCHES} matches{f' ({picked})' if picked else ''}."))
        for goal in progress:
            mark = "✅" if goal["met"] else "🎯"
            text, clear = st.columns([5, 1], vertical_alignment="center")
            text.progress(goal["progress"], text=f"{mark} {goal['label']}: {goal['shown']} "
                                                f"(goal {goal['target_shown']})")
            clear.button("Clear", key=f"goal_clear_{goal['key']}", on_click=_clear_goal, args=(p.key, goal["key"]),
                         type="tertiary")
        with st.form(f"goal_form_{p.key}", border=False):
            stat, target, save = st.columns([2, 1, 1], vertical_alignment="bottom")
            stat.selectbox("Set a goal", GOAL_STATS, format_func=lambda k: METRICS[k].label, key="goal_stat")
            target.number_input("Target", min_value=0.0, max_value=1000.0, value=1.0, step=0.05, key="goal_target")
            save.form_submit_button("Save goal", on_click=_save_goal, args=(p.key,))

    # ------------------------------------------------------------ two players --
    def compare(self, a, b, both, picked: str = "") -> None:
        """Two players side by side; `picked` says which matches it's over ("Scrim · Playoffs"; "" for all of them)."""
        rows = comparison(a, b)
        if picked:
            st.caption(md(f"Both over their matches picked above: {picked}."))
        st.markdown(md(verdict(a, b, rows)))
        st.dataframe(comparison_table(a, b, rows), hide_index=True)
        st.caption("✅ marks who's ahead on each stat. Fewer deaths per round is better.")
        st.subheader("Together and against")
        together, against = st.columns(2)
        won, lost = both.together_record
        together.metric("Matches as teammates", len(both.together))
        if both.together:
            together.caption(f"Record together: {won}-{lost}"
                             + (f" ({fmt(both.together_win_rate, 'pct')} won)" if won + lost else ""))
        against.metric("Matches against each other", len(both.against))
        if both.against:
            a_won, b_won = both.against_record
            against.caption(md(f"{a.name} won {a_won}, {b.name} won {b_won}"))
        if not both.together and not both.against:
            st.caption(md(f"{a.name} and {b.name} haven't been in a match together yet."))
        st.subheader("Best maps")
        for col, p in zip(st.columns(2), (a, b)):
            with col:
                st.markdown(f"**{md(p.name)}**")
                if p.maps:
                    st.dataframe(p.maps[:3], hide_index=True, column_config={
                        "Win %": st.column_config.NumberColumn(format="%d%%"),
                        "K/D": st.column_config.NumberColumn(format="%.2f")})
                else:
                    st.caption("No map played twice yet.")


PlayersTab().run()
