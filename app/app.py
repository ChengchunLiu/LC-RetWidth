"""Local Streamlit workbench for a mixture under one LC method."""

import logging
import sys
from html import escape
from pathlib import Path

import streamlit as st

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from charts import PALETTE, chromatogram, peak_labels
from inference import Predictor
from peak_data import (
    METHOD_DEFAULT, adjacent_pairs, export_csv, load_case, load_methods,
    ordered_peaks, parse_samples,
)


CUSTOM = "自定义混合物预测"
REPLAY = "论文案例回放"
EXAMPLE = "CC(=O)Nc1ccccc1\t乙酰苯胺\nCOC(=O)c1ccccc1\t苯甲酸甲酯\nO=c1ccc2ccccc2o1\t香豆素"


@st.cache_resource(show_spinner=False)
def predictor():
    return Predictor()


@st.cache_data(show_spinner=False)
def method_catalog():
    return load_methods()


def show_method(method):
    st.html(
        '<dl class="method-grid">'
        + "".join(
            f"<div><dt>{label}</dt><dd>{escape(value)}</dd></div>"
            for label, value in [
                ("色谱柱", method.column), ("柱温", f"{method.temperature:g} °C"),
                ("流速", f"{method.flow:g} mL/min"), ("梯度", f"{method.gradient} · {method.programme}"),
            ]
        )
        + "</dl>"
    )


def show_gradient(method):
    with st.expander("梯度程序"):
        st.caption("B 相为含 0.05% 甲酸的乙腈。")
        st.table([{"时间 (min)": time, "B 相 (%)": pct} for time, pct in method.nodes], border="horizontal")


def custom_controls(methods):
    st.subheader("样品与方法")
    if st.button("填入示例", key="example"):
        st.session_state.smiles_input = EXAMPLE
    text = st.text_area(
        "分子 SMILES", height=143, key="smiles_input", placeholder="CC(=O)Nc1ccccc1",
    )
    st.caption("每行一个 SMILES。名称可用 Tab 分隔，最多 10 行。")
    method_id = st.selectbox("色谱方法", list(methods), index=list(methods).index(METHOD_DEFAULT),
                             format_func=lambda code: methods[code].label)
    method = methods[method_id]
    show_method(method)
    if st.button("预测峰形", type="primary", key="predict", width="stretch"):
        st.session_state.pop("live_result", None)
        st.session_state.pop("visible_live", None)
        st.session_state.pop("display_live", None)
        try:
            samples = parse_samples(text)
        except ValueError as exc:
            st.error(str(exc))
        else:
            try:
                with st.spinner("正在计算保留时间和半高全宽…"):
                    st.session_state.live_result = predictor().predict(samples, method)
            except (ImportError, OSError, ValueError, RuntimeError):
                logging.getLogger(__name__).exception("Model invocation failed")
                st.error("无法载入发布模型，请查看启动终端中的错误信息。")
    show_gradient(method)
    return st.session_state.get("live_result")


def replay_controls(methods):
    method = methods[METHOD_DEFAULT]
    st.subheader("B3 / C03-2")
    st.caption("10 个组分")
    show_method(method)
    show_gradient(method)
    try:
        return load_case(method)
    except (OSError, ValueError, KeyError):
        logging.getLogger(__name__).exception("Could not load Figure 7 peaks")
        st.error("无法载入图 7 的逐峰记录。")
        return None


def show_plot(result, is_case, pred_critical, meas_critical):
    st.subheader("预测峰形模拟")
    if result is None:
        st.html('<div class="plot-empty"><span>峰形将在这里显示</span><small>输入 SMILES 并选择色谱方法</small></div>')
        return
    st.caption(f"{result.method.label}  /  {result.source}")
    ordered = ordered_peaks(result)
    if not ordered:
        st.info("提交的分子暂无峰形结果。")
        return
    labels = peak_labels(ordered)
    row_order = list(labels)
    key = "case" if is_case else "live"
    if is_case:
        trace_control, time_control = st.columns(2, gap="small")
        trace = trace_control.segmented_control("峰形来源", ["预测", "实测参数", "叠加"], default="叠加",
                                                key="trace_case", selection_mode="single", required=True)
        fields = {"预测": ("prediction",), "实测参数": ("measured",),
                  "叠加": ("prediction", "measured")}[trace]
    else:
        fields = ("prediction",)
        time_control = st
    critical = meas_critical if fields == ("measured",) else pred_critical
    display = time_control.segmented_control("时间范围", ["全程", "关键峰对"] if critical else ["全程"],
                                            default="全程", key=f"display_{key}", selection_mode="single",
                                            required=True)
    plot = st.container()
    visible = st.multiselect("可见组分", row_order, default=row_order, format_func=labels.__getitem__,
                             key=f"visible_{key}", placeholder="选择组分")
    if not visible:
        plot.info("请选择要显示的组分。")
        return
    focus = critical if display == "关键峰对" else None
    if focus:
        plot.caption(f"{focus.first.sample.name} / {focus.second.sample.name} · 水平线标示半高全宽")
        if not {focus.first.sample.row, focus.second.sample.row}.intersection(visible):
            plot.info("请选择关键峰对中的组分。")
            return
    if len(fields) == 2:
        plot.caption("虚线 预测　·　实线 实测参数重建")
    plot.altair_chart(chromatogram(
        ordered, set(visible), fields, labels, result.method.nodes[-1][0], focus=focus
    ), theme=None, width="stretch")


