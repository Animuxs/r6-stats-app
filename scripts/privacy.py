"""
privacy.py
==========
Privacy & offline: where your stats are kept (on this computer, for nobody else), everything the app reaches on
the internet and when (connections.py), and offline mode, which turns all of it off.
"""

from __future__ import annotations

import pandas as pd
import streamlit as st

from connections import CONNECTIONS, NEVER_SENT, offline, set_offline
from parse_cache import FOLDER_NAME
from sources import can_read_local_files
from stats_db import default_path
from tab import Tab

_SWITCH = "privacy_offline"


class PrivacyTab(Tab):
    title, name = "Privacy & offline", "privacy"

    def render(self) -> None:
        here = can_read_local_files()
        self.kept(here)
        self.offline_mode(here)
        self.online()

    @staticmethod
    def kept(here: bool) -> None:
        st.subheader("Your stats stay yours")
        if not here:
            st.write("You're using the app from another computer, or on the website: the replays you upload and "
                     "the stats read from them are kept apart from everyone else's, for this visit, and deleted "
                     "after an hour unused. The Windows app keeps everything on your own PC instead.")
            return
        st.write("Your replays are read where Siege saves them, and never copied or sent anywhere. Your matches, "
                 "stats, notes, goals, team boards and settings are kept on this computer, in one folder. Nobody "
                 "else can see them, the developers included: the app has no account, no server of its own and "
                 "no analytics.")
        st.code(str(default_path().parent), language=None)
        st.caption(f"Your stats are in `{default_path().name}`, the replays already read in `{FOLDER_NAME}`, and "
                   "your settings in the `.json` files. Copy the folder to back them up; delete it to forget them. "
                   "To share stats with your team, use **Export & share**. To keep the same stats on another PC, "
                   "**Sync & devices** encrypts your library into a folder in your own cloud drive, never a server "
                   "of ours.")
        left, right = st.columns(2)
        left.page_link("export.py", label="Export & share", icon=":material/ios_share:")
        right.page_link("devices.py", label="Sync & devices", icon=":material/sync:")

    def offline_mode(self, here: bool) -> None:
        st.subheader("Offline mode")
        st.toggle("Offline mode", value=offline(), key=_SWITCH,
                  on_change=lambda: set_offline(bool(self.session.get(_SWITCH))),
                  help="Nothing goes online: no update check, no roster or event downloads, no web fonts or "
                       "logos, and no reports sent.")
        st.caption("Everything works the same, from your replays: pages use the fonts already on your computer, "
                   "logos saved as a web address aren't shown, and updates, rosters and events wait until it's off. "
                   + ("Kept on this computer." if here else "Kept for this visit."))

    @staticmethod
    def online() -> None:
        st.subheader("What goes online, and when")
        stopped = offline()
        # a plain table: its words wrap and follow the text size, where a grid would scroll them out of sight
        st.table(pd.DataFrame([{"What": c.what,
                                "Now": "Off" if stopped else "On" if c.automatic else "When you click",
                                "Where": c.where, "When": c.when, "What goes with it": c.sends}
                               for c in CONNECTIONS]).set_index("What"))
        st.markdown("**Never sent anywhere**, online or off:\n\n" + "\n".join(f"- {t}" for t in NEVER_SENT))
        st.caption("The app never connects to the game, Ubisoft's servers or your Ubisoft account. Links you open "
                   "(a VOD, a release page) open in your browser as any link does.")


PrivacyTab().run()
