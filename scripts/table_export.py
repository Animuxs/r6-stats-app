"""
table_export.py
===============
Every table's way out of the app, the same on every page: an Excel workbook, a CSV, or a copy to paste straight into
Google Sheets or Excel (each value in its own cell) or into Discord or a team chat (a lined-up table). The files are
only made when their button is clicked.

    export_menu(rows, "match_history", key="history")   # rows: dicts that share their keys
"""

from __future__ import annotations

import json
import math
import zipfile
from collections.abc import Callable, Mapping, Sequence
from io import BytesIO
from typing import Any

import streamlit as st

from metrics_engine import chat_safe, rows_csv, sheet_safe
from spreadsheet import MIME, workbook

Rows = Sequence[Mapping[str, Any]]
DISCORD_LIMIT = 2000  # characters in one Discord message
PASTE_LIMIT = 500  # rows in the copy for a sheet; the files have every row


def _shown(value: Any) -> str:
    """A value as a table on a page shows it: numbers to two decimals at most, nothing for no number."""
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return ""
    if isinstance(value, float):
        return f"{value:.2f}".rstrip("0").rstrip(".")
    return str(value)


def _fields(rows: Rows) -> list[str]:
    return list(dict.fromkeys(k for r in rows for k in r))


def tsv(rows: Rows) -> str:
    """The rows as tab-separated text: pasted into Google Sheets or Excel, each value lands in its own cell, numbers
    in full. A value that starts like a formula is pasted as text (metrics_engine.sheet_safe), and tabs and line
    breaks in a value become spaces, so nothing spills into the next cell."""
    def cell(value: Any) -> str:
        if value is None or (isinstance(value, float) and not math.isfinite(value)):
            return ""
        return " ".join(str(sheet_safe(value)).replace("\t", " ").splitlines())

    fields = _fields(rows)
    return "\n".join("\t".join(cell(v) for v in line) for line in [fields, *([r.get(f) for f in fields] for r in rows)])


def text_table(rows: Rows, limit: int = DISCORD_LIMIT) -> tuple[str, int]:
    """The rows lined up in columns, in a code block, for Discord or a team chat: (text, rows it holds). As many
    rows as fit in one message of `limit` characters; numbers line up on the right. A name can't break the table:
    line breaks in it become spaces, and backticks (which would end the code block) become quotes."""
    def shown(value: Any) -> str:
        return " ".join(_shown(value).split()).replace("`", "'")

    keys = _fields(rows)
    fields = [shown(k) for k in keys]
    numeric = [all(v is None or (isinstance(v, (int, float)) and not isinstance(v, bool)) for v in (r.get(f) for r in rows))
               for f in keys]

    def lines(cells: list[list[str]]) -> list[str]:
        widths = [max([len(f), *(len(c[i]) for c in cells)]) for i, f in enumerate(fields)]
        line = lambda values: "  ".join(v.rjust(w) if right else v.ljust(w)  # noqa: E731
                                        for v, w, right in zip(values, widths, numeric)).rstrip()
        return [line(fields), "  ".join("-" * w for w in widths), *(line(c) for c in cells)]

    cells = [[shown(r.get(k)) for k in keys] for r in rows[:max(0, limit) // 4]]  # more can't fit
    fits = len(cells)
    while fits and len("\n".join(lines(cells[:fits]))) + 8 > limit:  # 8: the ``` fences and their line breaks
        fits -= 1
    return "```\n" + "\n".join(lines(cells[:fits])) + "\n```", fits


def chat_message(words: str, tables: Mapping[str, Rows], limit: int = DISCORD_LIMIT) -> str:
    """`words`, then each table under its name, lined up, in one chat message of at most `limit` characters. A
    table that doesn't fit whole shows the rows that do and says how many are left out; the tables after it are
    left out too, so what's sent is always the start of the full message."""
    text = chat_safe(words)[:limit]
    for name, rows in tables.items():
        if not rows:
            continue
        heading, more = f"\n**{chat_safe(name)}**\n", f"\n…and {len(rows):,} more rows"  # the most `more` can be
        room = limit - len(text) - len(heading) - len(more)
        table, fits = text_table(rows, room) if room > 0 else ("", 0)
        if not fits:
            break
        text += heading + table + (f"\n…and {len(rows) - fits:,} more rows" if fits < len(rows) else "")
        if fits < len(rows):
            break
    return text


def file_name(name: str) -> str:
    """A name a file can have on any computer: letters, digits, spaces, dashes and underscores."""
    kept = "".join(c if c.isalnum() or c in " -_" else " " for c in name)
    return "_".join(kept.split()) or "r6_stats"


def csv_files(sheets: Mapping[str, Rows]) -> bytes:
    """Tables as CSV files in one zip, a file each, named after them."""
    out = BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, rows in sheets.items():
            z.writestr(f"{file_name(name)}.csv", rows_csv(list(rows)))
    return out.getvalue()


def as_json(sheets: Mapping[str, Rows]) -> bytes:
    """Tables as one JSON file, {name: rows}; a date as "YYYY-MM-DD HH:MM:SS", as the app keeps them."""
    return json.dumps(dict(sheets), default=str, ensure_ascii=False, indent=1).encode("utf-8")


def export_menu(rows: Rows | Callable[[], Rows], name: str, *, key: str, sheet: str | None = None,
                label: str = "Export", where: Any = st, extra: Mapping[str, Rows] | None = None) -> None:
    """A menu to take the table away: Excel (with `extra` tables as more sheets), CSV, or copied for a sheet or a
    chat. `rows` may be a function that makes them (then only the downloads ask for it: no copies)."""
    base = file_name(name)
    menu = where.popover(label, icon=":material/ios_share:", help="Excel, CSV, Google Sheets or Discord")
    made = rows if callable(rows) else (lambda: rows)

    def excel() -> bytes:
        return workbook({sheet or name.replace("_", " ").capitalize(): made(), **(extra or {})})

    menu.download_button("Excel workbook (.xlsx)", excel, file_name=f"{base}.xlsx", mime=MIME,
                         icon=":material/table_view:", width="stretch", key=f"{key}_xlsx", on_click="ignore",
                         help="Opens in Excel, Google Sheets (File > Import), LibreOffice and Numbers.")
    menu.download_button("CSV", lambda: rows_csv(list(made())).encode("utf-8"), file_name=f"{base}.csv",
                         mime="text/csv", icon=":material/csv:", width="stretch", key=f"{key}_csv", on_click="ignore",
                         help="Plain values, for any spreadsheet or program.")
    if callable(rows):
        return
    menu.caption("**Paste into Google Sheets or Excel**: copy this (the icon at its corner), click a cell in your "
                 "sheet and paste. Each value lands in its own cell.")
    shown = rows[:PASTE_LIMIT]
    menu.code(tsv(shown), language=None, height=120)
    if len(rows) > len(shown):
        menu.caption(f"The first {len(shown):,} rows: download the workbook for all {len(rows):,}.")
    chat, fits = text_table(rows)
    menu.caption("**Paste into Discord** or a team chat, lined up:")
    menu.code(chat, language=None, height=120)
    if fits < len(rows):
        menu.caption(f"The first {fits} of {len(rows)} rows: one Discord message holds {DISCORD_LIMIT:,} characters.")
