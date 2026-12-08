"""Chromatogram views using the same sampling for live and archived peaks."""

import altair as alt
import pandas as pd

from peak_data import gaussian_samples


PALETTE = (
    "#5142c4", "#1f6bd2", "#a72872", "#b74b18", "#7353b6",
    "#17487d", "#be3656", "#926015", "#8c388c", "#475467",
)
SOURCE_NAMES = {"prediction": "预测", "measured": "实测参数"}
AXIS = alt.Axis(labelColor="#57586c", titleColor="#38384c", gridColor="#eeeef5",
                tickColor="#dedfeb", domainColor="#dedfeb", labelPadding=7,
                titlePadding=12, labelFontSize=11, titleFontSize=12)


def peak_labels(peaks):
    return {
        peak.sample.row: f"{index + 1:02d} · {peak.sample.name}"
        for index, peak in enumerate(peaks)
    }


def chromatogram(peaks, visible, fields, labels, full_duration, focus=None):
    points, bars, tips = [], [], []
    if focus:
        # Use both peaks to set the zoom window and the local measured-height scale.
        peaks = [focus.first, focus.second]
    series = [(peak, field, getattr(peak, field)) for peak in peaks for field in fields
              if getattr(peak, field) is not None]
    measured_max = max((signal.height for _, field, signal in series if field == "measured"), default=1)
    measured_max = max(measured_max, 1e-12)
    left = min((s.rt_min - 1.4 * s.width_s / 60 for _, _, s in series), default=0) if focus else 0
    right = max((s.rt_min + 1.4 * s.width_s / 60 for _, _, s in series), default=full_duration)
    if not focus:
        right = max(right, full_duration)
    for peak, field, signal in series:
        if peak.sample.row not in visible:
            continue
        label = labels[peak.sample.row]
        origin = SOURCE_NAMES[field]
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
    dash = alt.StrokeDash("source:N", scale=alt.Scale(domain=["预测", "实测参数"], range=[[5, 3], [1, 0]]),
                          legend=None)
    x = alt.X("time:Q", title="时间 (min)", scale=alt.Scale(domain=[max(0, left), right], nice=False),
              axis=AXIS)
    y = alt.Y("signal:Q", title="相对信号", scale=alt.Scale(domain=[0, 1.08]), axis=AXIS)
    tooltip = [alt.Tooltip("compound:N", title="组分"), alt.Tooltip("source:N", title="来源"),
               alt.Tooltip("rt:Q", title="保留时间 (min)", format=".6f"),
               alt.Tooltip("fwhm:Q", title="半高全宽 (s)", format=".6f")]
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
    return alt.layer(*layers).properties(height=226 if focus else 302, background="#ffffff").configure_view(
        stroke=None
    ).configure_axis(grid=True, labelFont="Segoe UI", titleFont="Segoe UI")
