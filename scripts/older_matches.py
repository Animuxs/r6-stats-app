"""
older_matches.py
================
What the matches added by an earlier version lack, which their replays read again give: their rounds' opening duels
(data version 5), their players' clutch attempts (6), their rounds before overtime (7) and their players' Ubisoft
accounts (8), which count a player who changed their name as one player. StatsDB.to_fill lists them
and StatsDB.fill_in counts one; this counts them all in one click wherever that's offered: Match History for every
one, Team Analytics for the ones its opening duel numbers leave out. Nothing else about a match changes: its players
and numbers stay as confirmed.
"""

from __future__ import annotations

import streamlit as st

import match_types
from session import Session
from sources import match_label

# what each of StatsDB.to_fill's flags says a match lacks
LACKS = {"openings": "opening duels", "clutch_attempts": "clutch attempts", "overtime": "overtime rounds",
         "accounts": "players' name changes"}


def lacking(rows: list[dict]) -> str:
    """What these matches (StatsDB.to_fill's rows) lack between them: "opening duels, clutch attempts and overtime
    rounds"."""
    said = [what for key, what in LACKS.items() if any(r[key] for r in rows)]
    return ", ".join(said[:-1]) + " and " + said[-1] if len(said) > 1 else "".join(said)


def _open_here(rows: list[dict]) -> list[dict]:
    """Those of these matches (StatsDB.to_fill's rows) whose replays are open here."""
    source = Session().replays
    return [r for r in rows if source is not None and source.adds_to_stats and source.has(r["source"])]


def readable(rows: list[dict]) -> list[dict]:
    """Those of these matches (StatsDB.to_fill's rows) whose replays are open here, to be counted. Not one whose
    replay folder has more round files now than when it was added: its rounds wouldn't line up with the ones saved,
    and Match History's Update, which reads it whole again, counts these too."""
    source = Session().replays
    return [r for r in _open_here(rows) if source.round_files(r["source"]) <= r["files"]]


def how_to_count(rows: list[dict]) -> str:
    """How to count these matches (StatsDB.to_fill's rows) when none of them is readable() here."""
    if _open_here(rows):  # each with more rounds in its replay folder now
        return ("Update them on **Match History** first: reading them again with their new rounds counts these "
                "too.")
    return "To count them, open the replay folder they're in on the **Dashboard**, then come back here."


def count(older: list[dict], note: str) -> None:
    """Read these matches (readable()'s rows) again from their replays and count what they lack, with a progress bar;
    says how it went on the next run, in the note left under `note`."""
    session = Session()
    source = session.replays
    bar = st.progress(0.0, text=f"Counting the {lacking(older)} from your replays…")
    counted, failed = 0, []
    with session.stats() as db, db.adding_many():
        for done, r in enumerate(older, 1):
            parsed = source.open(r["source"])
            if not isinstance(parsed, Exception) and db.fill_in(r["match_id"], parsed[0]):
                counted += 1
            else:
                failed.append(match_label(r["source"], r))
            bar.progress(done / len(older))
    bar.empty()
    text = f"Counted the {lacking(older)} of {match_types.matches(counted)}." if counted else "Nothing was counted."
    if failed:
        text += f" Couldn't read {match_types.matches(len(failed))}: " + "; ".join(failed[:5]) + (
            "…" if len(failed) > 5 else ".")
    session.leave_note(note, "warning" if failed else "success", text)
