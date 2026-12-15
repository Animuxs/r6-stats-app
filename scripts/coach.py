"""The Coach tab: what one player is getting better and worse at, what they do better and worse than their
teammates, and where (attack or defense, a map, an operator) they do best and worst, with something to practice
for each weakness. Every finding says how sure it is and what it's over, and shows the matches and rounds behind
it: a match opens on the Dashboard, a round in Round replay. The match type, league or tournament, stage and map
buttons keep it to some matches. The findings come from coaching.py."""

from __future__ import annotations

import streamlit as st

import match_types
from coaching import Evidence, Finding, Report, report
from player_profile import player_choices
from session import Session
from tab import Tab
from ui import md

MIN_MATCHES = 3  # fewer than this and there's nothing to compare
_GO = "coach_go"  # a round picked to watch: Round replay is opened on the next run
CONFIDENCE = {"clear": ("Clear", "green", "About 95% sure it isn't chance."),
              "likely": ("Likely", "orange", "About 90% sure it isn't chance.")}
SECTIONS = (("declining", "Slipping"), ("improving", "Getting better"), ("weakness", "Weaknesses"),
            ("strength", "Strengths"))


def _watch(key: str, source: str) -> None:
    """A round picked under a finding: ask Round replay to open it, and go there on the next run."""
    session = Session()
    picked = session.get(key)
    session.set(key, None)  # not left picked for when the page is opened again
    if picked:
        session.watch_round(source, picked)
        session.set(_GO, True)


class CoachTab(Tab):
    """One player's findings, with the evidence behind each."""

    title, name = "Coach", "coach"

    def __init__(self, session: Session | None = None):
        super().__init__(session)
        self.watchable: set[str] = set()  # the matches Round replay can play back: their rounds are offered

    def render(self) -> None:
        if self.session.get(_GO):
            self.session.set(_GO, False)
            self.go_to("replay")
        with self.stats() as db:
            labels = dict(player_choices(db))
            if not labels:
                self.has_matches(db)
                return
            keys = list(labels)
            # opened from another page or an answer ("what should Sacri work on?"): that player
            if (asked := db.key_of(st.query_params.get("player") or "")) in keys:
                self.session.set("coach_player", asked)
            st.query_params.pop("player", None)
            if (was := self.session.get("coach_player")) not in keys:  # from the demo season, or an old name
                self.session.set("coach_player", now if (now := db.key_of(str(was or ""))) in keys else keys[0])
            key = st.selectbox("Player", keys, format_func=labels.__getitem__, key="coach_player")
            ids, picked = match_types.scope(db.team_matches([key], 1), "coach", maps=True)
            found = report(db, key, ids)
        source = self.session.replays
        self.watchable = set(source.matches()) if source and not source.error and source.has_positions else set()
        self.show(found, picked)

    def show(self, r: Report, picked: str = "") -> None:
        also = f" · {picked}" if picked else ""
        st.caption(md(f"{r.name} over {r.matches} match{'es' if r.matches != 1 else ''} and {r.rounds} rounds{also}. "
                      "Only differences unlikely to be chance are shown, each with what it's over: the more rounds, "
                      "the surer."))
        if r.matches < MIN_MATCHES:
            st.info(md(f"The Coach compares matches with each other, so it needs at least {MIN_MATCHES}: "
                       f"{r.name} has {r.matches} here so far."))
            return
        self.form(r)
        st.subheader("What to work on")
        if r.focus:
            for i, f in enumerate(r.focus):
                self.finding(f, f"focus{i}")
        else:
            st.success(md(f"Nothing stands out as a weakness for {r.name}: no gap is big enough not to be chance. "
                          "More matches make smaller gaps show."))
        labels = [f"{title} ({len(r.of(kind))})" for kind, title in SECTIONS]
        # opened on the first tab with something in it, not an empty "Slipping (0)"
        filled = next((label for label, (kind, _) in zip(labels, SECTIONS) if r.of(kind)), None)
        tabs = st.tabs(labels, default=filled)
        for tab, (kind, title) in zip(tabs, SECTIONS):
            with tab:
                if kind in ("improving", "declining") and not r.recent:
                    st.caption("Trends need at least six matches: the newest half against the rest.")
                    continue
                for i, f in enumerate(r.of(kind)):
                    self.finding(f, f"{kind}{i}")
                if not r.of(kind):
                    st.caption("Nothing here that isn't within chance.")

    @staticmethod
    def form(r: Report) -> None:
        """Their EPS lately against before, and whether it's a real change."""
        if not r.form or not r.form.a.tries or not r.form.b.tries:
            return
        now, before = round(r.form.a.value), round(r.form.b.value)
        sure = r.form.confidence
        verdict = (f"**{'up' if now > before else 'down'}** ({CONFIDENCE[sure][0].lower()})" if sure
                   else "about the same (the gap could be chance)")
        st.markdown(f"**Form:** EPS {now} over the last {r.recent} matches, against {before} in the "
                    f"{r.matches - r.recent} before: {verdict}.")

    def finding(self, f: Finding, key: str) -> None:
        label, color, meaning = CONFIDENCE[f.confidence]
        with st.container(border=True):
            head = st.container(horizontal=True, vertical_alignment="center")
            head.markdown(f"**{md(f.title)}**")
            head.badge(label, color=color, help=meaning)
            st.caption(md(f.detail))
            if f.practice:
                st.markdown(f"**Try this:** {md(f.practice)}")
            with st.expander("The matches that show it"):
                for i, e in enumerate(f.evidence):
                    self.evidence(e, f"{key}_{i}")

    def evidence(self, e: Evidence, key: str) -> None:
        st.markdown(f"**{md(e.match.title)}**: {md(e.numbers)}")
        if not e.match.source:
            return
        row = st.container(horizontal=True, vertical_alignment="center")
        if e.rounds and e.match.source in self.watchable:
            row.pills("Watch a round", list(e.rounds), format_func=lambda n: f"Round {n}", key=f"coach_{key}",
                      on_change=_watch, args=(f"coach_{key}", e.match.source), label_visibility="collapsed",
                      help="Watch it in Round replay")
        if row.button("Open match", key=f"coach_open_{key}", type="tertiary", icon=":material/open_in_new:",
                      help="Open this match on the Dashboard"):
            self.open_on_dashboard(e.match.source)


CoachTab().run()
