"""
devices.py
==========
Sync & devices: one collection of matches on every PC you use the app on (library_sync.py). Pick a folder they can
all reach, in your own cloud drive or anywhere else, and each PC merges the others' matches, notes, teams and goals
into its own. No account with us, so any email or cloud account works; or save a library file and merge it by hand.
"""

from __future__ import annotations

from datetime import datetime

import pandas as pd
import streamlit as st

from library_sync import FOLDER_NAME, SUFFIX, BadLibrary, LibrarySync, Synced, read, suggested_folders, write
from sources import can_read_local_files
from tab import Tab

_OTHER = "Another folder…"


class DevicesTab(Tab):
    title, name = "Sync & devices", "devices"

    def render(self) -> None:
        st.caption("Use the app on more than one computer (a desktop, a laptop, the team's PC) and keep one "
                   "collection of matches. Each PC merges the others' matches, notes, match types, teams and goals "
                   "into its own, so nothing starts from scratch and nothing is counted twice.")
        if not can_read_local_files():
            st.info("Syncing is for the Windows app, where your stats are kept on your own PC. On the website, "
                    "what you upload is kept for this visit only.")
            return
        if self.session.demo:
            st.warning("Leave the demo season from the sidebar first: syncing only ever works on your own stats.")
            return
        sync = LibrarySync()
        self.folder(sync)
        self.by_hand(sync)
        self.what_goes()

    # ----------------------------------------------------------- folder ----

    def folder(self, sync: LibrarySync) -> None:
        st.subheader("Sync folder")
        st.write("Pick a folder every PC can reach: one in **OneDrive, Google Drive, Dropbox or iCloud** (with any "
                 "email or account you already have there), a network folder or a USB stick. There's no account "
                 "to make with us. Pick the same folder on each PC.")
        if sync.folder:
            self.syncing(sync)
        else:
            self.pick(sync)

    def pick(self, sync: LibrarySync) -> None:
        found = [str(p) for p in suggested_folders()]
        choice = st.selectbox("Folder", [*found, _OTHER], key="devices_choice",
                              help="Your cloud drives on this PC are listed. The app makes a folder called "
                                   f"“{FOLDER_NAME}” inside the one you pick.") if found else _OTHER
        typed = choice if choice != _OTHER else st.text_input(
            "Folder", key="devices_typed", placeholder=r"e.g. C:\Users\you\OneDrive",
            help="Paste a folder's address: in File Explorer, right-click it and choose Copy as path.")
        if st.button("Sync with this folder", type="primary", key="devices_use", disabled=not typed.strip()):
            try:
                sync.use(typed)
            except BadLibrary as problem:
                st.error(str(problem))
                return
            self.sync_now(sync)
            st.rerun()

    def syncing(self, sync: LibrarySync) -> None:
        st.success(f"Syncing with **{sync.library_folder}**", icon=":material/sync:")
        result: Synced | None = self.session.get("library_sync_result")
        if result is not None:
            st.caption(("Last sync: " + result.summary()) + (f" From {', '.join(dict.fromkeys(result.merged))}."
                                                            if result.merged and any(result.changed.values()) else ""))
            for problem in result.problems:
                st.warning(problem)
        left, right = st.columns(2)
        if left.button("Sync now", type="primary", width="stretch", key="devices_now"):
            self.sync_now(sync)
            st.rerun()
        if right.button("Stop syncing on this PC", width="stretch", key="devices_stop",
                        help="Your stats stay as they are, here and on the other PCs."):
            sync.use(None)
            self.session.pop("library_sync_result")
            st.rerun()
        devices = sync.devices()
        if devices:
            st.markdown("**PCs syncing here**")
            st.table(pd.DataFrame([{"PC": d["name"] + (" (this one)" if d["this"] else ""),
                                    "Last synced": datetime.fromtimestamp(d["written"]).strftime("%b %d, %Y %H:%M")}
                                   for d in devices]).set_index("PC"))
        st.caption("The app syncs each time it opens, and when you click **Sync now**. Your cloud drive's own app "
                   "carries the folder between PCs: give it a moment after syncing on one PC before opening the "
                   "app on another. Share the folder with your teammates to pool everyone's matches.")

    def sync_now(self, sync: LibrarySync) -> None:
        with self.stats() as db:
            result = sync.sync(db)
        self.session.set("library_sync_result", result)
        self.note("warning" if result.problems else "success", "Synced. " + result.summary())

    # ---------------------------------------------------------- by hand ----

    def by_hand(self, sync: LibrarySync) -> None:
        st.subheader("Without a sync folder")
        st.write("Save your library as one file, take it to the other PC (email it to yourself, a USB stick, a "
                 "chat), and merge it there. Merging the same file twice changes nothing.")

        def library_file() -> bytes:  # made when the button is clicked, not each time the page is drawn
            with self.stats() as db:
                return write(db.library(), sync.device)

        st.download_button("Save my library file", library_file, file_name=f"R6 match library{SUFFIX}",
                           mime="application/octet-stream", icon=":material/download:", key="devices_save")
        upload = st.file_uploader("Merge a library file", type=[SUFFIX.lstrip(".")], key="devices_upload",
                                  help=f"A {SUFFIX} file saved from the app on another PC.")
        if upload is not None and st.button("Merge it into my stats", key="devices_merge"):
            try:
                library = read(upload.getvalue())
            except BadLibrary as problem:
                st.error(str(problem))
                return
            result = Synced()
            with self.stats() as db:
                result.merge(db, library, library["name"])
            self.note("success", "Merged. " + result.summary())
            st.rerun()

    @staticmethod
    def what_goes() -> None:
        st.subheader("What's in a library")
        st.markdown("- The matches you confirmed, with the players you picked in them\n"
                    "- Your notes and video links, match types, stages and leagues\n"
                    "- The teams you built, and everyone's goals")
        st.caption("Not your replays, settings or team logins. The app only reads and writes the folder: nothing is "
                   "sent to us or anyone else, and the developers can't see it. Anyone who can open the folder can "
                   "read the files in it, so keep it to a folder only you, or your team, can open.")


DevicesTab().run()
