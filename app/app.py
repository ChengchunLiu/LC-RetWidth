"""Local Streamlit workbench for a mixture under one LC method."""

import logging
import sys
from functools import partial
from html import escape
from pathlib import Path

import streamlit as st

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from charts import PALETTE, chromatogram, peak_labels
from i18n import tr
from inference import Predictor
from peak_data import (
    METHOD_DEFAULT, adjacent_pairs, export_csv, load_case, load_methods,
    ordered_peaks, parse_samples, weight_catalog, WeightSelection,
)


EXAMPLE = (
    ("CC(=O)Nc1ccccc1", "Acetanilide", "乙酰苯胺"),
    ("COC(=O)c1ccccc1", "Methyl benzoate", "苯甲酸甲酯"),
    ("O=c1ccc2ccccc2o1", "", ""),
)


@st.cache_resource(show_spinner=False)
def predictor():
    return Predictor()


@st.cache_data(show_spinner=False)
def method_catalog():
    return load_methods()


@st.cache_data(show_spinner=False)
def available_weights():
    return weight_catalog()


def show_method(method, lang, t):
    programme = method.programme if lang == "zh" else method.programme_en
    st.html(
        '<dl class="method-grid">'
        + "".join(
            f"<div><dt>{label}</dt><dd>{escape(value)}</dd></div>"
            for label, value in [
                (t("column"), method.column), (t("temperature"), f"{method.temperature:g} °C"),
                (t("flow"), f"{method.flow:g} mL/min"), (t("gradient"), f"{method.gradient} · {programme}"),
            ]
        )
        + "</dl>"
    )


def show_gradient(method, t):
    with st.expander(t("gradient_program")):
        st.caption(t("mobile_phase"))
        st.table([{t("time"): time, "B (%)": pct} for time, pct in method.nodes], border="horizontal")


def load_example(lang):
    text = "\n".join(f"{smiles} {zh if lang == 'zh' else en}".rstrip() for smiles, en, zh in EXAMPLE)
    st.session_state.smiles_input = st.session_state.smiles_draft = text


def remember(widget, draft):
    st.session_state[draft] = st.session_state[widget]


def remember_weight(name):
    st.session_state.weight_checklist[name] = st.session_state[f"weight_{name}"]


def toggle_weight_group(key):
    st.session_state[key] = not st.session_state.get(key, False)


def choose_weights(t):
    st.markdown(f"**{t('weights')}**")
    try:
        catalogue = available_weights()
    except (OSError, ValueError):
        logging.getLogger(__name__).exception("Could not read the weight manifest")
        st.error(t("weight_error"))
        return None

    checklist = st.session_state.setdefault("weight_checklist", {})
    selected = {}
    for target in ("rt", "fwhm"):
        options = catalogue[target]
        for name in options:
            checklist.setdefault(name, True)
        selected[target] = tuple(name for name in options if checklist[name])
        count = t("selected", count=len(selected[target]), total=len(options))
        widget = f"weights_{target}"
        open_state = f"{widget}_open"
        expanded = st.session_state.get(open_state, False)
        with st.container(key=widget):
            st.button(f"{t(target + '_models')} · {count}", key=f"{widget}_toggle",
                      icon=":material/expand_more:" if expanded else ":material/chevron_right:",
                      on_click=toggle_weight_group, args=(open_state,), width="stretch")
            if expanded:
                for name, seed in options.items():
                    st.checkbox(f"{name} · {t('seed')} {seed}", value=checklist[name],
                                key=f"weight_{name}", on_change=remember_weight, args=(name,))
    if not selected["rt"]:
        st.warning(t("select_rt"))
    if not selected["fwhm"]:
        st.warning(t("select_width"))
    return WeightSelection(**selected)


def custom_controls(methods, lang, t):
    st.subheader(t("samples_method"))
    st.button(t("example"), key="example", on_click=load_example, args=(lang,))
    with st.container(gap="xsmall"):
        st.html(f'<div class="smiles-label"><span>{t("smiles")}</span>'
                f'<small>{t("smiles_name_hint")}</small></div>')
        text = st.text_area(
            t("smiles"), height=143, key="smiles_input", placeholder="CC(=O)Nc1ccccc1",
            value=None if "smiles_input" in st.session_state else st.session_state.get("smiles_draft", ""),
            on_change=remember, args=("smiles_input", "smiles_draft"), label_visibility="collapsed",
        )
    st.caption(t("input_help"))
    method_draft = st.session_state.get("method_draft", METHOD_DEFAULT)
    method_id = st.selectbox(t("method"), list(methods), index=list(methods).index(method_draft),
                             format_func=lambda code: methods[code].label, key="method_input",
                             on_change=remember, args=("method_input", "method_draft"))
    method = methods[method_id]
    show_method(method, lang, t)
    weights = choose_weights(t)
    ready = bool(weights and weights.rt and weights.fwhm)
    inputs = (text or "", method_id, weights)
    submitted = st.button(t("predict"), type="primary", key="predict", width="stretch", disabled=not ready)
    if submitted or inputs != st.session_state.get("live_inputs"):
        st.session_state.pop("live_result", None)
    if submitted:
        try:
            samples = parse_samples(text or "")
        except ValueError:
            st.error(t("input_count"))
        else:
            try:
                with st.spinner(t("running")):
                    st.session_state.live_result = predictor().predict(samples, method, weights)
                st.session_state.live_inputs = inputs
                st.session_state.pop("visible_live", None)
                st.session_state.pop("display_live", None)
            except (ImportError, OSError, ValueError, RuntimeError):
                logging.getLogger(__name__).exception("Model invocation failed")
                st.error(t("model_error"))
    show_gradient(method, t)
    return st.session_state.get("live_result")