def summary_value(label, value, style=""):
    return f'<div class="summary-value {style}"><span>{escape(label)}</span><strong>{escape(value)}</strong></div>'


def show_results(result, is_case, pred_pairs, meas_pairs, pred_critical, meas_critical):
    st.subheader("逐峰结果")
    threshold = st.number_input("分离度阈值", min_value=0.01, value=1.5, step=0.1, format="%.2f",
                                key="threshold_case" if is_case else "threshold_live")
    errors = [peak for peak in result.peaks if peak.error]
    n_success = len(result.peaks) - len(errors)
    minimum, state, tone = "不适用", "单组分", ""
    if errors:
        minimum, state, tone = "缺失", "预测未齐", "attention"
    elif pred_critical:
        minimum = f"{pred_critical.resolution:.6f}"
        state, tone = ("达标", "accent") if pred_critical.resolution >= threshold else ("低于阈值", "attention")
    items = [
        summary_value("已预测组分", f"{n_success} / {len(result.peaks)}"),
        summary_value("最低预测分离度", minimum),
        summary_value("整组判断", state, tone),
    ]
    if meas_critical:
        items.append(summary_value("最低实测分离度", f"{meas_critical.resolution:.6f}"))
    st.html('<div class="summary-grid">' + "".join(items) + "</div>")
    for peak in errors:
        st.warning(f"第 {peak.sample.row} 行 · {peak.sample.name} · {peak.error}")

    predicted = {p.first.sample.row: p.resolution for p in pred_pairs}
    measured = {p.first.sample.row: p.resolution for p in meas_pairs}
    critical_rows = {pred_critical.first.sample.row, pred_critical.second.sample.row} if pred_critical else set()
    headings = ["峰序", "组分", "预测保留时间 (min)", "预测半高全宽 (s)", "预测下一峰 Rs"]
    if is_case:
        headings += ["实测保留时间 (min)", "实测半高全宽 (s)", "实测下一峰 Rs"]
    table_rows = []
    for index, peak in enumerate(ordered_peaks(result), 1):
        row = peak.sample.row
        color = PALETTE[index - 1]
        cols = [
            str(index),
            f'<span class="compound-dot" style="background:{color}"></span>{escape(peak.sample.name)}',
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
        heads = "".join(f'<th scope="col">{heading}</th>' for heading in headings)
        st.html(f'<div class="peak-table" tabindex="0"><table aria-label="逐峰结果"><thead><tr>{heads}</tr></thead>'
                f'<tbody>{"".join(table_rows)}</tbody></table></div>')
    if pred_critical:
        st.caption(f"预测关键峰对 · {pred_critical.first.sample.name} / {pred_critical.second.sample.name}")
    st.download_button("导出 CSV", data=export_csv(result, threshold),
                       file_name=f"LC-RetWidth-{'B3-' if is_case else ''}{result.method.code}.csv",
                       mime="text/csv; charset=utf-8", on_click="ignore")
    with st.expander("结果来源"):
        st.markdown(f"**{result.source}**")
        st.text(result.version)
        st.text(result.evidence)


def main():
    st.set_page_config(page_title="LC-RetWidth · 混合物峰形预测", page_icon="〰️",
                       layout="wide", initial_sidebar_state="collapsed")
    st.html(HERE / "style.css")
    st.html('<header class="app-heading"><span>LC-RetWidth</span><h1>混合物峰形预测</h1></header>')
    mode = st.segmented_control("工作区", [CUSTOM, REPLAY], default=CUSTOM, selection_mode="single",
                                required=True, label_visibility="collapsed", key="mode")
    is_case = mode == REPLAY
    methods = method_catalog()
    with st.container(key="workspace"):
        controls, graph = st.columns([1, 2.2], gap="medium")
        with controls:
            with st.container(key="control_panel", border=True):
                result = replay_controls(methods) if is_case else custom_controls(methods)
        pred_pairs = adjacent_pairs(result) if result else []
        meas_pairs = adjacent_pairs(result, "measured") if is_case and result else []
        pred_critical = min(pred_pairs, key=lambda pair: pair.resolution, default=None)
        meas_critical = min(meas_pairs, key=lambda pair: pair.resolution, default=None)
        with graph:
            with st.container(key="chart_panel", border=True):
                show_plot(result, is_case, pred_critical, meas_critical)
    if result:
        with st.container(key="results_panel", border=True):
            show_results(result, is_case, pred_pairs, meas_pairs, pred_critical, meas_critical)


if __name__ == "__main__":
    main()
