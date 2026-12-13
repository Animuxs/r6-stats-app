"""Heat maps: where players spent their time over several matches, by map, side, phase, round and
player, with the time spent at each callout (viewer/replay-viewer.js, through replay_view). Pick
the matches against one opponent to scout them, or your own to see your setups; the match type,
league or tournament, stage and map buttons narrow the list to your game days, one tournament, the
playoffs, one map."""

from __future__ import annotations

import streamlit as st

import connections
import match_types
import replay_view
from tab import Tab
from ui import md

DEFAULT_MATCHES = 3


class HeatmapsTab(Tab):
    """Heat maps of where everyone went over the chosen matches."""

    title, name = "Heat maps", "heatmaps"

    def render(self) -> None:
        source = self.session.replays
        if not replay_view.can_show(source):
            return
        with self.stats() as db:
            rows = replay_view.match_rows(db)
        shown, picked = match_types.pick(replay_view.picker_rows(source, source.matches(), rows), "heat", maps=True)
        names = [r["source"] for r in shown]
        # a picker of its own for each pick, so a click on Scrim starts from the newest scrims (one picker would keep
        # only the matches chosen before that are scrims: often none)
        chosen = st.multiselect(f"Matches (up to {replay_view.MAX_HEAT_MATCHES})", names, default=names[:DEFAULT_MATCHES],
                                max_selections=replay_view.MAX_HEAT_MATCHES,
                                key="heat_matches" + (f" · {picked}" if picked else ""),
                                format_func=lambda n: source.label(n, rows.get(n)))
        if not chosen:
            st.info("Pick the matches to put on the heat maps: those against one opponent to scout them.")
            return
        matches, problems, warnings = [], [], []
        progress = st.progress(0.0, text="Reading where everyone went...") if len(chosen) > 1 else None
        for i, (name, found) in enumerate(zip(chosen, source.all_positions(chosen))):
            if progress:
                progress.progress((i + 1) / len(chosen), text=f"Reading where everyone went... {i + 1} of {len(chosen)}")
            if isinstance(found, Exception):
                problems.append(f"{source.label(name, rows.get(name))}: {found}")
                continue
            data, more = found
            warnings += more
            matches.append(replay_view.viewer_match(name, replay_view.thin(data), rows.get(name), source.label(name, rows.get(name))))
        if progress:
            progress.empty()
        if problems:
            st.warning(md("Left out, as their replays couldn't be read:\n\n" + "\n".join(f"- {p}" for p in problems)))
        if not matches:
            return
        replay_view.show(replay_view.page(matches, "heat", replay_view.accent(), fonts=not connections.offline()))
        for note in (replay_view.map_note(matches), replay_view.warnings_note(warnings)):
            if note:
                st.caption(md(note))


HeatmapsTab().run()
