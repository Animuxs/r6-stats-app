"""
display.py
==========
Display & accessibility: text size, contrast, the colors of a win and a loss, headings, line spacing and
animations; and where things are: the menu, the page width, the assistant's corner, the page the app opens on and
the pages taken out of the menu. Each change shows straight away, on every page (display_settings.py keeps them).
"""

from __future__ import annotations

import streamlit as st

from display_settings import (CONTRASTS, CORNERS, HEADINGS, RESULT_COLORS, SPACINGS, TEXT_SIZES, WIDTHS, Display,
                              apply, current, saved_here)
from menu import KEPT, POSITIONS, TITLES
from tab import Tab

# each setting's widget
KEYS = {"text": "display_text", "contrast": "display_contrast", "results": "display_results",
        "headings": "display_headings", "spacing": "display_spacing", "motion": "display_motion",
        "width": "display_width", "menu": "display_menu", "assistant": "display_assistant",
        "start": "display_start", "hidden": "display_hidden"}
_MENU_PLACES = {"top": "Along the top", "sidebar": "In the sidebar"}


class DisplayTab(Tab):
    title, name = "Display & accessibility", "display"

    def _changed(self) -> None:
        """A setting changed: use them all from now on (before the page is drawn again, so it shows at once)."""
        apply(Display.clean({name: self.session.get(key) for name, key in KEYS.items()}))

    def _reset(self) -> None:
        for key in KEYS.values():
            self.session.pop(key)
        apply(Display())

    def render(self) -> None:
        st.caption("Make the app easier to read and use. Each change shows straight away, on every page. "
                   + ("Saved on this computer for next time, for you only: nothing is sent anywhere."
                      if saved_here() else "Kept for this visit."))
        now = current()
        left, right = st.columns(2, gap="large")
        with left:
            self.reading(now)
        with right:
            self.layout(now)
        st.divider()
        st.button("Back to the usual look", icon=":material/restart_alt:", on_click=self._reset, key="display_reset",
                  disabled=not now.changed())

    def _radio(self, label: str, choices, value, key: str, **options) -> None:
        choices = list(choices)
        st.radio(label, choices, index=choices.index(value), key=KEYS[key], horizontal=True, on_change=self._changed,
                 **options)

    def reading(self, now: Display) -> None:
        st.subheader("Reading")
        st.select_slider("Text size", list(TEXT_SIZES), value=now.text, key=KEYS["text"], on_change=self._changed,
                         help="Every page's text, tables and scoreboards. Charts keep their own size.")
        self._radio("Contrast", CONTRASTS, now.contrast, "contrast",
                    help="High: brighter text and borders, small print as bright as the rest, links underlined.")
        self._radio("Headings", HEADINGS, now.headings, "headings",
                    help="Team style is condensed capitals; plain headings are ordinary words, easier to read.")
        self._radio("Line spacing", SPACINGS, now.spacing, "spacing",
                    help="Roomy: more space between lines, letters and words, which some find easier to read.")
        st.subheader("Colors")
        self._radio("A win and a loss", RESULT_COLORS, now.results, "results",
                    help="Blue and orange stay apart for red-green colour blindness. A result always has a word "
                         "or a sign with it too.")
        st.markdown('<span class="chip pos">Won</span> <span class="chip neg">Lost</span> '
                    '<span class="pos">+3</span> <span class="neg">−2</span>', unsafe_allow_html=True)
        st.toggle("Animations", value=now.motion, key=KEYS["motion"], on_change=self._changed,
                  help="Off: nothing slides, fades or spins.")
        st.page_link("appearance.py", label="Your team's colors and logo are on Team Theme", icon=":material/palette:")

    def layout(self, now: Display) -> None:
        st.subheader("Where things are")
        self._radio("Menu", POSITIONS, now.menu, "menu", format_func=_MENU_PLACES.__getitem__)
        self._radio("Page width", WIDTHS, now.width, "width",
                    help="Centered keeps lines shorter on a wide screen.")
        self._radio("Assistant button", CORNERS, now.assistant, "assistant")
        pages = list(TITLES)
        st.selectbox("Open the app on", pages, index=pages.index(now.start), format_func=TITLES.__getitem__,
                     key=KEYS["start"], on_change=self._changed)
        st.multiselect("Take out of the menu", [p for p in pages if p not in KEPT], default=list(now.hidden),
                       format_func=TITLES.__getitem__, key=KEYS["hidden"], on_change=self._changed,
                       placeholder="Pages you don't use",
                       help="They're still a link away on other pages, and the assistant still opens them.")


DisplayTab().run()
