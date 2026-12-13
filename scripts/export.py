"""
export.py
=========
Export & share: the season, or any part of it, as one Excel workbook (a sheet for each table), CSV files or JSON,
to open in Excel or Google Sheets, keep, or send to the team; and any one of its tables copied for a sheet or a
chat. The files are made on this computer when their button is clicked (season_export.py works out the tables).
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any

import streamlit as st

import match_types
import sources
from season_export import SHEETS, Rows, SeasonExport, played
from spreadsheet import MIME, workbook
from stats_db import StatsDB
from tab import Tab
from table_export import export_menu
from table_text import as_json, csv_files, file_name


def tables(path: Path, match_ids: list[str] | None, me: str | None, names: list[str]) -> dict[str, Rows]:
    """The sheets, from the stats database at `path`. A download is made after the page is drawn, outside it, so it
    opens the database itself."""
    with StatsDB(path) as db:
        return SeasonExport(db, match_ids, me).sheets(names)


def _day(row: dict[str, Any]) -> date | None:
    when = played(row.get("played_at"))
    return when.date() if isinstance(when, datetime) else None


class ExportTab(Tab):
    title, name = "Export & share", "export"

    def render(self) -> None:
        st.caption("Your stats, out of the app: one Excel workbook with a sheet for each table, to open in Excel or "
                   "Google Sheets, keep, or send to your team. It's made on this computer when you click: nothing "
                   "is uploaded.")
        with self.stats() as db:
            if not self.has_matches(db):
                return
            me = db.me()
            every = db.match_list(me)
            st.subheader("Which matches")
            rows, picked = match_types.pick(every, "export", maps=True)
            rows = self.between(rows)
            ids = None if len(rows) == len(every) else [r["match_id"] for r in rows]
            st.caption(f"**{match_types.matches(len(rows))}**" + (f" · {picked}" if picked else ""))
            st.subheader("What to include")
            names = self.choose()
            self.downloads(ids, me, names, file_name(f"r6 stats {picked or 'season'}"), bool(rows))
            if rows and names:
                self.preview(db, ids, me, names)
        self.how_to()

    def between(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The matches played between the days picked (every day there are matches, at first)."""
        days = sorted(d for d in map(_day, rows) if d)
        if len(set(days)) < 2:
            return rows
        picked = st.date_input("Played between", (days[0], days[-1]), min_value=days[0], max_value=days[-1],
                               key=f"export_dates_{days[0]}_{days[-1]}", format="YYYY-MM-DD")  # new matches: every day again
        first, last = (tuple(picked) + (days[-1],) * 2)[:2] if picked else (days[0], days[-1])
        return [r for r in rows if (day := _day(r)) is None or first <= day <= last]

    def choose(self) -> list[str]:
        """The sheets ticked, in the workbook's order."""
        columns = st.columns(2)
        return [s.name for i, s in enumerate(SHEETS)
                if columns[i % 2].checkbox(s.name, value=s.usual, key=f"export_sheet_{i}", help=s.about)]

    def downloads(self, ids: list[str] | None, me: str | None, names: list[str], base: str, any_matches: bool) -> None:
        path = sources.stats_db_path()
        made = lambda: tables(path, ids, me, names)  # noqa: E731
        off = not (names and any_matches)
        excel, csv, raw, _ = st.columns([1.3, 1, 1, 1.2])
        excel.download_button("Excel workbook", lambda: workbook(made()), file_name=f"{base}.xlsx", mime=MIME,
                              icon=":material/table_view:", type="primary", width="stretch", disabled=off,
                              on_click="ignore", key="export_xlsx",
                              help="A sheet for each table you ticked, for Excel, Google Sheets, LibreOffice or Numbers")
        csv.download_button("CSV files", lambda: csv_files(made()), file_name=f"{base}_csv.zip", mime="application/zip",
                            icon=":material/csv:", width="stretch", disabled=off, on_click="ignore", key="export_csv",
                            help="A CSV file for each table, in one zip")
        raw.download_button("JSON", lambda: as_json(made()), file_name=f"{base}.json", mime="application/json",
                            icon=":material/data_object:", width="stretch", disabled=off, on_click="ignore",
                            key="export_json", help="Every table in one file, for your own scripts and programs")
        if not names:
            st.caption("Tick a table to export.")

    def preview(self, db: StatsDB, ids: list[str] | None, me: str | None, names: list[str]) -> None:
        """One table at a time, as it will be exported, with ways to copy it into a sheet or a chat."""
        st.subheader("Look before you export")
        name = st.selectbox("Table", names, key="export_preview", label_visibility="collapsed")
        rows = SeasonExport(db, ids, me).sheets([name])[name]
        if not rows:
            st.caption("Nothing in this table for these matches.")
            return
        st.dataframe(rows, hide_index=True, height=300)
        export_menu(rows, f"r6 {name}", key="export_one", sheet=name, label=f"Export {name.lower()} only")

    @staticmethod
    def how_to() -> None:
        with st.expander("Into Google Sheets, Excel or your team's chat", icon=":material/help:"):
            st.markdown(
                "- **Google Sheets**: download the workbook, then in Google Sheets choose *File > Import > Upload* "
                "and pick it. *Insert new sheet(s)* adds its sheets to a sheet you already have; *Replace "
                "spreadsheet* updates one you made from an earlier export. Or drop the file in Google Drive and open "
                "it with Google Sheets.\n"
                "- **Excel**: open the file. For a sheet of your own that keeps up with new matches, save each export "
                "over the last one and use *Data > Get Data > From File > From Excel Workbook* in your sheet: "
                "*Refresh All* reads the newest numbers.\n"
                "- **Your team**: send the workbook in Discord or by email, or use **Export** under a table to paste "
                "it lined up in a message.\n"
                "- **Other programs**: the CSV files open in anything; the JSON has every table, for scripts.\n\n"
                "Dates are real dates (sort and filter by them), numbers are numbers, and a gamertag that starts "
                "like a formula stays text, so opening a teammate's file can't run anything.")


ExportTab().run()
