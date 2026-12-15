"""The Team board: a page a team puts together itself. Each board is a set of panels (any question or chart, a
player, the map pool, a scouting report, the next matches, who's available, the last session, notes) in the
order and size the team wants; boards.py keeps them. Panels are always worked out from the newest matches."""

from __future__ import annotations

import streamlit as st

import boards
from ask_engine import METRICS, Vocab, opponent_names
from assistant import answer_anything, as_message
from assistant_ui import show_reply
from boards import KINDS, MAX_BOARDS, MAX_NAME, MAX_PANELS, MAX_TEXT, TEMPLATES
from chart_engine import ChartSpec, build, parse
from chart_view import draw
from map_pool import map_pool, veto_hint
from matchday_data import fixture_when, head_to_heads
from player_profile import HEADLINE, form_trend, profile
from recap import headline, recap, sittings
from scouting import scout
from session import Session
from tab import Tab
from team_accounts import AccountError
from team_runtime import shared_active
from ui import md

TREND = {"up": "📈 Trending up", "down": "📉 Trending down", "steady": "➡️ Steady"}
PERCENT = {"Win %": st.column_config.NumberColumn(format="%d%%"), "K/D": st.column_config.NumberColumn(format="%.2f")}
USUAL = {"player": "You", "maps": "Your team", "roster": "Your team", "opponent": "Your next opponent"}
TYPED = {"ask": "e.g. Who should I bench?", "chart": "e.g. Our win rate by map", "note": ""}  # panels about what's typed


def _change(edit) -> None:
    """Change the boards from a button, saying so if they can't be saved."""
    try:
        boards.change(Session(), edit)
    except (AccountError, OSError) as error:
        Session().leave_note("board", "error", f"Couldn't save the board: {error}")


def _edit_board(board_id: str, edit) -> None:
    def run(all_boards: list[dict]) -> None:
        if board := boards.find(all_boards, board_id):
            edit(board)
    _change(run)


def _start(template: str) -> None:
    new = boards.from_template(template)
    _change(lambda all_boards: all_boards.append(new))
    session = Session()
    session.set("board_open", new["id"])
    session.set("board_edit", not new["panels"])  # an empty board opens ready to fill


def _rename(board_id: str) -> None:
    name = (Session().get(f"board_name_{board_id}") or "").strip()[:MAX_NAME]
    if name:
        _edit_board(board_id, lambda board: board.update(name=name))


def _delete(board_id: str) -> None:
    def edit(all_boards: list[dict]) -> None:
        all_boards[:] = [b for b in all_boards if b["id"] != board_id]
    _change(edit)
    Session().set("board_edit", False)


def _add(board_id: str, kind: str, about: str) -> None:
    if kind in TYPED and not about.strip():
        Session().leave_note("board", "warning", f"{KINDS[kind].about}: type it first, then press Add.")
        return
    new = boards.panel(kind, about)
    _edit_board(board_id, lambda board: board["panels"].append(new) if len(board["panels"]) < MAX_PANELS else None)
    Session().pop(f"board_about_{kind}")


def _move(board_id: str, panel_id: str, by: int) -> None:
    def edit(board: dict) -> None:
        panels = board["panels"]
        if panel := boards.find(panels, panel_id):
            at = panels.index(panel)
            panels.insert(max(at + by, 0), panels.pop(at))
    _edit_board(board_id, edit)


def _resize(board_id: str, panel_id: str) -> None:
    def edit(board: dict) -> None:
        if panel := boards.find(board["panels"], panel_id):
            panel["wide"] = not panel["wide"]
    _edit_board(board_id, edit)


def _remove(board_id: str, panel_id: str) -> None:
    _edit_board(board_id, lambda board: board.update(panels=[p for p in board["panels"] if p["id"] != panel_id]))


def _rows(panels: list[dict]) -> list[list[dict]]:
    """The panels as rows on the page: a full-width one alone, the others two by two."""
    rows: list[list[dict]] = []
    for panel in panels:
        if not panel["wide"] and rows and len(rows[-1]) == 1 and not rows[-1][0]["wide"]:
            rows[-1].append(panel)
        else:
            rows.append([panel])
    return rows


