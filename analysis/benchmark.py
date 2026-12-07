#!/usr/bin/env python3
"""Score archived peak predictions and replay condition choices. Python standard library only."""

import argparse
import csv
import gzip
import math
import sys
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from io import TextIOWrapper
from pathlib import Path
from statistics import fmean
from zipfile import ZipFile, is_zipfile


REGRESSION = "04_unseen_compounds"
CONDITIONS = "SI_condition_recommendation"
DEFAULT_DATA = Path(__file__).resolve().parents[1] / "data"


@contextmanager
def read_table(source, relative_path):
    """Open a CSV in an extracted data folder or directly inside Data_S1.zip."""
    with ExitStack() as stack:
        if source.is_dir():
            raw = stack.enter_context((source / relative_path).open("rb"))
        elif source.is_file() and is_zipfile(source):
            archive = stack.enter_context(ZipFile(source))
            raw = stack.enter_context(archive.open(relative_path))
        else:
            raise ValueError("Data path must be an extracted Data S1 folder or its ZIP archive.")
        if relative_path.endswith(".gz"):
            raw = stack.enter_context(gzip.GzipFile(fileobj=raw))
        stream = stack.enter_context(TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
        yield csv.DictReader(stream)


def write_csv(rows):
    writer = csv.DictWriter(sys.stdout, rows[0].keys(), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


def same(a, b):
    return math.isclose(float(a), float(b), abs_tol=1e-9, rel_tol=1e-10)


def score_regression(source):
    with read_table(source, "01_acquisition/accepted_peaks.csv") as reader:
        labels = {row["row_id"]: row for row in reader}
    groups = defaultdict(dict)
    with read_table(source, f"{REGRESSION}/full_pool_predictions.csv.gz") as reader:
        seed_columns = [key for key in reader.fieldnames if key.startswith("seed_")]
        if len(seed_columns) != 10:
            raise ValueError("Expected the ten fitted members of the parent-holdout ensemble.")
        for row in reader:
            key = (row["model"], row["target"], row["split"])
            identifier = row["row_id"]
            label = labels[identifier]
            if row["split"] != label["split"] or identifier in groups[key]:
                raise ValueError(f"Split mismatch or duplicate row {identifier} in {key}.")
            y = float(label[row["target"] + "_min"])
            pred = fmean(float(row[col]) for col in seed_columns)
            if y <= 0 or not same(y, row["measured_min"]) or not same(pred, row["predicted_min"]):
                raise ValueError(f"Unexpected observed label or ensemble prediction in {key}, row {identifier}.")
            groups[key][identifier] = (y, pred)

    report = []
    with read_table(source, f"{REGRESSION}/full_pool_validation_and_test.csv") as reference:
        for archived in reference:
            key = (archived["model"], archived["target"], archived["split"])
            rows = groups.pop(key)
            expected_ids = {i for i, label in labels.items() if label["split"] == key[2]}
            if rows.keys() != expected_ids:
                raise ValueError(f"Incomplete held-out prediction set in {key}.")
            observed_mean = fmean(y for y, _ in rows.values())
            residuals = [pred - y for y, pred in rows.values()]
            stats = {
                "n_records": len(rows),
                "n_parents": len({labels[i]["parent"] for i in rows}),
                "r2": 1 - math.fsum(e ** 2 for e in residuals)
                / math.fsum((y - observed_mean) ** 2 for y, _ in rows.values()),
                "mae_s": 60 * fmean(abs(e) for e in residuals),
                "mape_pct": 100 * fmean(abs(pred - y) / y for y, pred in rows.values()),
            }
            if any(not same(val, archived[col]) for col, val in stats.items()):
                raise ValueError(f"Recalculated scores disagree with the released summary in {key}.")
            report.append(dict(model=key[0], target=key[1], split=key[2], **stats))
    if groups or len(report) != 20:
        raise ValueError("Expected five models, two endpoints and two holdout partitions.")
    write_csv(report)


def ten_target_candidates(source):
    by_well = defaultdict(list)
    seen = set()
    with read_table(source, f"{CONDITIONS}/ten_target_candidates.csv") as reader:
        for row in reader:
            key = (row["well"], row["method"])
            if key in seen:
                raise ValueError(f"Duplicate well/method candidate: {key}.")
            seen.add(key)
            by_well[row["well"]].append(row)
    return by_well


def sort_by_prediction(rows):
    # Observed outcomes are deliberately absent from the sort key.
    return sorted(rows, key=lambda r: (-float(r["predicted_minimum_rs"]), r["method"]))


def score_recommendations(source):
    by_well = ten_target_candidates(source)
    uniform_pass = []
    exact_best = []
    passing = []
    with read_table(source, f"{CONDITIONS}/ten_target_rankings.csv") as reference:
        for archived in reference:
            candidates = by_well.pop(archived["well"])
            selected = sort_by_prediction(candidates)[0]
            minima = [float(r["measured_minimum_rs"]) for r in candidates]
            selected_min = float(selected["measured_minimum_rs"])
            hits = sum(val >= 1.5 for val in minima)
            if selected["method"] != archived["chosen_method"] or not same(selected_min, archived["observed_at_chosen"]):
                raise ValueError(f"Recalculated choice disagrees with the release for {archived['well']}.")
            if not same(max(minima), archived["observed_best"]) or hits != int(archived["n_reference_pass"]):
                raise ValueError(f"Recalculated reference outcomes disagree for {archived['well']}.")
            passing.append(selected_min >= 1.5)
            exact_best.append(math.isclose(selected_min, max(minima), abs_tol=1e-9, rel_tol=0.0))
            uniform_pass.append(hits / len(candidates))
    if by_well or not passing:
        raise ValueError("One or more mixture evaluations are missing.")
    write_csv([{
        "mixtures": len(passing),
        "selected_pass": sum(passing),
        "selected_measured_best": sum(exact_best),
        "pass_pct": 100 * fmean(passing),
        "uniform_choice_expected_pass_pct": 100 * fmean(uniform_pass),
    }])


def rank_mixture(source, args):
    wells = ten_target_candidates(source)
    if args.well.upper() not in wells:
        raise ValueError("Available mixture identifiers: " + ", ".join(sorted(wells)))
    rows = wells[args.well.upper()]
    if args.column:
        rows = [row for row in rows if row["column"] == args.column]
    if args.temperature is not None:
        rows = [row for row in rows if same(row["temperature_C"], args.temperature)]
    if args.flow is not None:
        rows = [row for row in rows if same(row["flow_mL_min"], args.flow)]
    if args.gradient:
        rows = [row for row in rows if row["gradient"] == args.gradient]
    if not rows:
        raise ValueError("No complete measured candidate matches this mixture and combination of filters.")
    report = []
    for rank, row in enumerate(sort_by_prediction(rows)[:args.top], 1):
        report.append({
            "rank_within_filters": rank,
            "well": row["well"],
            "method_id": row["method"],
            "column": row["column"],
            "temperature_C": float(row["temperature_C"]),
            "flow_mL_min": float(row["flow_mL_min"]),
            "gradient": row["gradient"],
            "predicted_minimum_rs": float(row["predicted_minimum_rs"]),
            "predicted_critical_earlier": row["predicted_critical_earlier_compound"],
            "predicted_critical_later": row["predicted_critical_later_compound"],
            "measured_minimum_rs": float(row["measured_minimum_rs"]),
            "measured_critical_earlier": row["measured_critical_earlier_compound"],
            "measured_critical_later": row["measured_critical_later_compound"],
        })
    write_csv(report)


def positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("Use a positive number of conditions.")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA,
                        help="Extracted data directory (default: repository data/) or Data_S1.zip.")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("regression", help="Recalculate validation/test scores for five models.")
    commands.add_parser("recommendation-summary", help="Recalculate the ten-target condition benchmark.")
    rank = commands.add_parser("rank-mixture", help="Rank archived complete runs for a held-out mixture.")
    rank.add_argument("well", help="Mixture's well identifier, e.g. D2.")
    rank.add_argument("--column", choices=["C18", "T3"])
    rank.add_argument("--temperature", type=float, choices=[25.0, 40.0])
    rank.add_argument("--flow", type=float, choices=[0.8, 1.0])
    rank.add_argument("--gradient", choices=["G1", "G2", "G3", "G4", "G5"])
    rank.add_argument("--top", type=positive_int, default=None, help="Limit to the top N eligible methods.")
    args = parser.parse_args()
    try:
        if args.action == "regression":
            score_regression(args.data)
        elif args.action == "recommendation-summary":
            score_recommendations(args.data)
        else:
            rank_mixture(args.data, args)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(2, f"Error: {exc}\n")


if __name__ == "__main__":
    main()
