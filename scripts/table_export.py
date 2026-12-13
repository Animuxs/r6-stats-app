"""
table_export.py
===============
Every table's way out of the app, the same on every page: an Excel workbook, a CSV, or a copy to paste straight into
Google Sheets or Excel (each value in its own cell) or into Discord or a team chat (a lined-up table). The files are
only made when their button is clicked. The text and files themselves come from table_text.py.

    export_menu(rows, "match_history", key="history")   # rows: dicts that share their keys
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

import streamlit as st

from metrics_engine import DISCORD_LIMIT, rows_csv
from spreadsheet import MIME, workbook
from table_text import Rows, file_name, text_table, tsv

PASTE_LIMIT = 500  # rows in the copy for a sheet; the files have every row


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
