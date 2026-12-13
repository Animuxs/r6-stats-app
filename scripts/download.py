"""
download.py
===========
The "Get the Windows app" page: download link, install steps, updates, the browser
edition, and where Siege keeps its replays.
"""

from __future__ import annotations

import streamlit as st

import app_info
import updates
from connections import OFFLINE_NOTE, offline
from app_info import (APP_NAME, APP_VERSION, HOW_IT_WORKS, NOTICE, RELEASES_URL, WINDOWS_INSTALLER, WINDOWS_ZIP,
                      is_beta, is_windows_app)
from ui import md
from tab import Tab


@st.cache_data(ttl=600, show_spinner=False)
def latest_release() -> dict | None | str:
    """The newest Windows app release, None if there's none yet, or "unknown" if
    GitHub couldn't be reached (then the fixed /releases/latest links are used)."""
    try:
        return app_info.latest_release()
    except (OSError, ValueError):
        return "unknown"


class DownloadTab(Tab):
    """The Windows app's download, install steps and updates, the browser edition, and where replays are."""

    title, name = 'Get the Windows app', 'download'

    def updates(self, release: dict | None | str) -> None:
        """The Windows app's version, a newer one to update to, and betas: what they are, and whether to hear about
        them."""
        beta_note = " (a beta)" if is_beta() else ""
        st.success(f"You're using the Windows app, version {APP_VERSION}{beta_note}.", icon="✅")
        update, beta = updates.available()
        if update:
            st.info(f"Version {update['version']} is available{' (a beta)' if update.get('beta') else ''}.",
                    icon="🆕")
            st.link_button(f"⬇ Download version {update['version']}", update["installer"], type="primary")
            st.caption("Run the downloaded installer: it closes this app, updates it and keeps your stats and "
                       f"shortcuts. [What's new]({update['url']})")
        elif isinstance(release, dict):
            st.caption("This is the newest version.")
        elif offline():
            st.caption(md(OFFLINE_NOTE.format("The app can check for a newer version")))
        else:
            st.link_button("Check for a newer version", RELEASES_URL)
        with st.expander("Betas: try new features early", icon=":material/science:", expanded=bool(beta)):
            st.write("A **beta** is the next version before it's released, for anyone who'd like its new features "
                     "early. It's still being tested, so something may not work right yet: if it does, Ask's "
                     "**Report** button tells the developers. Your stats carry over, and installing a release "
                     "goes back to it any time (a release newer than your beta is offered here when it's out).")
            if beta:
                st.link_button(f"Try beta {beta['version']}", beta["installer"], icon=":material/science:")
                st.caption(f"[What's in it]({beta['url']})")
            elif not is_beta():
                st.caption("There's no beta newer than this version right now.")
            if not is_beta():
                st.toggle("Tell me when there's a beta", value=updates.wants_betas(), key="download_betas",
                          on_change=lambda: updates.set_betas(bool(self.session.get("download_betas"))),
                          help="Shows a line on the Dashboard when there's a beta newer than this version.")

    def render(self) -> None:
        release = "unknown" if offline() else latest_release()  # the fixed links, without asking GitHub
        installer_url = release["installer"] if isinstance(release, dict) else app_info.WINDOWS_DOWNLOAD_URL
        zip_url = (release.get("zip") or app_info.WINDOWS_ZIP_URL) if isinstance(release, dict) else app_info.WINDOWS_ZIP_URL
        notes_url = release["url"] if isinstance(release, dict) else RELEASES_URL
        # releases before 1.6.0 don't have the browser edition
        browser_url = release.get("browser") if isinstance(release, dict) else app_info.BROWSER_EDITION_URL


        if is_windows_app():
            self.updates(release)
        elif release is None:
            st.write(
                f"{APP_NAME} also runs as an app on your PC. It reads your Siege replays straight from the "
                "game's folder, so there's nothing to zip or upload, and your replays never leave your computer."
            )
            st.warning("The Windows app hasn't been published yet. Check back soon.", icon="⏳")
            st.link_button("See releases on GitHub", f"https://github.com/{app_info.GITHUB_REPO}/releases")
        else:
            st.write(
                f"{APP_NAME} also runs as an app on your PC. It reads your Siege replays straight from the "
                "game's folder, so there's nothing to zip or upload, and your replays never leave your computer."
            )
            version = f"version {release['version']} · " if isinstance(release, dict) else ""
            st.link_button("⬇ Download for Windows", installer_url, type="primary")
            st.caption(f"{WINDOWS_INSTALLER} · {version}Windows 10 or 11 (64-bit) · about 65 MB · "
                       f"[release notes]({notes_url})")

            signer = release.get("signer") if isinstance(release, dict) else None
            if signer:
                # signed: Windows names the publisher, but SmartScreen can still hold back a new certificate
                protected = (f"2. Windows may show **Windows protected your PC** while the app's certificate is new to "
                             f"it. Click **More info**, check the publisher is **{md(signer['name'])}**, then click "
                             "**Run anyway**.\n")
            else:
                protected = ("2. If Windows shows **Windows protected your PC**, click **More info**, then **Run anyway**. "
                             "The app isn't code-signed yet, so Windows doesn't recognize it.\n")
            st.subheader("Install")
            st.markdown(
                f"1. Download **{WINDOWS_INSTALLER}** above and open it.\n"
                + protected +
                "3. Click through the installer. It doesn't need an administrator, and it adds "
                f"**{APP_NAME}** to the Start menu (and, if you like, the desktop).\n"
                f"4. Open **{APP_NAME}** from the Start menu. It opens in its own window and shows your latest match."
            )
            st.caption(f"To uninstall, go to **Settings > Apps > Installed apps**, find {APP_NAME}, and choose "
                       f"**Uninstall**. Prefer no installer? Get the [portable zip]({zip_url}) ({WINDOWS_ZIP}): "
                       "extract it and run **R6MatchStats.exe** from the R6MatchStats folder.")

            st.subheader("Check your download")
            st.markdown(
                "Only download the app from this page or its GitHub releases. To make sure your copy is the "
                "one that was published and wasn't changed on the way, compare its SHA-256 fingerprint with "
                "the published one. In PowerShell, in the folder you downloaded it to, run:"
            )
            st.code(f"Get-FileHash .\\{WINDOWS_INSTALLER}", language="powershell")
            sha256 = release.get("sha256") if isinstance(release, dict) else None
            if sha256:
                st.markdown("The **Hash** it prints should be exactly:")
                st.code(sha256.upper(), language=None)
            else:
                st.markdown(f"The **Hash** it prints should match the one for {WINDOWS_INSTALLER} in "
                            f"**{app_info.CHECKSUMS}** on the [release page]({notes_url}).")
            if signer:
                st.markdown(f"It's also code-signed by **{md(signer['name'])}**. Right-click the installer, choose "
                            "**Properties > Digital Signatures**, then **Details > View Certificate > Details**: its "
                            "**Thumbprint** should be:")
                st.code(signer["thumbprint"], language=None)
            st.caption("Every time it opens, the app also checks that none of its own files were changed, added "
                       "or removed since it was installed, and refuses to run if they were.")

        if browser_url:
            st.subheader("Use it in your browser")
            st.write("Not on Windows, or can't install apps? The browser edition is the app as one web page: download it, "
                     "open it in any browser, and drop a match's replay files on it. Your replays are read right in the "
                     "browser tab and never uploaded. It has the scoreboards, the round-by-round breakdown and League & "
                     "Team, but not match history, Ask or the season tracker.")
            st.link_button("⬇ Download the browser edition", browser_url)
            st.caption(f"{app_info.BROWSER_EDITION} · about 13 MB · any modern browser. The first replay you open needs "
                       "an internet connection, to load Python into the page once.")

        st.subheader("Where are my replays?")
        st.markdown(
            "Siege saves each match you play in a **MatchReplay** folder inside the game's install folder, "
            "one folder per match. The app finds it automatically for Steam and Ubisoft Connect installs. "
            "Otherwise, paste the path. The usual places are:\n"
            "- Steam: `C:\\Program Files (x86)\\Steam\\steamapps\\common\\Tom Clancy's Rainbow Six Siege\\MatchReplay`\n"
            "- Ubisoft Connect: `C:\\Program Files (x86)\\Ubisoft\\Ubisoft Game Launcher\\games\\"
            "Tom Clancy's Rainbow Six Siege\\MatchReplay`\n\n"
            "No replays there? Make sure **Match Replay** is turned on in the game's options, then play a match."
        )

        st.subheader("About this app")
        st.markdown(
            f"{NOTICE}\n\n{HOW_IT_WORKS}\n\n"
            "**Your data:** the Windows app works on your PC, and the only thing it asks the internet for is "
            "whether GitHub has a newer version. On the website, uploaded replays are used only to build your "
            "report, and they're deleted once they've gone unused for an hour. Nothing is kept or shared."
        )


DownloadTab().run()
