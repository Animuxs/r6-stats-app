"""Round replay: one match's rounds played back on the map (viewer/replay-viewer.js, through
replay_view), every player a dot leaving a dotted trail, with the kill feed, full-round trails and
heat maps of that match. The match type, league or tournament, stage and map buttons narrow the list
of matches."""

from __future__ import annotations

import streamlit as st

import connections
import match_types
import replay_view
from tab import Tab
from ui import md


class ReplayTab(Tab):
    """A match's rounds played back on the map."""

    title, name = "Round replay", "replay"

    def render(self) -> None:
        source = self.session.replays
        if not replay_view.can_show(source):
            return
        with self.stats() as db:
            rows = replay_view.match_rows(db)
        names = [r["source"] for r in match_types.filtered(replay_view.picker_rows(source, source.matches(), rows),
                                                            "replay", maps=True)]
        opened = replay_view.open_match_name(names, self.session.last_match)
        name = st.selectbox("Match", names, index=names.index(opened) if opened else 0,
                            format_func=lambda n: source.label(n, rows.get(n)), key="replay_match")
        with st.spinner("Reading where everyone went..."):
            found = source.positions(name)
        if isinstance(found, Exception):
            st.warning(md(f"This match's replay couldn't be read: {found}"))
            return
        data, warnings = found
        match = replay_view.viewer_match(name, data, rows.get(name), source.label(name, rows.get(name)))
        replay_view.show(replay_view.page([match], "replay", replay_view.accent(), fonts=not connections.offline()))
        for note in (replay_view.map_note([match]), replay_view.warnings_note(warnings)):
            if note:
                st.caption(md(note))


ReplayTab().run()
