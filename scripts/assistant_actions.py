"""
assistant_actions.py
====================
Carrying out what the assistant was asked to do (assistant_tasks.read's tasks) in the app: open a page or a match,
change a match's type, a note or a goal, the tour, the demo season, docking, the display settings, offline mode,
checking for updates. The chat panel (assistant_ui.py) calls run(), straight away for a task that only moves around
the app, else once its button is pressed. It's apart from reading them, so the browser edition, which answers with
the same assistant but carries out nothing, runs assistant_tasks.py without anything of the Windows app's.
"""

from __future__ import annotations

from typing import Any


def run(task: dict[str, Any], session) -> dict[str, Any]:
    """Do a task (read()'s) in this session: {"text": what was done, "kind": "success" or "warning", "go": a page
    to show next (a key of tab.PAGES) or None, "rerun": whether the whole app should be drawn again}."""
    do, out = task.get("do"), {"text": "", "kind": "success", "go": None, "rerun": False}
    try:
        if do == "go":
            out.update(go=task["page"])
        elif do == "open_match":
            source = session.replays
            if source is None or not source.has(task["source"]):
                out.update(kind="warning", text="Its replay isn't open here: open the replay folder it's in on the "
                                                "**Dashboard**, then ask again.", go="dashboard")
            else:
                session.open_on_dashboard(task["source"])
                out.update(go="dashboard")
        elif do in ("set_type", "note", "goal"):
            with session.stats() as db:
                if do == "set_type":
                    db.set_type(task["ids"], task.get("type"), task.get("stage"))
                elif do == "note":
                    db.save_note(task["id"], task["note"], task.get("vod") or "")
                else:
                    db.save_goal(task["player"], task["stat"], task["target"])
            out.update(text=task.get("done") or "Done.", rerun=True)
        elif do == "tour":
            import welcome

            welcome.open_tour()
            out.update(rerun=True)
        elif do in ("demo", "leave_demo"):
            from sources import demo_active, start_demo, stop_demo

            if do == "demo" and not demo_active():
                start_demo()
            elif do == "leave_demo" and demo_active():
                stop_demo()
            out.update(rerun=True)
        elif do in ("dock", "undock"):
            from app_info import can_dock, send_window_command

            if not can_dock():
                out.update(kind="warning", text="Docking is for the Windows app: it keeps the app at the edge of your "
                                                "screen, next to the game.")
            else:
                send_window_command("dock", edge=task["edge"]) if do == "dock" else send_window_command("undock")
        elif do == "display":
            import display_settings

            now = display_settings.adjust(task["changes"])
            out.update(text=f"Done. Text size: **{now.text}**." if "text" in task["changes"] else "Done.",
                       rerun=True)
        elif do == "offline":
            from connections import set_offline

            kept = "Kept on this computer." if set_offline(task["on"]) else "Kept for this visit."
            out.update(text=("Done: offline mode is on, so nothing goes online. " if task["on"] else
                             "Done: offline mode is off. ") + kept, rerun=True)
        elif do == "updates":
            out.update(_updates())
        else:
            out.update(kind="warning", text="I can't do that one.")
    except Exception as error:  # noqa: BLE001 - say what went wrong, never take the page down
        out.update(kind="warning", text=f"That didn't work: {error}", go=None, rerun=False)
    return out


def _updates() -> dict[str, Any]:
    from app_info import APP_VERSION, RELEASES_URL, is_windows_app

    if not is_windows_app():
        return {"kind": "success", "text": f"You're on version {APP_VERSION}. The website is always the newest; "
                                           "the Windows app tells you on the Dashboard when there's an update."}
    import updates
    from connections import OFFLINE_NOTE, offline

    if offline():
        return {"kind": "warning", "go": "privacy",
                "text": f"You're on version {APP_VERSION}. " + OFFLINE_NOTE.format("I can check for a newer one")}
    update, beta = updates.available()
    if update:
        kind = " (a beta)" if update.get("beta") else ""
        return {"kind": "success", "go": "download",
                "text": f"Version {update['version']}{kind} is out (you have {APP_VERSION}). Get it on **Get the "
                        f"Windows app**, or from [its release page]({update['url']})."}
    found = updates.releases()
    if not found.get("stable"):
        return {"kind": "warning", "text": f"I couldn't reach GitHub to check. You're on {APP_VERSION}: see "
                                           f"[the releases]({RELEASES_URL})."}
    text = f"You're on the newest version, {APP_VERSION}."
    if beta:
        text += (f" There's a beta, {beta['version']}, if you'd like to try what's next (it's still being tested): "
                 "it's on **Get the Windows app**.")
    return {"kind": "success", "text": text}
