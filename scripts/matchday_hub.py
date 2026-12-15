"""Read-only companion panels using the refactor's shared Session."""
import streamlit as st

from matchday_data import head_to_head, panel_html


def render_panel(session):
    with session.stats() as db:
        teams = db.rosters()
        roster = teams.get(session.your_team(teams), [])
        recent = db.team_matches(roster)[:5] if roster else db.match_list(db.me(), limit=5)
        workspace, today = session.matchday, session.today
        records = {f["opponent"].casefold(): head_to_head(db, f["opponent"]) for f in workspace.upcoming(today)[:3]}
    st.markdown(panel_html(workspace, recent, roster, session.demo, records, today), unsafe_allow_html=True)
    st.page_link("matchday.py", label="Manage match-day workspace", icon=":material/event:")
