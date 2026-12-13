"""
updates.py
==========
Telling Windows app users about a newer version where they'll see it: a banner at the top of the Dashboard, the
page the app opens on, when GitHub has a newer release than this one (with a button that downloads it), and a
line about the newest beta for anyone who'd like to try what's coming before it's released, knowing it's still
being tested. People on a beta are offered the next beta, and the release once it's out. Betas can be left out
from the line itself or on Get the Windows app, which says all of this too.
"""

from __future__ import annotations

import streamlit as st

import app_info
from app_info import APP_VERSION, desktop_data_dir, is_beta, is_windows_app, newer
from connections import offline
from desktop_settings import save_setting, setting
from session import Session

_HIDDEN = "update_hidden"  # "Not now": no banner until the app starts again
_BETAS = "beta_notices"    # desktop-settings.json: tell me about betas (on unless turned off)


@st.cache_data(ttl=3600, show_spinner=False)
def releases() -> dict[str, dict | None]:
    """The newest release and beta on GitHub (app_info.latest_releases, without the installers' checksums),
    checked at most once an hour; neither when GitHub can't be reached."""
    try:
        return app_info.latest_releases(details=False)
    except (OSError, ValueError, KeyError, TypeError):
        return {"stable": None, "beta": None}


def wants_betas() -> bool:
    """Whether to say when there's a beta to try (yes, unless turned off)."""
    return setting(desktop_data_dir(), _BETAS, True)


def set_betas(wanted: bool) -> None:
    try:
        save_setting(desktop_data_dir(), _BETAS, wanted)
    except OSError:
        pass  # said for now, just not remembered


def available() -> tuple[dict | None, dict | None]:
    """(the release to update to, a beta to try), either None. On a release, the update is the newest release
    newer than this one, and the beta one newer than that (if betas are wanted). On a beta, the update is the
    newest of the two that's newer than this one (the release a beta was for counts as newer), with no beta to
    try besides."""
    if offline():
        return None, None  # not even asked
    found = releases()
    stable, beta = found.get("stable"), found.get("beta")
    newest = [r for r in (stable, beta) if r and newer(r["version"])]
    if is_beta():
        return max(newest, key=lambda r: app_info.version_key(r["version"]), default=None), None
    update = stable if stable in newest else None
    return update, beta if beta in newest and wants_betas() else None


def banner() -> None:
    """The Dashboard's banner: a newer version to update to, or a beta to try (the Windows app only)."""
    session = Session()
    if not is_windows_app() or session.get(_HIDDEN):
        return
    update, beta = available()
    if update:
        which = "beta " if update.get("beta") else ""
        text, buttons = st.columns([3, 1], vertical_alignment="center")
        text.info(f"**Version {update['version']} is out.** You have {APP_VERSION}. "
                  + ("It's a beta: new features still being tested. " if update.get("beta") else "")
                  + f"[What's new]({update['url']})", icon=":material/system_update:")
        buttons.link_button(f"Update to {which}{update['version']}", update["installer"], type="primary",
                            icon=":material/download:", width="stretch",
                            help="Downloads the installer. Run it: it closes this app, updates it, and keeps your "
                                 "stats, settings and shortcuts.")
        buttons.button("Not now", key="update_later", on_click=session.set, args=(_HIDDEN, True), type="tertiary",
                       width="stretch", help="Hides this until the app starts again.")
    if beta:  # under the update, if there's one too
        text, buttons = st.columns([3, 1], vertical_alignment="center")
        text.caption(f":material/science: **Beta {beta['version']} is out** if you'd like to try what's next before "
                     "it's released. It's still being tested, so something may not work right yet. Your stats carry "
                     f"over, and installing a release goes back any time. [What's in it]({beta['url']})")
        buttons.link_button("Try the beta", beta["installer"], icon=":material/science:", width="stretch",
                            help="Downloads the beta's installer. Run it to update this app to the beta.")
        buttons.button("Don't show betas", key="update_no_betas", on_click=set_betas, args=(False,),
                       type="tertiary", width="stretch",
                       help="You'll still hear about releases. Turn betas back on from Get the Windows app.")
