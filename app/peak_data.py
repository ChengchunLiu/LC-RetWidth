"""Method metadata, peak measurements and calculations shared by both views."""

import csv
import hashlib
import io
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
CASE_FILE = DATA / "07_ten_target_case" / "case_peaks.csv"
LIVE_SOURCE = "ColGeoGNN · 发布权重 · 实时预测"
CASE_SOURCE = "论文图 7 · 每分子 5 条实测校准"
METHOD_DEFAULT = "C03-2"


@dataclass(frozen=True)
class Method:
    code: str
    column: str
    temperature: float
    flow: float
    gradient: str
    programme: str
    nodes: tuple[tuple[float, float], ...]

    @property
    def label(self):
        return f"{self.code} · {self.column} · {self.temperature:g} °C · {self.flow:g} mL/min · {self.gradient}"


@dataclass(frozen=True)
class Sample:
    row: int
    name: str
    smiles: str


@dataclass(frozen=True)
class Signal:
    rt_min: float
    width_s: float
    height: float = 1.0


@dataclass(frozen=True)
class Peak:
    sample: Sample
    canonical: str = ""
    prediction: Signal | None = None
    measured: Signal | None = None
    error: str = ""


@dataclass(frozen=True)
class Pair:
    first: Peak
    second: Peak
    resolution: float


@dataclass(frozen=True)
class Result:
    method: Method
    peaks: tuple[Peak, ...]
    source: str
    version: str
    evidence: str = ""


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as source:
        return list(csv.DictReader(source))


def load_methods():
    nodes = defaultdict(list)
    programmes = {}
    for row in read_csv(DATA / "02_dataset" / "gradient_nodes.csv"):
        gradient = row["gradient"]
        nodes[gradient].append((float(row["time_min"]), float(row["solvent_B_acetonitrile_pct"])))
        programmes[gradient] = row["梯度名称"]
    methods = {}
    for row in read_csv(DATA / "03_model_inputs" / "zero_shot_method_vectors.csv"):
        code, gradient = row["method"], row["gradient"]
        methods[code] = Method(
            code, row["column"], float(row["temperature_C"]), float(row["flow_mL_min"]),
            gradient, programmes[gradient], tuple(sorted(nodes[gradient])),
        )
    return dict(sorted(methods.items()))


def parse_samples(text):
    samples = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        smiles, _, name = line.partition("\t")
        samples.append(Sample(number, name.strip() or f"组分 {len(samples) + 1}", smiles.strip()))
    if not 1 <= len(samples) <= 10:
        raise ValueError("请输入 1–10 个分子，每行一个 SMILES。")
    return samples


def load_case(method):
    if method.code != METHOD_DEFAULT:
        raise ValueError("B3 回放使用 C03-2。")
    rows = read_csv(CASE_FILE)
    if len(rows) != 10 or len({row["compound"] for row in rows}) != 10 or any(
        (row["well"], row["method"], row["calibration_measurements_per_analyte"])
        != ("B3", method.code, "5") for row in rows
    ):
        raise ValueError("请核对 B3 / C03-2 的 10 条归档记录。")
    peaks = tuple(
        Peak(Sample(int(row["peak_no"]), row["compound"], row["smiles"]), row["smiles"],
             Signal(float(row["predicted_RT_min"]), float(row["predicted_FWHM_s"])),
             Signal(float(row["measured_RT_min"]), float(row["measured_FWHM_s"]),
                    float(row["measured_height_uV"])))
        for row in rows
    )
    return Result(method, peaks, CASE_SOURCE, "Figure 7 / 33 gradient points / 3 members / 5 supports per compound",
                  CASE_FILE.relative_to(ROOT).as_posix() + " · SHA-256 " + hashlib.sha256(CASE_FILE.read_bytes()).hexdigest())


def ordered_peaks(result, field="prediction"):
    return sorted((p for p in result.peaks if getattr(p, field) is not None),
                  key=lambda p: (getattr(p, field).rt_min, p.sample.row))


def adjacent_pairs(result, field="prediction"):
    ordered = ordered_peaks(result, field)
    if len(ordered) != len(result.peaks):
        return []
    pairs = []
    for first, second in zip(ordered, ordered[1:]):
        a, b = getattr(first, field), getattr(second, field)
        score = 1.18 * 60 * (b.rt_min - a.rt_min) / (a.width_s + b.width_s)
        pairs.append(Pair(first, second, score))
    return pairs


def gaussian_samples(signal, height):
    """Sample in multiples of FWHM, including exactly 0 and ±0.5."""
    width_min = signal.width_s / 60
    return [
        (signal.rt_min + index * width_min / 20,
         height * math.exp(-4 * math.log(2) * (index / 20) ** 2))
        for index in range(-80, 81)
    ]


def csv_text(value):
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def export_csv(result, threshold):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow([
        "input_row", "name", "smiles", "canonical_smiles", "status", "error", "predicted_order",
        "predicted_rt_min", "predicted_fwhm_s", "next_peak_input_row", "predicted_rs_to_next",
        "measured_order", "measured_rt_min", "measured_fwhm_s", "measured_height_uV",
        "measured_next_peak_input_row", "measured_rs_to_next", "minimum_predicted_rs",
        "minimum_measured_rs", "rs_threshold", "group_status", "method", "column", "temperature_C",
        "flow_mL_min", "gradient", "gradient_nodes_min_pct_B", "mobile_phase_A", "mobile_phase_B",
        "source", "model_version", "evidence",
    ])
    peak_orders = {field: {p.sample.row: n for n, p in enumerate(ordered_peaks(result, field), 1)}
                   for field in ("prediction", "measured")}
    pred_pairs = adjacent_pairs(result)
    meas_pairs = adjacent_pairs(result, "measured")
    pred_next = {pair.first.sample.row: pair for pair in pred_pairs}
    meas_next = {pair.first.sample.row: pair for pair in meas_pairs}
    pred_min = min((pair.resolution for pair in pred_pairs), default=None)
    meas_min = min((pair.resolution for pair in meas_pairs), default=None)
    status = ("incomplete" if any(p.error for p in result.peaks) else "not_applicable" if pred_min is None
              else "pass" if pred_min >= threshold else "below_threshold")
    method = result.method
    nodes = " | ".join(f"{time:g}/{pct:g}" for time, pct in method.nodes)
    for peak in result.peaks:
        row = peak.sample.row
        pred, meas = peak.prediction, peak.measured
        next_pred, next_meas = pred_next.get(row), meas_next.get(row)
        writer.writerow([
            row, csv_text(peak.sample.name), csv_text(peak.sample.smiles), csv_text(peak.canonical),
            "failed" if peak.error else "ok", peak.error, peak_orders["prediction"].get(row),
            pred.rt_min if pred else None, pred.width_s if pred else None,
            next_pred.second.sample.row if next_pred else None, next_pred.resolution if next_pred else None,
            peak_orders["measured"].get(row), meas.rt_min if meas else None, meas.width_s if meas else None,
            meas.height if meas else None, next_meas.second.sample.row if next_meas else None,
            next_meas.resolution if next_meas else None, pred_min, meas_min, threshold, status,
            method.code, method.column, method.temperature, method.flow, method.gradient, nodes,
            "Water + 0.05% (v/v) formic acid", "Acetonitrile + 0.05% (v/v) formic acid",
            result.source, result.version, result.evidence,
        ])
    return stream.getvalue().encode("utf-8-sig")