def replay_controls(methods, lang, t):
    method = methods[METHOD_DEFAULT]
    st.subheader("B3 / C03-2")
    st.caption(t("case_count"))
    show_method(method, lang, t)
    show_gradient(method, t)
    try:
        return load_case(method)
    except (OSError, ValueError, KeyError):
        logging.getLogger(__name__).exception("Could not load Figure 7 peaks")
        st.error(t("case_error"))
        return None


def toggle_peak(visibility_key, row):
    st.session_state[visibility_key].symmetric_difference_update({row})


def visible_peaks(key, labels, t):
    visibility_key = f"visible_{key}"
    visible = st.session_state.setdefault(visibility_key, set(labels))
    st.caption(t("visible"))
    st.html("<style>" + "".join(
        f".st-key-compound_{key}_{row} button{{--peak-color:{color}}}"
        for row, color in zip(labels, PALETTE)
    ) + "</style>")
    with st.container(key="compound_filters", horizontal=True, gap="xsmall"):
        for row, label in labels.items():
            with st.container(key=f"compound_{key}_{row}", width="content"):
                st.button(label, key=f"toggle_{key}_{row}", type="primary" if row in visible else "secondary",
                          on_click=toggle_peak, args=(visibility_key, row))
    return visible


def show_plot(result, is_case, pred_critical, meas_critical, lang, t):
    st.subheader(t("chromatogram"))
    if result is None:
        st.html(f'<div class="plot-empty"><span>{t("empty")}</span><small>{t("empty_action")}</small></div>')
        return
    st.caption(f"{result.method.label}  /  {t(result.source)}")
    ordered = ordered_peaks(result)
    if not ordered:
        st.info(t("empty_result"))
        return
    labels = peak_labels(ordered, lang)
    key = "case" if is_case else "live"
    with st.container(horizontal=True, gap="medium"):
        fields = ("prediction",)
        if is_case:
            trace = st.segmented_control(t("trace"), ["prediction", "measured", "overlay"],
                                         default="overlay", format_func=t, key="trace_case",
                                         selection_mode="single", required=True)
            fields = ("prediction", "measured") if trace == "overlay" else (trace,)
        critical = meas_critical if fields == ("measured",) else pred_critical
        display = st.segmented_control(t("range"), ["full", "focus"] if critical else ["full"],
                                       default="full", format_func=t, key=f"display_{key}",
                                       selection_mode="single", required=True)
        prediction_style = st.segmented_control(
            t("prediction_style"), ["dashed", "solid"], default="dashed", format_func=t,
            key="prediction_style", selection_mode="single", required=True
        )
    plot = st.container(key="peak_plot")
    visible = visible_peaks(key, labels, t)
    if not visible:
        plot.info(t("select_visible"))
        return
    focus = critical if display == "focus" else None
    if focus:
        plot.caption(f"{focus.first.sample.display_name(lang)} / {focus.second.sample.display_name(lang)}"
                     f" · {t('half_height')}")
        if not {focus.first.sample.row, focus.second.sample.row}.intersection(visible):
            plot.info(t("select_focus"))
            return
    if len(fields) == 2:
        plot.caption(t(f"line_legend_{prediction_style}"))
    plot.altair_chart(chromatogram(
        ordered, visible, fields, labels, lang, focus=focus, prediction_style=prediction_style
    ), theme=None, width="stretch")
    plot.caption(t("pan_time"))


def summary_value(label, value, style=""):
    return f'<div class="summary-value {style}"><span>{escape(label)}</span><strong>{escape(value)}</strong></div>'