class BoardTab(Tab):
    """The team's own pages."""

    title, name = "Team board", "board"

    def render(self) -> None:
        st.caption("Your own pages, made of whatever your team wants to see: any question or chart, players, maps, "
                   "scouting and notes. Everything stays up to date with your newest matches.")
        with self.stats() as db:
            if not self.has_matches(db):
                return
            saved = boards.load(self.session)
            if not saved:
                self.start("Start a board", saved)
                return
            board = self.pick(saved)
            editing = bool(self.session.get("board_edit"))
            vocab = Vocab.from_db(db)
            if editing:
                self.edit(board, vocab, db)
            elif not board["panels"]:
                st.info("This board is empty. Turn on **Edit** to add panels, or use **Pin to a board** on Ask and "
                        "Charts.", icon=":material/dashboard_customize:")
            for row in _rows(board["panels"]):
                for column, panel in zip(st.columns(1 if row[0]["wide"] else 2), row):
                    with column.container(border=True):
                        self.panel(board, panel, editing, vocab, db)
        if editing and len(saved) < MAX_BOARDS:
            self.start("Add another board", saved)

    # ------------------------------------------------------------ the boards --
    def pick(self, saved: list[dict]) -> dict:
        names = {b["id"]: b["name"] for b in saved}
        if self.session.get("board_open") not in names:  # deleted since, or the demo season's
            self.session.set("board_open", saved[0]["id"])
        left, right = st.columns([5, 1], vertical_alignment="bottom")
        picked = left.selectbox("Board", list(names), format_func=names.__getitem__, key="board_open")
        right.toggle("Edit", key="board_edit", help="Add, move, resize and remove panels")
        return boards.find(saved, picked)

    def start(self, heading: str, saved: list[dict]) -> None:
        """The boards to start from, and one a teammate sent."""
        st.subheader(heading)
        for column, (name, (about, _)) in zip(st.columns(len(TEMPLATES)), TEMPLATES.items()):
            column.button(name, key=f"board_start_{name}", on_click=_start, args=(name,), width="stretch")
            column.caption(about)
        with st.expander("Open a board someone sent you", icon=":material/upload_file:"):
            file = st.file_uploader("Board file", type=["json"], key=f"board_file_{len(saved)}", max_upload_size=1)  # empty again once added
            if file and st.button("Add it", type="primary", key="board_import"):
                try:
                    new = boards.from_file(file.getvalue())
                    boards.change(self.session, lambda now: now.extend(new[:MAX_BOARDS - len(now)]))
                except (ValueError, OSError) as error:
                    st.error(md(str(error)))
                else:
                    self.note("success", f"Added {new[0]['name']}. It shows your own matches.")
                    st.rerun()

    def edit(self, board: dict, vocab: Vocab, db) -> None:
        """The board's name, its panels to add, and the file to send a teammate."""
        key = board["id"]
        with st.container(border=True):
            name, share, delete = st.columns([4, 2, 2], vertical_alignment="bottom")
            name.text_input("Board name", board["name"], key=f"board_name_{key}", max_chars=MAX_NAME,
                            on_change=_rename, args=(key,))
            share.download_button("Download this board", boards.shared_file(board), file_name="R6-Team-Board.json",
                                  mime="application/json", icon=":material/share:", width="stretch",
                                  help="A file to send to a teammate. It has the panels, not your stats: theirs show "
                                       "their own matches.")
            with delete.popover("Delete this board", icon=":material/delete:", width="stretch"):
                st.button("Yes, delete it", key=f"board_delete_{key}", on_click=_delete, args=(key,), type="primary")
            if shared_active():
                st.caption("Your whole team sees and can change this board.")
            if len(board["panels"]) >= MAX_PANELS:
                st.caption(f"This board has {MAX_PANELS} panels, as many as it can hold.")
                return
            what, about, add = st.columns([2, 4, 1], vertical_alignment="bottom")
            kind = what.selectbox("Add a panel", list(KINDS), format_func=lambda k: KINDS[k].label, key="board_kind")
            chosen, box = "", f"board_about_{kind}"
            if kind == "note":
                chosen = about.text_area("Note", key=box, max_chars=MAX_TEXT, height=80)
            elif kind in TYPED:
                chosen = about.text_input(KINDS[kind].about, key=box, max_chars=300, placeholder=TYPED[kind])
            elif KINDS[kind].about:
                options = {"player": list(vocab.players.values()),
                           "opponent": opponent_names(db, db.me())}.get(kind, list(vocab.rosters))
                options = ["", *sorted(options, key=str.casefold)]
                if self.session.get(box) not in options:  # another season's
                    self.session.set(box, "")
                chosen = about.selectbox(KINDS[kind].about, options, key=box, format_func=lambda o: o or USUAL[kind])
            add.button("Add", key="board_add", type="primary", on_click=_add, args=(key, kind, chosen or ""),
                       width="stretch")

    # ------------------------------------------------------------ the panels --
    def panel(self, board: dict, panel: dict, editing: bool, vocab: Vocab, db) -> None:
        kind, about = KINDS[panel["kind"]], panel["about"]
        if panel["kind"] == "note":
            title = kind.label
        elif panel["kind"] in TYPED:
            title = about or kind.label  # the question or chart itself (one from the menus says what it is)
        else:
            title = f"{kind.label} · {about}" if about else kind.label
        heading = f"{kind.icon} **{md(title)}**"
        if editing:
            name, *places = st.columns([6, 1, 1, 1, 1], vertical_alignment="center", gap="small")
            name.markdown(heading)
            at, last = board["panels"].index(panel), len(board["panels"]) - 1
            for place, what, icon, help_text, click, more, off in (
                    (places[0], "up", "arrow_upward", "Earlier", _move, (-1,), at == 0),
                    (places[1], "down", "arrow_downward", "Later", _move, (1,), at == last),
                    (places[2], "size", "close_fullscreen" if panel["wide"] else "open_in_full",
                     "Half width" if panel["wide"] else "Full width", _resize, (), False),
                    (places[3], "remove", "delete", "Remove", _remove, (), False)):
                place.button("", key=f"board_{what}_{panel['id']}", icon=f":material/{icon}:", help=help_text,
                             on_click=click, args=(board["id"], panel["id"], *more), disabled=off, width="stretch",
                             type="tertiary")
        else:
            st.markdown(heading)
        getattr(self, f"draw_{panel['kind']}")(panel, vocab, db)

    def draw_ask(self, panel: dict, vocab: Vocab, db) -> None:
        show_reply(as_message(answer_anything(panel["about"], db, vocab=vocab, page="board", now=self.session.now)))

    def draw_chart(self, panel: dict, vocab: Vocab, db) -> None:
        now = self.session.now
        spec = ChartSpec(**panel["spec"]) if panel["spec"] else parse(panel["about"], vocab, now)
        draw(build(spec, db, vocab, now), height=280)

    def draw_note(self, panel: dict, vocab: Vocab, db) -> None:
        st.markdown(md(panel["about"]).replace("\n", "  \n"))

    def draw_player(self, panel: dict, vocab: Vocab, db) -> None:
        key = panel["about"].casefold() or vocab.me
        p = profile(db, key) if key else None
        if not p or not p.matches:
            st.caption(md(f"{panel['about'] or 'You'}: not in any of your matches yet."))
            return
        for row in (HEADLINE[:4], HEADLINE[4:]):
            for column, stat in zip(st.columns(4), row):
                column.metric(METRICS[stat].label, p.show(stat))
        trend = form_trend(p.form)
        st.caption(md(f"{p.name} · {p.matches} match{'es' if p.matches != 1 else ''}")
                   + (f" · {TREND[trend]}" if trend else ""))
        st.page_link("players.py", label="Full profile", icon=":material/person:", query_params={"player": p.name})

    def team(self, about: str, vocab: Vocab) -> tuple[str, list[str]]:
        """A panel's team and its players: the one it names, else yours (the one picked on Team Analytics or League
        & Team, or the first you saved)."""
        teams = vocab.rosters
        name = (about if about in teams else "") if about else self.session.your_team(teams)
        return name or about, [vocab.players.get(p, p) for p in teams.get(name, [])]

    def draw_maps(self, panel: dict, vocab: Vocab, db) -> None:
        name, players = self.team(panel["about"], vocab)
        if panel["about"] and not players:
            st.caption(md(f"{name} isn't a team you've saved. Build it on Team Analytics."))
            return
        whose, players = (name, players) if players else ("You", [db.me()] if db.me() else [])
        need = min(3, len(players))
        pool = map_pool(db, players, need)
        if not pool:
            st.caption(md(f"{whose}: no matches" + (f" with {need} of the team on one side" if need > 1 else "") + " yet."))
            return
        if hint := veto_hint(pool):
            best, worst = hint
            st.markdown(f"**Strongest:** {md(best['map'])}, {best['round_win']:.0f}% of rounds won. "
                        f"**Weakest:** {md(worst['map'])}, {worst['round_win']:.0f}%.")
        wins = {c: st.column_config.ProgressColumn(c, format="%.0f%%", min_value=0, max_value=100)
                for c in ("Rounds won", "Attack", "Defense")}
        st.dataframe([{"Map": m["map"], "W–L": f"{m['maps_won']}–{m['maps_lost']}", "Rounds won": m["round_win"],
                       "Attack": m["attack_win"], "Defense": m["defense_win"]} for m in pool],
                     hide_index=True, column_config=wins)
        st.caption(md(whose) + (f", with {need} or more of them on one side" if need > 1 else ""))

    def draw_opponent(self, panel: dict, vocab: Vocab, db) -> None:
        upcoming = self.session.matchday.upcoming(self.session.today)
        opponent = panel["about"] or (upcoming[0]["opponent"] if upcoming else "")
        if not opponent:
            st.caption("No match is planned yet. Add your next one and its opponent shows up here.")
            st.page_link("matchday.py", label="Plan a match", icon=":material/event:")
            return
        _, players = self.team("", vocab)
        report = scout(db, opponent, team=players or ([db.me()] if db.me() else []))
        st.markdown(md(report.headline))
        if report.veto_advice:
            st.markdown(f"**Map veto:** {md(report.veto_advice)}")
        if report.meetings:
            maps, players = st.columns(2)
            maps.caption("Maps you've played them on")
            maps.dataframe(report.maps, hide_index=True, column_config=PERCENT)
            players.caption("Their players in your stats" if report.theirs else "Your side against them")
            players.dataframe(report.theirs or report.ours, hide_index=True, column_config=PERCENT)
        st.page_link("matchday.py", label="Full report on Match day", icon=":material/event:")

    def draw_fixtures(self, panel: dict, vocab: Vocab, db) -> None:
        upcoming = self.session.matchday.upcoming(self.session.today)[:5]
        records = head_to_heads(db, [f["opponent"] for f in upcoming])
        for fixture in upcoming:
            record = records[fixture["opponent"].casefold()]
            st.markdown(f"**vs {md(fixture['opponent'])}** · {md(fixture_when(fixture))}"
                        + (f"  \n{md(record)}" if record else ""))
        if not upcoming:
            st.caption("No match is planned yet.")
        st.page_link("matchday.py", label="Plan matches", icon=":material/event:")

    def draw_roster(self, panel: dict, vocab: Vocab, db) -> None:
        name, players = self.team(panel["about"], vocab)
        if not players:
            st.caption(md(f"{name} isn't a team you've saved. Build it on Team Analytics.") if name else
                       "Build your team on **Team Analytics** to see who's available.")
            return
        says = self.session.matchday.availability
        st.dataframe([{"Player": p, "Availability": says.get(p, "Unconfirmed")} for p in players], hide_index=True)
        st.page_link("matchday.py", label="Change availability", icon=":material/event:")

    def draw_recap(self, panel: dict, vocab: Vocab, db) -> None:
        last = recap(db, sittings(db)[0], db.me())
        st.markdown(f"**{md(last.sitting.label)}**  \n{md(headline(last))}")
        st.dataframe(last.matches, hide_index=True)
        st.dataframe(last.players, hide_index=True, column_config=PERCENT)


BoardTab().run()
