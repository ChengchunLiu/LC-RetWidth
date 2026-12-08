"""Chromatogram views using the same sampling for live and archived peaks."""

import altair as alt
import pandas as pd

from i18n import tr
from peak_data import gaussian_samples


PALETTE = (
    "#165baf", "#a34a16", "#22739d", "#ab2448", "#24457a",
    "#956115", "#156782", "#943539", "#475569", "#305fc7",
)
AXIS = alt.Axis(labelColor="#475569", titleColor="#334155", gridColor="#e9eef4",
                tickColor="#d6e1ee", domainColor="#d6e1ee", labelPadding=7,
                titlePadding=12, labelFontSize=11, titleFontSize=12)


def peak_labels(peaks, lang="en"):
    return {
        peak.sample.row: f"{index + 1:02d} · {peak.sample.display_name(lang)}"
        for index, peak in enumerate(peaks)
    }


def chromatogram(peaks, visible, fields, labels, lang="en", focus=None, prediction_style="dashed"):
    points, bars, tips = [], [], []
    if focus:
        # Use both peaks to set the zoom window and the local measured-height scale.
        peaks = [focus.first, focus.second]
    series = [(peak, field, getattr(peak, field)) for peak in peaks for field in fields
              if getattr(peak, field) is not None]
    measured_max = max((signal.height for _, field, signal in series if field == "measured"), default=1)
    measured_max = max(measured_max, 1e-12)
    left = min((s.rt_min - 1.4 * s.width_s / 60 for _, _, s in series), default=0) if focus else 0
    tail_widths = 1.4 if focus else 4
    right = max(s.rt_min + tail_widths * s.width_s / 60 for _, _, s in series)
    if not focus:
        right += max(0.35, right * 0.03)
    for peak, field, signal in series:
        if peak.sample.row not in visible:
            continue
        label = labels[peak.sample.row]
        origin = tr(lang, field)
        height = signal.height / measured_max if field == "measured" else 1
        meta = {"compound": label, "source": origin, "rt": signal.rt_min, "fwhm": signal.width_s}
        points.extend({**meta, "time": time, "signal": y} for time, y in gaussian_samples(signal, height))
        tips.append({**meta, "time": signal.rt_min, "signal": height})
        if focus:
            half_width = signal.width_s / 120
            bars.append({**meta, "time": signal.rt_min - half_width,
                         "end": signal.rt_min + half_width, "signal": height / 2})
    color = alt.Color("compound:N", scale=alt.Scale(domain=list(labels.values()), range=list(PALETTE[:len(labels)])),
                      legend=None)
    dashed, solid = [5, 3], [1, 0]
    dashes = [solid, dashed] if prediction_style == "solid" else [dashed, solid]
    dash = alt.StrokeDash("source:N", scale=alt.Scale(
        domain=[tr(lang, "prediction"), tr(lang, "measured")], range=dashes
    ), legend=None)
    x = alt.X("time:Q", title=tr(lang, "time"), scale=alt.Scale(domain=[max(0, left), right], nice=False),
              axis=AXIS)
    y = alt.Y("signal:Q", title=tr(lang, "signal"), scale=alt.Scale(domain=[0, 1.08]), axis=AXIS)
    tooltip = [alt.Tooltip("compound:N", title=tr(lang, "compound")),
               alt.Tooltip("source:N", title=tr(lang, "source")),
               alt.Tooltip("rt:Q", title=tr(lang, "rt"), format=".6f"),
               alt.Tooltip("fwhm:Q", title=tr(lang, "fwhm"), format=".6f")]
    lines = alt.Chart(pd.DataFrame(points)).mark_line(clip=True, strokeWidth=2).encode(
        x=x, y=y, color=color, strokeDash=dash, order="time:Q"
    )
    apex = alt.Chart(pd.DataFrame(tips)).mark_point(clip=True, size=38, filled=True).encode(
        x=x, y=y, color=color, shape=alt.Shape("source:N", legend=None), tooltip=tooltip
    )
    layers = [lines, apex]
    if bars:
        layers.append(alt.Chart(pd.DataFrame(bars)).mark_rule(clip=True, strokeWidth=1.5).encode(
            x=x, x2="end:Q", y=y, color=color, strokeDash=dash, tooltip=tooltip
        ))
    time_pan = alt.selection_interval(name="time_pan", encodings=["x"], bind="scales", zoom=False)
    # Streamlit expands the chart to the viewport. Reserve space above and below the plot.
    frame_height = "min(windowSize()[1] * 0.64, clamp(windowSize()[0] * 0.37, 302, 520))"
    excess = f"max(0, (containerSize()[1] - {frame_height}) / 2)"
    padding = alt.ExprRef(expr=f"{{top:5 + {excess}, bottom:20 + {excess}, left:5, right:5}}")
    return alt.layer(*layers).add_params(time_pan).properties(
        height=226 if focus else 302, background="#ffffff", padding=padding,
        autosize=alt.AutoSizeParams(type="fit", contains="padding")
    ).configure_view(
        stroke=None
    ).configure_axis(grid=True, labelFont="Segoe UI", titleFont="Segoe UI")