def show_results(result, is_case, pred_pairs, meas_pairs, pred_critical, meas_critical, lang, t):
    st.subheader(t("results"))
    threshold = st.number_input(t("threshold"), min_value=0.01, value=1.5, step=0.1, format="%.2f",
                                key="threshold_case" if is_case else "threshold_live")
    errors = [peak for peak in result.peaks if peak.error]
    n_success = len(result.peaks) - len(errors)
    minimum, state, tone = t("not_applicable"), t("single"), ""
    if errors:
        minimum, state, tone = t("missing"), t("incomplete"), "attention"
    elif pred_critical:
        minimum = f"{pred_critical.resolution:.6f}"
        state, tone = (t("pass"), "accent") if pred_critical.resolution >= threshold else (t("below"), "attention")
    items = [
        summary_value(t("count"), f"{n_success} / {len(result.peaks)}"),
        summary_value(t("min_predicted"), minimum),
        summary_value(t("group_status"), state, tone),
    ]
    if meas_critical:
        items.append(summary_value(t("min_measured"), f"{meas_critical.resolution:.6f}"))
    st.html('<div class="summary-grid">' + "".join(items) + "</div>")
    for peak in errors:
        st.warning(f"{t('error_row', row=peak.sample.row)} · {peak.sample.display_name(lang)} · {peak.error_message(lang)}")

    predicted = {p.first.sample.row: p.resolution for p in pred_pairs}
    measured = {p.first.sample.row: p.resolution for p in meas_pairs}
    critical_rows = {pred_critical.first.sample.row, pred_critical.second.sample.row} if pred_critical else set()
    headings = ["peak_order", "compound", "predicted_rt", "predicted_width", "predicted_next"]
    if is_case:
        headings += ["measured_rt", "measured_width", "measured_next"]
    table_rows = []
    for index, peak in enumerate(ordered_peaks(result), 1):
        row = peak.sample.row
        color = PALETTE[index - 1]
        cols = [
            str(index),
            f'<span class="compound-dot" style="background:{color}"></span>{escape(peak.sample.display_name(lang))}',
            f"{peak.prediction.rt_min:.6f}", f"{peak.prediction.width_s:.6f}",
            f"{predicted[row]:.6f}" if row in predicted else "—",
        ]
        if is_case:
            cols += [
                f"{peak.measured.rt_min:.6f}", f"{peak.measured.width_s:.6f}",
                f"{measured[row]:.6f}" if row in measured else "—",
            ]
        style = ' class="critical-peak"' if row in critical_rows else ""
        table_rows.append(f"<tr{style}>" + "".join(f"<td>{col}</td>" for col in cols) + "</tr>")
    if table_rows:
        heads = "".join(f'<th scope="col">{t(heading)}</th>' for heading in headings)
        st.html(f'<div class="peak-table" tabindex="0"><table aria-label="{t("results")}"><thead><tr>{heads}</tr></thead>'
                f'<tbody>{"".join(table_rows)}</tbody></table></div>')
    if pred_critical:
        st.caption(f"{t('predicted_focus')} · {pred_critical.first.sample.display_name(lang)}"
                   f" / {pred_critical.second.sample.display_name(lang)}")
    st.download_button(t("download"), data=export_csv(result, threshold, lang),
                       file_name=f"LC-RetWidth-{'B3-' if is_case else ''}{result.method.code}.csv",
                       mime="text/csv; charset=utf-8", on_click="ignore")
    with st.expander(t("provenance")):
        st.markdown(f"**{t(result.source)}**")
        st.text(result.version)
        st.text(result.evidence)
        if result.weights:
            for target in ("rt", "fwhm"):
                st.markdown(f"**{t(target + '_models')}**")
                st.markdown(" · ".join(f"`{name}`" for name in getattr(result.weights, target)))


def main():
    lang = st.session_state.get("language", "en")
    t = partial(tr, lang)
    st.set_page_config(page_title=f"LC-RetWidth · {t('title')}", page_icon="〰️",
                       layout="wide", initial_sidebar_state="collapsed")
    st.html(HERE / "style.css")
    with st.container(key="app_header", horizontal=True, horizontal_alignment="distribute",
                      vertical_alignment="bottom"):
        st.html(f'<header class="app-heading"><span>LC-RetWidth</span><h1>{t("title")}</h1></header>',
                width="content")
        st.segmented_control(t("language"), ["en", "zh"], default="en", key="language",
                             format_func={"en": "English", "zh": "中文"}.__getitem__,
                             selection_mode="single", required=True, label_visibility="collapsed")
    mode = st.segmented_control(t("workspace"), ["custom", "replay"], default="custom", format_func=t,
                                selection_mode="single", required=True, label_visibility="collapsed", key="mode")
    is_case = mode == "replay"
    methods = method_catalog()
    with st.container(key="workspace"):
        controls, graph = st.columns([1, 2.2], gap="medium")
        with controls:
            with st.container(key="control_panel", border=True):
                result = replay_controls(methods, lang, t) if is_case else custom_controls(methods, lang, t)
        pred_pairs = adjacent_pairs(result) if result else []
        meas_pairs = adjacent_pairs(result, "measured") if is_case and result else []
        pred_critical = min(pred_pairs, key=lambda pair: pair.resolution, default=None)
        meas_critical = min(meas_pairs, key=lambda pair: pair.resolution, default=None)
        with graph:
            with st.container(key="chart_panel", border=True):
                show_plot(result, is_case, pred_critical, meas_critical, lang, t)
    if result:
        with st.container(key="results_panel", border=True):
            show_results(result, is_case, pred_pairs, meas_pairs, pred_critical, meas_critical, lang, t)


if __name__ == "__main__":
    main()
