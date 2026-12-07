"""
chart_view.py
=============
Draws a chart_engine.Chart with Altair, in the school theme's accent: lines and areas for progression,
bars (grouped, horizontal or stacked) for comparisons, a donut for shares, dots for two stats against
each other, a heatmap for two groupings, and histograms and box plots for how a stat is spread.
The Charts tab's Advanced options add lines across it (an average, a goal, a value), a trend line, the
values on the bars and points, stacked bars as shares, a stat axis that needn't start at zero, and colors.
Shared by the Charts tab, the Ask page and the assistant's panel.
"""

from __future__ import annotations

import json
from datetime import datetime

import altair as alt
import streamlit as st

from branding import current_theme, readable_accent
from chart_engine import SCHEMES, Chart

_SCHEME = "tableau10"
_MUTED = "#a8b8ca"  # what's written on the chart: names, values, the lines' labels


def _day(stamp: str) -> str:
    """ "2026-09-30 20:10:00" -> "Sep 30"; anything else as it is."""
    try:
        return datetime.strptime(str(stamp)[:10], "%Y-%m-%d").strftime("%b %d").replace(" 0", " ")
    except ValueError:
        return str(stamp)


def _by_match(chart: Chart) -> tuple[alt.Chart, alt.X]:
    """The chart's data with each match one step along, oldest first (every series on the same steps, so two
    players' lines still line up), and an axis labelled with the matches' days."""
    stamps = sorted({str(r["x"]) for r in chart.rows})
    step = {stamp: i for i, stamp in enumerate(stamps)}
    values = [dict(r, step=step[str(r["x"])]) for r in chart.rows]
    days = json.dumps([_day(stamp) for stamp in stamps])
    x = alt.X("step:Q", title="Match, oldest to newest", scale=alt.Scale(domain=[0, max(len(stamps) - 1, 1)]),
              axis=alt.Axis(tickMinStep=1, labelAngle=-35, labelExpr=f"{days}[datum.value] || ''"))
    return alt.Chart(alt.Data(values=values)), x


def _by_position(chart: Chart) -> tuple[alt.Chart, alt.X]:
    """The chart's data with each x one step along, in the order it comes (so a trend line can be worked out
    across maps or rounds), and an axis labelled with them."""
    names = list(dict.fromkeys(str(r["x"]) for r in chart.rows))
    step = {name: i for i, name in enumerate(names)}
    values = [dict(r, step=step[str(r["x"])]) for r in chart.rows]
    x = alt.X("step:Q", title=chart.x_label, scale=alt.Scale(domain=[0, max(len(names) - 1, 1)]),
              axis=alt.Axis(tickMinStep=1, labelAngle=-35, labelExpr=f"{json.dumps(names)}[datum.value] || ''"))
    return alt.Chart(alt.Data(values=values)), x


def _lines_across(chart: Chart, color_scale: alt.Scale | None, horizontal: bool) -> alt.LayerChart | None:
    """The chart's average, goal or value lines, each with its label."""
    if not chart.references:
        return None
    data = alt.Chart(alt.Data(values=chart.references))
    by_series = color_scale is not None and any(r.get("series") for r in chart.references)
    color = alt.Color("series:N", scale=color_scale, legend=None) if by_series else alt.value(_MUTED)
    where = {"x": alt.X("y:Q")} if horizontal else {"y": alt.Y("y:Q")}
    rule = data.mark_rule(strokeDash=[6, 4], strokeWidth=1.5).encode(**where, color=color,
                                                                      tooltip=[alt.Tooltip("label:N", title="Line")])
    # the label at the far end, away from the first (often the tallest) bar
    text = data.mark_text(align="left" if horizontal else "right", dx=4 if horizontal else -4,
                          dy=0 if horizontal else -7, fontSize=11, fontWeight="bold").encode(
        **where, **({"y": alt.value(8)} if horizontal else {"x": alt.value({"expr": "width"})}), text="label:N",
        color=color)
    return rule + text


