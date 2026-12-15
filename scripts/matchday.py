"""Match-day planning with explicit manual data and isolated demo storage."""
import json
from datetime import datetime, time
from uuid import uuid4

import streamlit as st

from branding import current_theme
from file_guard import json_value
from matchday_data import (AVAILABILITY, KINDS, MatchdayWorkspace, calendar_file, fixture_when, fixture_zone,
                           team_post)
from metrics_engine import DISCORD_LIMIT
from scoreboard_image import table_png
from scouting import Scout, opponent_choices, scout
from spreadsheet import MIME, workbook
from tab import Tab
from table_text import chat_message, file_name
from ui import md

VETO_PERCENTS = ("Rounds won %", "Attack %", "Defense %")


class MatchdayTab(Tab):
    title, name = "Match-day workspace", "matchday"

    def save(self, workspace: MatchdayWorkspace, done: str = "") -> None:
        """Save the planning data and show the page again (with `done` said), or say why it couldn't be saved:
        a full disk, or a team workspace another member saved first."""
        try:
            self.session.save_matchday(workspace)
        except (ValueError, OSError) as problem:
            st.error(f"Couldn't save it: {problem}")
            return
        if done:
            self.note("success", done)
        st.rerun()

    def render(self):
        st.caption("Plan upcoming matches, confirm your roster and keep preparation notes. No schedule or availability is inferred from replays.")
        if self.session.demo:
            st.info("Demo workspace: example fixtures and availability, separate from your real planning data.")
        st.toggle("Show match-day panels", value=self.session.get("show_matchday", True),
                  key="matchday_panel_toggle", on_change=lambda: self.session.set("show_matchday", self.session.get("matchday_panel_toggle")))
        workspace = self.session.matchday
        with st.form("add_fixture"):
            st.subheader("Add an upcoming match")
            opponent = st.text_input("Opponent", max_chars=180)
            team = st.text_input("Your team", value=self.session.competition["team"], max_chars=180)
            left, right = st.columns(2)
            day = left.date_input("Match date", value=self.session.today)
            start = right.time_input("Start time", value=time(19, 0))
            timezone = st.text_input("Time zone label", value="Central Time", max_chars=180,
                                     help="Eastern, Central, Mountain or Pacific Time, UK time, CET, UTC, or a zone "
                                          "like Europe/Berlin: a calendar then shows the match at the right time "
                                          "for each teammate.")
            kind = st.selectbox("Match type", KINDS)
            add = st.form_submit_button("Save fixture", type="primary")
        if add:
            if not opponent.strip():
                st.error("Enter an opponent before saving.")
            else:
                workspace.fixtures.append(dict(id=uuid4().hex, opponent=opponent.strip(), team=team.strip(),
                                               when=datetime.combine(day, start).isoformat(), timezone=timezone, kind=kind))
                self.save(workspace, "Fixture saved.")
        if workspace.fixtures:
            choices = {f["id"]: f for f in sorted(workspace.fixtures, key=lambda f: f["when"][:19])}
            selected = st.selectbox("Saved fixture", list(choices),
                                    format_func=lambda key: f'{fixture_when(choices[key])} · {choices[key]["opponent"]}')
            row = st.container(horizontal=True)
            if row.button("Remove fixture"):
                workspace.fixtures = [f for f in workspace.fixtures if f["id"] != selected]
                self.save(workspace)
            self.calendar(workspace.upcoming(self.session.today), row)
        report = self.scouting(workspace)
        with self.stats() as db:
            teams = db.rosters()
        st.subheader("Roster availability & preparation")
        with st.form("matchday_notes"):
            roster = list(dict.fromkeys(p for players in teams.values() for p in players))
            selections = {p: st.selectbox(md(p), AVAILABILITY, index=AVAILABILITY.index(workspace.availability.get(p, "Unconfirmed")),
                                         key=f"availability:{p}") for p in roster}
            notes = st.text_area("Preparation notes", value=workspace.notes, max_chars=10000)
            save = st.form_submit_button("Save availability and notes", type="primary")
        if save:
            workspace.availability.update(selections)
            workspace.notes = notes
            self.save(workspace, "Match-day notes and availability saved.")
        post = st.popover("Post the plan", icon=":material/forum:",
                          help="The next match, the map veto, who's in and your notes, as one message for Discord or a "
                               "team chat")
        post.caption("Copy this (the icon at its corner) and paste it into your team's chat.")
        post.code(team_post(workspace, roster, DISCORD_LIMIT, self.session.today, veto=report.veto_advice if report else ""), language=None,
                  wrap_lines=True, height=220)
        st.download_button("Export match-day JSON", json.dumps(workspace.to_dict(), indent=2),
                           file_name="R6MatchStats-Matchday.json", mime="application/json")
        uploaded = st.file_uploader("Restore match-day JSON", type=["json"], max_upload_size=1, key="matchday_restore")
        if uploaded and st.button("Restore planning data"):
            try:
                if uploaded.size > 1000000:
                    raise ValueError("Choose a match-day backup under 1 MB.")
                restored = MatchdayWorkspace.from_dict(json_value(uploaded.getvalue()))
            except ValueError as exc:
                st.error(str(exc))
            else:
                self.save(restored, "Match-day planning data restored.")
        st.caption("The Windows app saves planning data on this computer. The hosted app keeps it in your private browser session; export a backup before leaving.")


    def scouting(self, workspace) -> Scout | None:
        """A report on a team you've played: the next fixture's opponent first, then everyone else you've met.
        Returns the report shown (None with no team to scout), for the plan posted to the team."""
        with self.stats() as db:
            choices = opponent_choices(db, workspace.upcoming(self.session.today))
            if not choices:
                return None
            st.subheader("Scout an opponent")
            if self.session.get("scout_opponent") not in choices:  # one from the demo season, or a fixture gone
                self.session.set("scout_opponent", choices[0])
            picked = st.selectbox("Opponent", choices, key="scout_opponent",
                                  help="Your next opponents first, then every team you've played, from your replays.")
            rosters = db.rosters()
            team = self.session.your_team(rosters)
            players = rosters.get(team) or ([db.me()] if db.me() else [])
            report = scout(db, picked, team=players)
        st.markdown(md(report.headline))
        if report.sheets():
            self.share(report)
        self.veto(report, team, len(players))
        if not report.meetings:
            return report
        games, maps = st.columns([3, 2])
        games.caption("Every meeting, newest first")
        games.dataframe(report.meetings, hide_index=True)
        maps.caption("Maps you've played them on")
        maps.dataframe(report.maps, hide_index=True, column_config={"Win %": st.column_config.NumberColumn(format="%d%%")})
        self.tendencies(report)
        ours, theirs = st.columns(2)
        ours.caption("Your side against them, best EPS first")
        ours.dataframe(report.ours, hide_index=True, column_config={"K/D": st.column_config.NumberColumn(format="%.2f")})
        theirs.caption("Their players in your stats")
        if report.theirs:
            theirs.dataframe(report.theirs, hide_index=True,
                             column_config={"K/D": st.column_config.NumberColumn(format="%.2f")})
        else:
            theirs.info("None yet: track their players too when you add a match against them.", icon=":material/info:")
        return report

    @staticmethod
    def tendencies(report: Scout) -> None:
        """What they tend to do: their sides, opening duels, plants, the sites they defend and their operators."""
        if not report.tendencies:
            return
        st.markdown("**Their tendencies**")
        st.markdown("\n".join(f"- {md(line)}" for line in report.tendencies))
        st.caption(f"From the rounds of your {len(report.meetings)} meeting{'s' if len(report.meetings) != 1 else ''}"
                   ": the fewer the rounds, the less it says.")
        sites, picks = st.columns(2)
        percent = {c: st.column_config.NumberColumn(format="%d%%") for c in ("Held %", "Round win %")}
        sites.caption("The sites they defended, from your attack rounds")
        if report.sites:
            sites.dataframe(report.sites, hide_index=True, column_config=percent)
        else:
            sites.info("These replays don't say which site was played.", icon=":material/info:")
        picks.caption("Their operators")
        if report.operators:
            picks.dataframe(report.operators, hide_index=True, column_config=percent)
        else:
            picks.info("Track their players too when you add a match against them, to see what they pick.",
                       icon=":material/info:")

    @staticmethod
    def calendar(upcoming: list[dict], where) -> None:
        """The upcoming fixtures as one calendar file, to add to your calendar or send to the team."""
        if not upcoming:
            return
        unknown = sorted({f["timezone"] for f in upcoming if not fixture_zone(f["timezone"])})
        where.download_button(
            "Add to calendar (.ics)", lambda: calendar_file(upcoming), file_name="R6MatchStats-Matches.ics",
            mime="text/calendar", icon=":material/calendar_add_on:", on_click="ignore",
            help="Every upcoming match, for Google Calendar, Outlook or Apple Calendar. Send the file to your "
                 "team so everyone has them." + (f" Not a time zone this app knows: {', '.join(unknown)}, so those "
                                                  "matches show at that clock time wherever they're opened."
                                                  if unknown else ""))

    @staticmethod
    def veto(report: Scout, team: str, players: int) -> None:
        """The map veto plan: the map to pick and the one to ban, and every map of your pool, best first."""
        if not report.veto:
            return
        st.markdown("**Map veto**")
        if report.veto_advice:
            st.markdown(md(report.veto_advice))
        percent = {c: st.column_config.ProgressColumn(c, format="%d%%", min_value=0, max_value=100)
                   for c in VETO_PERCENTS}
        st.dataframe(report.veto, hide_index=True, column_config=percent)
        need = min(3, players)  # as scouting.scout counts a team's matches
        whose = (f"{md(team)}'s matches" + (f", with {need} or more of them on one side" if need > 1 else "")
                 if team else "your matches")
        st.caption(f"From {whose}. **Vs them** is your record against {md(report.opponent)} on that map. A map "
                   "played once or twice says little, so check **Maps** before you ban.")

    @staticmethod
    def share(report: Scout) -> None:
        """The report out to the team: every table in one workbook, the veto plan as a picture, or the gist pasted
        into Discord."""
        menu = st.popover("Share this report", icon=":material/ios_share:", help="Excel, Google Sheets, a picture or Discord")
        sheets = report.sheets()
        menu.download_button("Excel workbook (.xlsx)", lambda: workbook(sheets), mime=MIME,
                             file_name=f"{file_name(f'scouting {report.opponent}')}.xlsx", icon=":material/table_view:",
                             width="stretch", key="scout_xlsx", on_click="ignore",
                             help="A sheet for each table, for Excel, Google Sheets (File > Import), LibreOffice and Numbers")
        if report.veto:
            # drawn only when it's downloaded; the theme read now, as that runs outside this page's run
            lines = [report.veto_advice, f"Vs them: your record against {report.opponent} on that map."]
            accent = current_theme()["primary"]
            menu.download_button("Map veto picture (.png)", lambda: table_png(f"Map veto vs {report.opponent}", lines,
                                                                               report.veto, accent, VETO_PERCENTS),
                                 mime="image/png", file_name=f"{file_name(f'map veto {report.opponent}')}.png",
                                 icon=":material/image:", width="stretch", key="scout_veto_png", on_click="ignore",
                                 help="The map veto plan as a picture, in your Team Theme's color, to post in a team chat")
        menu.caption("**Paste into Discord** or a team chat: copy this (the icon at its corner).")
        words = "\n".join(filter(None, [f"**Scouting {report.opponent}**", report.headline, report.veto_advice]))
        menu.code(chat_message(words, sheets), language=None, height=160)


MatchdayTab().run()
