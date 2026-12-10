"""Method metadata, peak measurements and calculations shared by both views."""

import csv
import hashlib
import io
import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from i18n import tr


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
CASE_FILE = DATA / "07_ten_target_case" / "case_peaks.csv"
WEIGHT_MANIFEST = ROOT / "model" / "checkpoint_sha256.json"
LIVE_SOURCE = "live_source"
CASE_SOURCE = "case_source"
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
    programme_en: str = ""

    @property
    def label(self):
        return f"{self.code} · {self.column} · {self.temperature:g} °C · {self.flow:g} mL/min · {self.gradient}"


@dataclass(frozen=True)
class Sample:
    row: int
    name: str
    smiles: str
    number: int = 0

    def display_name(self, lang):
        return self.name or tr(lang, "compound_number", number=self.number or self.row)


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
    duplicate_of: int | None = None

    def error_message(self, lang):
        return tr(lang, self.error, row=self.duplicate_of) if self.error else ""


@dataclass(frozen=True)
class Pair:
    first: Peak
    second: Peak
    resolution: float


@dataclass(frozen=True)
class WeightSelection:
    rt: tuple[str, ...]
    fwhm: tuple[str, ...]


@dataclass(frozen=True)
class Result:
    method: Method
    peaks: tuple[Peak, ...]
    source: str
    version: str
    evidence: str = ""
    weights: WeightSelection | None = None


@dataclass(frozen=True)
class Candidate:
    result: Result
    critical: Pair | None
    rank: int | None = None

    def status(self, threshold):
        if self.critical is None:
            return "incomplete"
        return "pass" if self.critical.resolution >= threshold else "below"


def weight_catalog():
    manifest = json.loads(WEIGHT_MANIFEST.read_bytes())
    options = {"rt": {}, "fwhm": {}}
    for name in manifest:
        match = re.fullmatch(r"(rt|fwhm)_(\d+)\.pt", name)
        if not match:
            raise ValueError(f"Invalid weight filename: {name}")
        target, seed = match.groups()
        options[target][name] = int(seed)
    return {target: dict(sorted(entries.items(), key=lambda entry: entry[1]))
            for target, entries in options.items()}


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as source:
        return list(csv.DictReader(source))


def load_methods():
    nodes = defaultdict(list)
    programmes = {}
    programmes_en = {}
    for row in read_csv(DATA / "02_dataset" / "gradient_nodes.csv"):
        gradient = row["gradient"]
        nodes[gradient].append((float(row["time_min"]), float(row["solvent_B_acetonitrile_pct"])))
        programmes[gradient] = row["梯度名称"]
        programmes_en[gradient] = row["elution_programme"]
    methods = {}
    for row in read_csv(DATA / "03_model_inputs" / "zero_shot_method_vectors.csv"):
        code, gradient = row["method"], row["gradient"]
        methods[code] = Method(
            code, row["column"], float(row["temperature_C"]), float(row["flow_mL_min"]),
            gradient, programmes[gradient], tuple(sorted(nodes[gradient])), programmes_en[gradient],
        )
    return dict(sorted(methods.items()))


def parse_samples(text):
    samples = []
    for number, line in enumerate(text.splitlines(), 1):
        fields = line.strip().split(maxsplit=1)
        if not fields:
            continue
        smiles, *names = fields
        samples.append(Sample(number, names[0] if names else "", smiles, len(samples) + 1))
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


def rank_candidates(results):
    complete, failed = [], []
    for result in results:
        critical = min(adjacent_pairs(result), key=lambda pair: pair.resolution, default=None)
        if critical is None:
            failed.append(Candidate(result, None))
        else:
            complete.append((result, critical))
    complete.sort(key=lambda item: (-item[1].resolution, item[0].method.code))
    return tuple(Candidate(result, critical, rank) for rank, (result, critical) in enumerate(complete, 1)) + tuple(failed)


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


def export_recommendations(candidates, threshold, lang="en"):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow([
        "rank", "method", "column", "temperature_C", "flow_mL_min", "gradient",
        "gradient_nodes_min_pct_B", "mobile_phase_A", "mobile_phase_B", "minimum_predicted_rs",
        "rs_threshold", "status", "critical_pair_input_rows", "failed_input_rows",
        "source", "model_version", "evidence", "rt_weight_files", "fwhm_weight_files",
        "mixture_json",
    ])
    for candidate in candidates:
        result, pair = candidate.result, candidate.critical
        method, weights = result.method, result.weights
        samples = sorted((peak.sample for peak in result.peaks), key=lambda sample: sample.row)
        mixture = [{"input_row": sample.row, "name": sample.name, "smiles": sample.smiles}
                   for sample in samples]
        writer.writerow([
            candidate.rank, method.code, method.column, method.temperature, method.flow, method.gradient,
            " | ".join(f"{time:g}/{pct:g}" for time, pct in method.nodes),
            "Water + 0.05% (v/v) formic acid", "Acetonitrile + 0.05% (v/v) formic acid",
            pair.resolution if pair else None, threshold,
            "below_threshold" if candidate.status(threshold) == "below" else candidate.status(threshold),
            f"{pair.first.sample.row} / {pair.second.sample.row}" if pair else "",
            " | ".join(str(peak.sample.row) for peak in result.peaks if peak.error),
            tr(lang, result.source), result.version, result.evidence,
            " | ".join(weights.rt) if weights else "", " | ".join(weights.fwhm) if weights else "",
            json.dumps(mixture, ensure_ascii=False, separators=(",", ":")),
        ])
    return stream.getvalue().encode("utf-8-sig")


def export_csv(result, threshold, lang="en"):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow([
        "input_row", "name", "smiles", "canonical_smiles", "status", "error", "predicted_order",
        "predicted_rt_min", "predicted_fwhm_s", "next_peak_input_row", "predicted_rs_to_next",
        "measured_order", "measured_rt_min", "measured_fwhm_s", "measured_height_uV",
        "measured_next_peak_input_row", "measured_rs_to_next", "minimum_predicted_rs",
        "minimum_measured_rs", "rs_threshold", "group_status", "method", "column", "temperature_C",
        "flow_mL_min", "gradient", "gradient_nodes_min_pct_B", "mobile_phase_A", "mobile_phase_B",
        "source", "model_version", "evidence", "rt_weight_files", "fwhm_weight_files",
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
    rt_files = " | ".join(result.weights.rt) if result.weights else ""
    width_files = " | ".join(result.weights.fwhm) if result.weights else ""
    for peak in result.peaks:
        row = peak.sample.row
        pred, meas = peak.prediction, peak.measured
        next_pred, next_meas = pred_next.get(row), meas_next.get(row)
        writer.writerow([
            row, csv_text(peak.sample.display_name(lang)), csv_text(peak.sample.smiles), csv_text(peak.canonical),
            "failed" if peak.error else "ok", peak.error_message(lang), peak_orders["prediction"].get(row),
            pred.rt_min if pred else None, pred.width_s if pred else None,
            next_pred.second.sample.row if next_pred else None, next_pred.resolution if next_pred else None,
            peak_orders["measured"].get(row), meas.rt_min if meas else None, meas.width_s if meas else None,
            meas.height if meas else None, next_meas.second.sample.row if next_meas else None,
            next_meas.resolution if next_meas else None, pred_min, meas_min, threshold, status,
            method.code, method.column, method.temperature, method.flow, method.gradient, nodes,
            "Water + 0.05% (v/v) formic acid", "Acetonitrile + 0.05% (v/v) formic acid",
            tr(lang, result.source), result.version, result.evidence,
            rt_files, width_files,
        ])
    return stream.getvalue().encode("utf-8-sig")
