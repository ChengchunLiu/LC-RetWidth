"""Verified library screening and recorded-case replay.

The numbers come from the handover's standalone recommender
(``tools/condition_recommender.html``): 441 archived compounds, 40 recorded
conditions and three recorded comparisons from two mixtures. Library screening uses the
full-data fitted predictions; replay compares predicted and measured
minimum resolutions for the recorded candidates.
"""

import csv
import io
import json
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

from peak_data import Method, load_methods


HERE = Path(__file__).resolve().parent
LIBRARY_FILE = HERE / "assets" / "library_screening.json"
LIBRARY_MIN = 2
LIBRARY_MAX = 10


@dataclass(frozen=True)
class LibraryCompound:
    id: str
    smiles: str


@dataclass(frozen=True)
class LibraryPeak:
    compound: LibraryCompound
    rt_min: float
    width_s: float


@dataclass(frozen=True)
class LibraryPair:
    first: LibraryPeak
    second: LibraryPeak
    resolution: float


@dataclass(frozen=True)
class Evaluation:
    peaks: tuple[LibraryPeak, ...]
    pairs: tuple[LibraryPair, ...]
    critical: LibraryPair | None
    groups: int


@dataclass(frozen=True)
class LibraryCandidate:
    method: Method
    predicted: Evaluation
    observed: Evaluation | None = None
    rank: int | None = None

    def status(self, threshold):
        if self.predicted.critical is None:
            return "incomplete"
        return "pass" if self.predicted.critical.resolution >= threshold else "below"


@dataclass(frozen=True)
class LibraryData:
    compounds: tuple[LibraryCompound, ...]
    methods: tuple[Method, ...]
    predictions: dict[str, tuple[tuple[float, float], ...]]
    programmes: dict[str, tuple[tuple[float, float], ...]]
    examples: tuple[dict, ...]
    by_id: dict[str, LibraryCompound]
    by_code: dict[str, Method]
    index: dict[str, int]
    source: str


@lru_cache(maxsize=1)
def load_library():
    payload = json.loads(LIBRARY_FILE.read_text(encoding="utf-8"))
    catalog = load_methods()
    methods = tuple(catalog[item["code"]] for item in payload["methods"])
    compounds = tuple(LibraryCompound(item["id"], item["smiles"]) for item in payload["compounds"])
    predictions = {
        key: tuple((float(rt), float(width)) for rt, width in values)
        for key, values in payload["predictions"].items()
    }
    programmes = {
        key: tuple((float(time), float(pct)) for time, pct in nodes)
        for key, nodes in payload["programmes"].items()
    }
    by_id = {item.id: item for item in compounds}
    by_code = {item.code: item for item in methods}
    index = {item["code"]: position for position, item in enumerate(payload["methods"])}
    return LibraryData(
        compounds=compounds,
        methods=methods,
        predictions=predictions,
        programmes=programmes,
        examples=tuple(payload["examples"]),
        by_id=by_id,
        by_code=by_code,
        index=index,
        source=payload.get("source", "full_data_fit"),
    )


def gradient_label(method, lang):
    return method.programme if lang == "zh" else method.programme_en


def example_label(example, lang):
    label = example["label"]
    return label.replace("混合物", "Mixture") if lang == "en" else label


def evaluate(peaks, threshold):
    ordered = tuple(sorted(peaks, key=lambda peak: (peak.rt_min, peak.compound.id)))
    pairs = tuple(
        LibraryPair(first, second, 1.18 * 60 * (second.rt_min - first.rt_min)
                    / (first.width_s + second.width_s))
        for first, second in zip(ordered, ordered[1:])
    )
    critical = min(pairs, key=lambda pair: pair.resolution) if pairs else None
    groups = 1 + sum(1 for pair in pairs if pair.resolution >= threshold)
    return Evaluation(ordered, pairs, critical, groups)


def _ranked(candidates):
    complete = [item for item in candidates if item.predicted.critical is not None]
    incomplete = [item for item in candidates if item.predicted.critical is None]
    complete.sort(key=lambda item: (-item.predicted.critical.resolution, item.method.code))
    return tuple(
        replace(item, rank=position)
        for position, item in enumerate(complete, 1)
    ) + tuple(incomplete)


def screen_library(ids, methods, threshold):
    data = load_library()
    ids = tuple(dict.fromkeys(ids))
    if not LIBRARY_MIN <= len(ids) <= LIBRARY_MAX:
        raise ValueError("library_count")
    unknown = [cid for cid in ids if cid not in data.by_id]
    if unknown:
        raise ValueError("library_unknown")
    candidates = []
    for method in methods:
        position = data.index[method.code]
        peaks = tuple(
            LibraryPeak(data.by_id[cid], *data.predictions[cid][position])
            for cid in ids
        )
        candidates.append(LibraryCandidate(method, evaluate(peaks, threshold)))
    return _ranked(candidates)


def replay_case(index, threshold):
    data = load_library()
    example = data.examples[index]
    candidates = []
    for item in example["candidates"]:
        method = data.by_code[item["method"]]
        predicted, observed = [], []
        for cid, pred_rt, pred_width, obs_rt, obs_width in item["peaks"]:
            compound = data.by_id[cid]
            predicted.append(LibraryPeak(compound, pred_rt, pred_width))
            observed.append(LibraryPeak(compound, obs_rt, obs_width))
        candidates.append(LibraryCandidate(
            method,
            evaluate(predicted, threshold),
            evaluate(observed, threshold),
        ))
    return _ranked(candidates)


def export_library_csv(candidates, mode, threshold, mixture, lang):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow([
        "rank", "mode", "column", "temperature_C", "flow_mL_min", "gradient", "threshold",
        "predicted_min_Rs", "predicted_groups", "critical_pair", "observed_min_Rs", "mixture",
        "method_id", "gradient_id",
    ])
    for candidate in candidates:
        critical = candidate.predicted.critical
        observed = candidate.observed.critical if candidate.observed else None
        writer.writerow([
            candidate.rank,
            mode,
            candidate.method.column,
            candidate.method.temperature,
            candidate.method.flow,
            gradient_label(candidate.method, lang),
            threshold,
            f"{critical.resolution:.12g}" if critical else "",
            candidate.predicted.groups,
            f"{critical.first.compound.id} / {critical.second.compound.id}" if critical else "",
            f"{observed.resolution:.12g}" if observed else "",
            "|".join(sorted(peak.compound.id for peak in candidate.predicted.peaks)),
            candidate.method.code, candidate.method.gradient,
        ])
    return stream.getvalue().encode("utf-8-sig")