def altair_chart(chart: Chart, height: int = 320) -> alt.Chart:
    """The Altair chart for `chart` (which has rows)."""
    spec = chart.spec
    accent = readable_accent(current_theme()["primary"])
    data = alt.Data(values=chart.rows)
    fmt = chart.y_format
    scale = alt.Scale(zero=spec.zero)
    y = alt.Y("y:Q", title=chart.y_label, axis=alt.Axis(format=fmt), scale=scale)
    series = bool(chart.series_label)
    scheme = alt.Scale(scheme=spec.scheme if spec.scheme in SCHEMES else _SCHEME)
    color = alt.Color("series:N", title=chart.series_label, scale=scheme) if series else alt.value(accent)
    tip_y = alt.Tooltip("y:Q", title=chart.y_label, format=fmt)
    base = alt.Chart(data)
    extra = []  # trend lines and values, drawn over it
    horizontal = False

    if spec.kind in ("line", "area"):
        temporal = spec.x == "match"
        if temporal:  # one step per match: a night of three matches is three points, not a spike
            base, x = _by_match(chart)
        elif spec.trend:  # a trend line needs the x's to be steps along
            base, x = _by_position(chart)
        else:
            x = alt.X("x:N", title=chart.x_label, sort=None, axis=alt.Axis(labelAngle=-35, labelLimit=160))
        tips = [alt.Tooltip("label:N", title="Match" if temporal else chart.x_label), tip_y]
        if series:
            tips.insert(0, alt.Tooltip("series:N", title=chart.series_label))
        enc = base.encode(x=x, y=y, color=color, tooltip=tips)
        drawn = enc.mark_area(opacity=0.35, line=True) if spec.kind == "area" else enc.mark_line(point=True)
        if spec.trend:
            trend = base.transform_regression("step", "y", groupby=["series"] if series else [])
            extra.append(trend.mark_line(strokeDash=[6, 4], strokeWidth=2, opacity=0.9).encode(
                x=alt.X("step:Q"), y=alt.Y("y:Q"), color=color if series else alt.value(_MUTED)))
        if spec.labels:
            extra.append(base.mark_text(dy=-10, fontSize=10).encode(x=x, y=y, text=alt.Text("y:Q", format=fmt),
                                                                     color=color if series else alt.value(_MUTED)))
    elif spec.kind == "hbar":
        horizontal = True
        bars_y = alt.Y("x:N", title=None, sort="-x" if not series and spec.sort == "default" else None,
                       axis=alt.Axis(labelLimit=200))
        bars_x = alt.X("y:Q", title=chart.y_label, axis=alt.Axis(format=fmt), scale=scale)
        offset = {"yOffset": "series:N"} if series else {}
        drawn = base.mark_bar().encode(
            y=bars_y, x=bars_x, color=color, **offset,
            tooltip=[alt.Tooltip("x:N", title=chart.x_label), tip_y] + ([alt.Tooltip("series:N")] if series else []))
        if spec.labels:
            extra.append(base.mark_text(align="left", dx=4, fontSize=10, color=_MUTED).encode(
                y=bars_y, x=bars_x, text=alt.Text("y:Q", format=fmt), **offset))
        height = max(height, 26 * len({r["x"] for r in chart.rows}) * (1 + series))
    elif spec.kind in ("bar", "stacked"):
        x = alt.X("x:N", title=None, sort=None, axis=alt.Axis(labelAngle=-35, labelLimit=180))
        shares = spec.kind == "stacked" and spec.normalize
        if shares:
            y = alt.Y("y:Q", title=f"Share of {chart.y_label.lower()}", stack="normalize", axis=alt.Axis(format="%"))
        enc = dict(x=x, y=y, color=color,
                   tooltip=[alt.Tooltip("x:N", title=chart.x_label), tip_y] + ([alt.Tooltip("series:N")] if series else []))
        if series and spec.kind == "bar":
            enc["xOffset"] = "series:N"
        drawn = base.mark_bar().encode(**enc)
        if spec.labels and spec.kind == "bar":
            extra.append(base.mark_text(dy=-6, fontSize=10, color=_MUTED).encode(
                x=x, y=y, text=alt.Text("y:Q", format=fmt), **({"xOffset": "series:N"} if series else {})))
    elif spec.kind == "pie":
        theta = alt.Theta("y:Q", stack=True)
        drawn = base.mark_arc(innerRadius=60, stroke="#101d2c").encode(
            theta=theta, color=alt.Color("x:N", title=chart.x_label, scale=scheme, sort=None),
            order=alt.Order("order:Q"), tooltip=[alt.Tooltip("x:N", title=chart.x_label), tip_y])
        if spec.labels:
            extra.append(base.mark_text(radius=height / 2 - 4, fontSize=11, color=_MUTED).encode(
                theta=theta, order=alt.Order("order:Q"), text=alt.Text("y:Q", format=fmt)))
    elif spec.kind == "scatter":
        points = base.mark_circle(opacity=0.8, color=accent).encode(
            x=alt.X("x:Q", title=chart.x_label, scale=alt.Scale(zero=False)),
            y=alt.Y("y:Q", title=chart.y_label, scale=alt.Scale(zero=False), axis=alt.Axis(format=fmt)),
            size=alt.Size("size:Q", title="Sample", legend=None, scale=alt.Scale(range=[60, 400])),
            tooltip=[alt.Tooltip("series:N", title=chart.series_label), alt.Tooltip("x:Q", title=chart.x_label),
                     alt.Tooltip("y:Q", title=chart.y_label), alt.Tooltip("size:Q", title="Sample")])
        labels = base.mark_text(align="left", dx=8, dy=-6, fontSize=11, color=_MUTED).encode(
            x="x:Q", y="y:Q", text="series:N")
        drawn = points + labels
        if spec.trend and len(chart.rows) >= 2:
            extra.append(base.transform_regression("x", "y").mark_line(strokeDash=[6, 4], color=_MUTED).encode(
                x="x:Q", y="y:Q"))
    elif spec.kind == "heatmap":
        rect = base.mark_rect().encode(
            x=alt.X("x:N", title=chart.x_label, sort=None, axis=alt.Axis(labelAngle=-35)),
            y=alt.Y("x2:N", title=chart.series_label, sort=None),
            color=alt.Color("y:Q", title=chart.y_label, scale=alt.Scale(scheme="blues")),
            tooltip=[alt.Tooltip("x:N", title=chart.x_label), alt.Tooltip("x2:N", title=chart.series_label), tip_y])
        values = [r["y"] for r in chart.rows]
        middle = (min(values) + max(values)) / 2  # dark text on light cells, light on dark
        text = base.mark_text(fontSize=11).encode(
            x=alt.X("x:N", sort=None), y=alt.Y("x2:N", sort=None), text=alt.Text("y:Q", format=fmt or ".0f"),
            color=alt.condition(alt.datum.y > middle, alt.value("#f2f6fb"), alt.value("#080e19")))
        drawn = rect + text
    elif spec.kind == "histogram":
        drawn = base.mark_bar(opacity=0.85).encode(
            x=alt.X("y:Q", bin=alt.Bin(maxbins=15), title=chart.y_label),
            y=alt.Y("count():Q", title="Matches", stack=None),
            color=color, tooltip=[alt.Tooltip("count():Q", title="Matches")])
    elif spec.kind == "box":
        drawn = base.mark_boxplot(extent="min-max", color=accent).encode(
            x=alt.X("x:N", title=chart.x_label, sort=None), y=y,
            color=alt.Color("x:N", legend=None, scale=scheme))
    else:
        raise ValueError(spec.kind)
    across = None if spec.kind in ("pie", "heatmap", "histogram", "scatter") or (
        spec.kind == "stacked" and spec.normalize) else _lines_across(chart, scheme if series else None, horizontal)
    layers = [drawn, *extra] + ([across] if across is not None else [])
    whole = alt.layer(*layers) if len(layers) > 1 else drawn
    return whole.properties(height=height, title=chart.title)


def draw(chart: Chart, height: int = 320) -> None:
    """The chart on the page, or why there's nothing to draw."""
    if not chart.ok:
        st.info(" ".join(chart.notes) or "There's nothing to chart for that.", icon=":material/insights:")
        return
    st.altair_chart(altair_chart(chart, height), width="stretch")
    for note in chart.notes:
        st.caption(note)
