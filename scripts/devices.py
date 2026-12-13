"""
devices.py
==========
Sync & devices: one collection of matches on every PC you use the app on (library_sync.py). Pick a folder they can
all reach, in your own cloud drive or anywhere else, and each PC merges the others' matches, notes, teams and goals
into its own. No account with us, so any email or cloud account works; or save a library file and merge it by hand.
Everything that leaves the PC is encrypted with a passphrase (library_crypto.py), so the cloud drive can't read it.
"""

from __future__ import annotations

from datetime import datetime

import pandas as pd
import streamlit as st

from library_crypto import MIN_PASSPHRASE, PASSPHRASE, check_passphrase, sealed_with
from library_sync import FOLDER_NAME, MAX_BYTES, SUFFIX, BadLibrary, LibrarySync, Synced, read, suggested_folders, write
from sources import can_read_local_files
from tab import Tab
from team_runtime import current_team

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
        if current_team():
            st.warning("Sign out of the team account on Team hub first: syncing only ever works on your own stats, "
                       "never a team's.")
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
        passphrase = self.passphrase(typed.strip() and LibrarySync.set_up(typed), "devices_pass")
        if st.button("Sync with this folder", type="primary", key="devices_use",
                     disabled=not typed.strip() or passphrase is None):
            self.start(sync, typed, passphrase)

    @staticmethod
    def passphrase(joining: bool, key: str) -> str | None:
        """The sync passphrase typed: the folder's own when `joining` one another PC set up, or a new one typed twice
        (None until they match)."""
        if joining:
            st.info("Another PC already syncs in this folder: enter the sync passphrase chosen there.",
                    icon=":material/lock:")
            return st.text_input("Sync passphrase", type="password", key=key) or None
        st.write("Choose a **sync passphrase**. Every library file in the folder is encrypted with it, so your cloud "
                 "drive, anyone who gets a copy of the folder, and the developers can't read your matches. You'll "
                 "type it once on each PC that joins.")
        first = st.text_input("Sync passphrase", type="password", key=key,
                              help=f"At least {MIN_PASSPHRASE} characters: a few words you'll remember work well. "
                                   "Nobody can get it back for you, so keep it somewhere safe.")
        again = st.text_input("Type it again", type="password", key=key + "_again")
        if first and again and first != again:
            st.caption(":red[The two don't match yet.]")
        return first if first and first == again else None

    def start(self, sync: LibrarySync, folder: str | None, passphrase: str | None) -> None:
        try:
            sync.use(folder, passphrase)
        except BadLibrary as problem:
            st.error(str(problem))
            return
        except OSError as problem:  # a folder that can't be written: no permission, a full disk, a drive gone
            st.error(f"The app couldn't write to that folder: {problem.strerror or problem}")
            return
        self.sync_now(sync)
        st.rerun()

    def syncing(self, sync: LibrarySync) -> None:
        if sync.needs_passphrase:
            st.warning(sync.needs_passphrase, icon=":material/lock:")
            passphrase = self.passphrase(LibrarySync.set_up(sync.folder), "devices_unlock")
            if st.button("Keep syncing", type="primary", key="devices_unlock_go", disabled=passphrase is None):
                self.start(sync, str(sync.folder), passphrase)
            if st.button("Stop syncing on this PC", key="devices_stop"):
                sync.use(None)
                st.rerun()
            return
        st.success(f"Syncing with **{sync.library_folder}**, encrypted with its sync passphrase",
                   icon=":material/sync:")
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
        with st.expander("Change the sync passphrase"):
            st.caption("The other PCs keep syncing as they are. A PC that joins after this uses the new one.")
            new = self.passphrase(False, "devices_new")
            if st.button("Change it", key="devices_change", disabled=new is None):
                try:
                    sync.change_passphrase(new)
                except BadLibrary as problem:
                    st.error(str(problem))
                except OSError as problem:
                    st.error(f"The app couldn't write to the sync folder: {problem.strerror or problem}")
                else:
                    self.note("success", "The sync passphrase is changed. Use the new one on the next PC that joins.")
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
        try:
            with self.stats() as db:
                result = sync.sync(db)
        except OSError as problem:  # this PC's file couldn't be written: shown, tried again next time
            result = Synced(problems=[f"The app couldn't write to the sync folder: {problem.strerror or problem}"])
        self.session.set("library_sync_result", result)
        self.note("warning" if result.problems else "success", "Synced. " + result.summary())

    # ---------------------------------------------------------- by hand ----

    def by_hand(self, sync: LibrarySync) -> None:
        st.subheader("Without a sync folder")
        st.write("Save your library as one file, take it to the other PC (email it to yourself, a USB stick, a "
                 "chat), and merge it there. The file is encrypted with a passphrase you choose, so the email or chat "
                 "it goes through can't read it. Merging the same file twice changes nothing.")
        passphrase = st.text_input("Passphrase for the file", type="password", key="devices_file_pass",
                                   help=f"At least {MIN_PASSPHRASE} characters. You'll type it to merge the file on "
                                        "the other PC: send it a different way from the file itself.")
        try:
            usable = check_passphrase(passphrase) if passphrase else None
        except BadLibrary as problem:
            st.caption(f":red[{problem}]")
            usable = None

        def library_file() -> bytes:  # made when the button is clicked, not each time the page is drawn
            with self.stats() as db:
                return write(db.library(), sync.device, passphrase=usable)

        st.download_button("Save my library file", library_file, file_name=f"R6 match library{SUFFIX}",
                           mime="application/octet-stream", icon=":material/download:", key="devices_save",
                           disabled=usable is None)
        upload = st.file_uploader("Merge a library file", type=[SUFFIX.lstrip(".")], key="devices_upload",
                                  max_upload_size=MAX_BYTES // 2**20,  # it can't hold more than that unpacked
                                  help=f"A {SUFFIX} file saved from the app on another PC.")
        opening = st.text_input("The file's passphrase", type="password", key="devices_upload_pass") \
            if upload is not None and sealed_with(upload.getvalue()) == PASSPHRASE else None
        if upload is not None and st.button("Merge it into my stats", key="devices_merge"):
            try:
                library = read(upload.getvalue(), key=sync.folder_key, passphrase=opening)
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
        st.caption("Not your replays, settings or team logins. Every library file is encrypted (AES-256-GCM, with a "
                   "key from your passphrase), so the cloud drive, anyone who gets a copy, and the developers see only "
                   "scrambled bytes, and a file that was changed won't open. The app only reads and writes the "
                   "folder: nothing is sent to us. The passphrase can't be recovered by anyone: keep it safe. On "
                   "this PC your stats stay readable to this PC's account, so turn on Windows device encryption "
                   "(BitLocker) to protect them if the PC is lost.")


DevicesTab().run()
