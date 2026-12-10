"""Local Streamlit workbench for mixture prediction and method recommendation."""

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
from library import (
    example_label, export_library_csv, gradient_label, load_library, replay_case, screen_library,
)
from peak_data import (
    METHOD_DEFAULT, adjacent_pairs, export_csv, export_recommendations, load_case, load_methods,
    ordered_peaks, parse_samples, rank_candidates, weight_catalog, WeightSelection,
)
from structures import molecule_png


EXAMPLE = (
    ("CC(=O)Nc1ccccc1", "Acetanilide", "乙酰苯胺"),
    ("Cc1ccccc1", "Toluene", "甲苯"),
    ("O=C(c1ccccc1)c1ccccc1", "", ""),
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


def show_molecule_card(label, smiles, key, t, image_width="stretch"):
    with st.container(border=True, key=key, gap="xsmall"):
        st.html(f'<strong class="molecule-label">{escape(str(label))}</strong>')
        st.caption(smiles)
        image = molecule_png(smiles)
        if image:
            st.image(image, width=image_width)
        else:
            st.html(f'<div class="molecule-empty">{escape(t("molecule_empty"))}</div>')


def show_molecule_strip(molecules, t):
    if not molecules:
        return
    st.subheader(t("molecule_structures"))
    for start in range(0, len(molecules), 5):
        chunk = molecules[start:start + 5]
        columns = st.columns(len(chunk), gap="small")
        for offset, (column, (name, smiles)) in enumerate(zip(columns, chunk)):
            with column:
                show_molecule_card(name, smiles, f"molecule_card_{start + offset}", t)


def show_smiles_preview(text, t):
    with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"):
        st.subheader(t("molecule_structures"))
        if st.button(t("refresh_structures"), key="refresh_structures", icon=":material/refresh:"):
            st.session_state.smiles_preview_text = text
    if not text.strip():
        return
    if st.session_state.get("smiles_preview_text") != text:
        st.caption(t("preview_pending"))
        return
    try:
        samples = parse_samples(text)
    except ValueError:
        st.warning(t("input_count"))
        return
    with st.container(key="structure_preview", height=460 if len(samples) > 2 else "content", gap="small"):
        for sample in samples:
            row = t("error_row", row=sample.row)
            label = f"{row} · {sample.name}" if sample.name else row
            show_molecule_card(label, sample.smiles, f"molecule_card_preview_{sample.row}", t, image_width="content")


def load_example(lang):
    text = "\n".join(f"{smiles} {zh if lang == 'zh' else en}".rstrip() for smiles, en, zh in EXAMPLE)
    st.session_state.smiles_input = st.session_state.smiles_draft = text


def remember(widget, draft):
    st.session_state[draft] = st.session_state[widget]


def remember_weight(name):
    st.session_state.weight_checklist[name] = st.session_state[f"weight_{name}"]


def toggle_weight_group(key):
    st.session_state[key] = not st.session_state.get(key, False)


def select_weight_group(names, value):
    for name in names:
        st.session_state.weight_checklist[name] = value
        st.session_state[f"weight_{name}"] = value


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
        with st.container(key=widget, gap="xsmall"):
            st.button(f"{t(target + '_models')} · {count}", key=f"{widget}_toggle",
                      icon=":material/expand_more:" if expanded else ":material/chevron_right:",
                      on_click=toggle_weight_group, args=(open_state,), width="stretch")
            if expanded:
                with st.container(key=f"weight_body_{target}", gap="xsmall"):
                    with st.container(horizontal=True, gap="xsmall"):
                        for action, value in (("weight_all", True), ("weight_clear", False)):
                            st.button(t(action), key=f"{widget}_{action}", on_click=select_weight_group,
                                      args=(tuple(options), value))
                    columns = st.columns(2, gap="small")
                    for index, (name, seed) in enumerate(options.items()):
                        checkbox = f"weight_{name}"
                        default = {"value": checklist[name]} if checkbox not in st.session_state else {}
                        columns[index % 2].checkbox(name, key=checkbox, help=f"{t('seed')} {seed}",
                                                    on_change=remember_weight, args=(name,), **default)
    if not selected["rt"]:
        st.warning(t("select_rt"))
    if not selected["fwhm"]:
        st.warning(t("select_width"))
    return WeightSelection(**selected)


def sample_input(lang, t):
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
    show_smiles_preview(text or "", t)
    return text


def custom_controls(methods, lang, t):
    st.subheader(t("samples_method"))
    text = sample_input(lang, t)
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


def recommendation_controls(methods, lang, t):
    st.subheader(t("samples_method"))
    text = sample_input(lang, t)
    selected = {}
    for field in ("column", "temperature", "flow", "gradient"):
        values = sorted({getattr(method, field) for method in methods.values()})
        unit = {"temperature": " °C", "flow": " mL/min"}.get(field)
        selected[field] = st.multiselect(
            t(field), values, default=values, key=f"recommend_filter_{field}",
            format_func=(lambda value, unit=unit: f"{value:g}{unit}") if unit else str,
        )
    candidates = [method for method in methods.values()
                  if all(getattr(method, field) in values for field, values in selected.items())]
    st.caption(t("candidate_count", count=len(candidates), total=len(methods)))
    weights = choose_weights(t)
    ready = bool(candidates and weights and weights.rt and weights.fwhm)
    inputs = (text or "", tuple(method.code for method in candidates), weights)
    submitted = st.button(t("run_recommendation"), type="primary", key="run_recommendation",
                          width="stretch", disabled=not ready)
    if submitted or inputs != st.session_state.get("recommendation_inputs"):
        st.session_state.pop("recommendation", None)
        st.session_state.pop("recommendation_detail", None)
    if submitted:
        try:
            samples = parse_samples(text or "")
            if len(samples) < 2:
                raise ValueError("Method recommendation needs at least two compounds.")
        except ValueError:
            st.error(t("recommend_input_count"))
        else:
            try:
                with st.spinner(t("running_recommendation", count=len(candidates))):
                    results = predictor().predict_many(samples, candidates, weights)
                st.session_state.recommendation = rank_candidates(results)
                st.session_state.recommendation_inputs = inputs
                for method in candidates:
                    st.session_state.pop(f"visible_recommend_{method.code}", None)
            except (ImportError, OSError, ValueError, RuntimeError):
                logging.getLogger(__name__).exception("Method recommendation failed")
                st.error(t("model_error"))
    return st.session_state.get("recommendation")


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


def show_plot(result, is_case, pred_critical, meas_critical, lang, t, key):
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
        plot.caption(t("line_legend"))
    plot.altair_chart(chromatogram(ordered, visible, fields, labels, lang, focus=focus),
                      theme=None, width="stretch")
    plot.caption(t("pan_time"))


def summary_value(label, value, style=""):
    return f'<div class="summary-value {style}"><span>{escape(label)}</span><strong>{escape(value)}</strong></div>'


def show_results(result, is_case, pred_pairs, meas_pairs, pred_critical, meas_critical, lang, t, threshold=None):
    st.subheader(t("results"))
    if threshold is None:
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


def show_recommendations(candidates, t, lang):
    st.subheader(t("recommendations"))
    if not candidates:
        st.info(t("recommend_empty"))
        return None, None

    threshold = st.number_input(t("threshold"), min_value=0.01, value=1.5, step=0.1, format="%.2f",
                                key="threshold_recommend")
    ranked = [item for item in candidates if item.rank is not None]
    failed_count = len(candidates) - len(ranked)
    passed = sum(item.status(threshold) == "pass" for item in ranked)
    if ranked:
        best = ranked[0]
        st.markdown(f"**{t('best_candidate')}** · {best.result.method.code} · Rs {best.critical.resolution:.3f}")
        if passed == 0:
            st.info(t("no_pass"))
    if failed_count:
        st.warning(t("failed_candidates", count=failed_count))
    st.caption(t("ranking_summary", ranked=len(ranked), total=len(candidates), passed=passed))

    with st.container(horizontal=True, gap="medium", vertical_alignment="center"):
        view = st.segmented_control(t("ranking_scope"), ["top20", "all_candidates"], default="top20", format_func=t,
                                    selection_mode="single", required=True, key="recommend_scope", label_visibility="collapsed")
        passing_only = st.toggle(t("passing_only"), key="recommend_passing_only", disabled=passed == 0)
    shown = ([item for item in ranked if item.status(threshold) == "pass"]
             if passing_only and passed else ranked)
    if view == "top20":
        shown = shown[:20]
    if shown:
        st.dataframe([{
            t("rank"): item.rank, t("method_id"): item.result.method.code, t("column"): item.result.method.column,
            t("ranking_temperature"): item.result.method.temperature,
            t("ranking_flow"): item.result.method.flow,
            t("gradient"): item.result.method.gradient, t("ranking_rs"): item.critical.resolution,
            t("ranking_status"): t(item.status(threshold)),
        } for item in shown], hide_index=True, width="stretch", height=min(330, 44 + 35 * len(shown)),
            column_config={t("ranking_rs"): st.column_config.NumberColumn(format="%.3f")})
    st.download_button(t("download_ranking"), data=export_recommendations(candidates, threshold, lang),
                       file_name="LC-RetWidth-method-recommendations.csv", mime="text/csv; charset=utf-8",
                       on_click="ignore")

    by_code = {item.result.method.code: item for item in candidates}

    def label(code):
        item = by_code[code]
        if item.rank is None:
            return f"{item.result.method.label} · {t('incomplete')}"
        return f"#{item.rank} · {item.result.method.label} · Rs {item.critical.resolution:.3f}"

    chosen = st.selectbox(t("method_details"), list(by_code), format_func=label, key="recommendation_detail")
    result = by_code[chosen].result
    show_gradient(result.method, t)
    return result, threshold



def library_filters(methods, lang, t, prefix):
    selected = {}
    for field in ("column", "temperature", "flow"):
        values = sorted({getattr(method, field) for method in methods})
        unit = {"temperature": " °C", "flow": " mL/min"}.get(field)
        selected[field] = st.multiselect(
            t(field), values, default=values, key=f"{prefix}_{field}",
            format_func=(lambda value, unit=unit: f"{value:g}{unit}") if unit else str,
        )
    programme_en = {method.programme: method.programme_en for method in methods}
    programmes = sorted(programme_en)
    selected["programme"] = st.multiselect(
        t("gradient"), programmes, default=programmes,
        format_func=lambda value: value if lang == "zh" else programme_en[value],
        key=f"{prefix}_programme",
    )
    candidates = [
        method for method in methods
        if all(getattr(method, field) in selected[field] for field in ("column", "temperature", "flow"))
        and method.programme in selected["programme"]
    ]
    st.caption(t("candidate_count", count=len(candidates), total=len(methods)))
    return candidates


def load_library_example():
    st.session_state.library_ids = list(load_library().examples[0]["ids"][:3])


def library_controls(lang, t):
    data = load_library()
    st.subheader(t("library_full"))
    st.caption(t("library_caption"))
    st.button(t("library_example"), key="library_example", on_click=load_library_example)
    if "library_ids" not in st.session_state:
        st.session_state.library_ids = list(data.examples[0]["ids"][:3])
    ids = st.multiselect(
        t("library_compounds"), [compound.id for compound in data.compounds],
        key="library_ids", help=t("library_help"),
    )
    if len(ids) < 2:
        st.info(t("library_select_two"))
    elif len(ids) > 10:
        st.warning(t("library_select_ten"))
    methods = library_filters(data.methods, lang, t, "library")
    threshold = st.number_input(t("threshold"), min_value=0.01, value=1.5, step=0.1, format="%.2f",
                                key="library_threshold")
    signature = (tuple(ids), tuple(method.code for method in methods), float(threshold))
    if st.session_state.get("library_signature") != signature:
        st.session_state.pop("library_results", None)
    ready = 2 <= len(ids) <= 10 and bool(methods)
    if st.button(t("library_run"), type="primary", key="library_run", width="stretch", disabled=not ready):
        try:
            with st.spinner(t("library_running", count=len(methods))):
                st.session_state.library_results = screen_library(ids, methods, threshold)
            st.session_state.library_signature = signature
        except ValueError as exc:
            st.error(t("library_unknown" if str(exc) == "library_unknown" else "library_select_two"))
        except (OSError, KeyError):
            logging.getLogger(__name__).exception("Could not run library screening")
            st.error(t("library_error"))
    return st.session_state.get("library_results")


def case_controls(lang, t):
    data = load_library()
    labels = [example_label(example, lang) for example in data.examples]
    index = st.selectbox(t("case_select"), list(range(len(labels))), format_func=lambda i: labels[i],
                         key="case_index")
    st.caption(t("case_caption"))
    st.caption(" · ".join(data.examples[index]["ids"]))
    threshold = st.number_input(t("threshold"), min_value=0.01, value=1.5, step=0.1, format="%.2f",
                                key="case_threshold")
    signature = (index, float(threshold))
    if st.session_state.get("case_signature") != signature:
        st.session_state.pop("case_results", None)
    if st.button(t("case_run"), type="primary", key="case_run", width="stretch"):
        try:
            st.session_state.case_results = replay_case(index, threshold)
            st.session_state.case_signature = signature
            st.session_state.case_mixture = labels[index]
        except (OSError, KeyError, ValueError):
            logging.getLogger(__name__).exception("Could not replay recorded case")
            st.error(t("case_error"))
    return st.session_state.get("case_results")


def show_library_results(candidates, threshold, lang, t, replay=False, mixture=""):
    if not candidates:
        st.info(t("case_empty" if replay else "library_empty"))
        return
    st.subheader(t("case_results" if replay else "library_results"))
    ranked = [item for item in candidates if item.rank is not None]
    passed = sum(item.status(threshold) == "pass" for item in ranked)
    best = ranked[0] if ranked else candidates[0]
    st.caption(t("holdout_source" if replay else "deploy_source"))
    best_rs = best.predicted.critical.resolution if best.predicted.critical else None
    items = [
        summary_value(t("library_compounds_count"), str(len(best.predicted.peaks))),
        summary_value(t("library_candidates_count"), str(len(candidates))),
        summary_value(t("library_passing_count"), str(passed), "accent" if passed else "attention"),
        summary_value(t("library_best"),
                      f"{best.method.code} · Rs {best_rs:.3f}" if best_rs is not None else t("not_applicable"),
                      "accent"),
    ]
    if replay and best.observed and best.observed.critical:
        items.append(summary_value(t("observed_min_rs"), f"{best.observed.critical.resolution:.3f}"))
    st.html('<div class="summary-grid">' + "".join(items) + "</div>")

    rows = []
    for item in candidates:
        row = {
            t("rank"): item.rank,
            t("method_id"): item.method.code,
            t("column"): item.method.column,
            t("ranking_temperature"): item.method.temperature,
            t("ranking_flow"): item.method.flow,
            t("gradient"): gradient_label(item.method, lang),
            t("ranking_rs"): item.predicted.critical.resolution if item.predicted.critical else None,
            t("predicted_groups"): item.predicted.groups,
        }
        if replay:
            row[t("observed_min_rs")] = (
                item.observed.critical.resolution if item.observed and item.observed.critical else None
            )
        row[t("ranking_status")] = t(item.status(threshold))
        rows.append(row)
    st.dataframe(rows, hide_index=True, width="stretch",
                 height=min(360, 44 + 35 * len(rows)),
                 column_config={t("ranking_rs"): st.column_config.NumberColumn(format="%.3f"),
                                **({t("observed_min_rs"): st.column_config.NumberColumn(format="%.3f")} if replay else {})})
    st.download_button(
        t("download_ranking"),
        data=export_library_csv(candidates, "replay" if replay else "deploy", threshold, mixture, lang),
        file_name="LC-RetWidth-recorded-cases.csv" if replay else "LC-RetWidth-library-screening.csv",
        mime="text/csv; charset=utf-8", on_click="ignore",
    )

    by_code = {item.method.code: item for item in candidates}

    def label(code):
        item = by_code[code]
        score = item.predicted.critical.resolution if item.predicted.critical else None
        prefix = f"#{item.rank} · " if item.rank is not None else ""
        condition = (f"{item.method.code} · {item.method.column} · {item.method.temperature:g} °C · "
                     f"{item.method.flow:g} mL/min · {gradient_label(item.method, lang)}")
        return f"{prefix}{condition} · Rs {score:.3f}" if score is not None else condition

    detail_key = f"library_detail_{'case' if replay else 'screen'}"
    if st.session_state.get(detail_key) not in by_code:
        st.session_state.pop(detail_key, None)
    chosen = st.selectbox(t("method_details"), list(by_code), format_func=label, key=detail_key)
    candidate = by_code[chosen]
    show_gradient(candidate.method, t)
    peak_rows = []
    for position, peak in enumerate(candidate.predicted.peaks, 1):
        row = {
            t("peak_order"): position,
            t("compound"): peak.compound.id,
            t("predicted_rt"): peak.rt_min,
            t("predicted_width"): peak.width_s,
        }
        if replay and candidate.observed:
            observed = next((item for item in candidate.observed.peaks if item.compound.id == peak.compound.id), None)
            if observed:
                row[t("measured_rt")] = observed.rt_min
                row[t("measured_width")] = observed.width_s
        peak_rows.append(row)
    st.dataframe(peak_rows, hide_index=True, width="stretch",
                 column_config={t("predicted_rt"): st.column_config.NumberColumn(format="%.3f"),
                                t("predicted_width"): st.column_config.NumberColumn(format="%.3f")})
    pair_rows = [{
        t("adjacent_pair"): f"{pair.first.compound.id} / {pair.second.compound.id}",
        t("predicted_rs"): pair.resolution,
        t("ranking_status"): t("pass") if pair.resolution >= threshold else t("below"),
    } for pair in candidate.predicted.pairs]
    st.dataframe(pair_rows, hide_index=True, width="stretch",
                 column_config={t("predicted_rs"): st.column_config.NumberColumn(format="%.3f")})
    show_molecule_strip(
        [(peak.compound.id, peak.compound.smiles) for peak in candidate.predicted.peaks], t
    )


def render_library_workspace(engine, lang, t):
    with st.container(key="workspace"):
        controls, graph = st.columns([1, 2.2], gap="medium")
        with controls:
            with st.container(key="control_panel", border=True):
                if engine == "library":
                    library_controls(lang, t)
                else:
                    case_controls(lang, t)
        with graph:
            with st.container(key="chart_panel", border=True):
                if engine == "library":
                    show_library_results(
                        st.session_state.get("library_results"),
                        float(st.session_state.get("library_threshold", 1.5)), lang, t,
                    )
                else:
                    show_library_results(
                        st.session_state.get("case_results"),
                        float(st.session_state.get("case_threshold", 1.5)), lang, t, replay=True,
                        mixture=st.session_state.get("case_mixture", ""),
                    )


def main():
    lang = st.session_state.get("language", "en")
    t = partial(tr, lang)
    st.set_page_config(page_title=f"LC-RetWidth · {t('title')}", page_icon="〰️",
                       layout="wide", initial_sidebar_state="collapsed")
    st.html(HERE / "style.css")
    with st.container(key="app_header", horizontal=True, horizontal_alignment="distribute",
                      vertical_alignment="center"):
        st.html(f'<header class="app-heading"><span>LC-RetWidth</span><h1>{t("title")}</h1></header>',
                width="content")
        st.segmented_control(t("language"), ["en", "zh"], default="en", key="language",
                             format_func={"en": "EN", "zh": "中文"}.__getitem__,
                             selection_mode="single", required=True, label_visibility="collapsed")
    mode = st.segmented_control(t("workspace"), ["custom", "recommend", "replay"], default="custom", format_func=t,
                                selection_mode="single", required=True, label_visibility="collapsed", key="mode")
    is_case = mode == "replay"
    is_recommend = mode == "recommend"
    if is_recommend:
        engine = st.segmented_control(t("recommend_engine"), ["lc_live", "library", "cases"],
                                      default="lc_live", format_func=t, selection_mode="single",
                                      required=True, key="recommend_engine", label_visibility="collapsed")
        if engine in ("library", "cases"):
            render_library_workspace(engine, lang, t)
            return
    methods = method_catalog()
    threshold = None
    with st.container(key="workspace"):
        controls, graph = st.columns([1, 2.2], gap="medium")
        with controls:
            with st.container(key="control_panel", border=True):
                if is_recommend:
                    candidates = recommendation_controls(methods, lang, t)
                else:
                    result = replay_controls(methods, lang, t) if is_case else custom_controls(methods, lang, t)
        with graph:
            with st.container(key="chart_panel", border=True):
                if is_recommend:
                    result, threshold = show_recommendations(candidates, t, lang)
                    if result:
                        st.divider()
                pred_pairs = adjacent_pairs(result) if result else []
                meas_pairs = adjacent_pairs(result, "measured") if is_case and result else []
                pred_critical = min(pred_pairs, key=lambda pair: pair.resolution, default=None)
                meas_critical = min(meas_pairs, key=lambda pair: pair.resolution, default=None)
                if result or not is_recommend:
                    key = f"recommend_{result.method.code}" if is_recommend else "case" if is_case else "live"
                    show_plot(result, is_case, pred_critical, meas_critical, lang, t, key)
    if result:
        with st.container(key="results_panel", border=True):
            show_results(result, is_case, pred_pairs, meas_pairs, pred_critical, meas_critical, lang, t, threshold)


if __name__ == "__main__":
    main()
