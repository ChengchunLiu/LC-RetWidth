from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any

import optimizer
import protocol_generator


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.read_bytes().startswith(b"\xef\xbb\xbf"):
        raise AssertionError(f"CSV is not UTF-8 BOM: {path.name}")
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def split_pipe(value: str) -> list[str]:
    return [] if not value else [item.strip() for item in value.split("|")]


def _reject_legacy_individual_plan(output_dir: Path) -> None:
    legacy = output_dir / "direct_pooling_plan.csv"
    if not legacy.is_file():
        raise AssertionError("Atomic strip_pooling_plan.csv is missing")
    rows = read_csv(legacy)
    strips: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        strips[(row["Source_Plate"], row["Source_Well"][1:].zfill(2))].append(row)
    for (plate, column), members in strips.items():
        if len({row["Target_Column"] for row in members}) != 1:
            raise AssertionError(
                f"A-H target columns are inconsistent for {plate} column {column}"
            )
    raise AssertionError("Legacy individual-well plan is not an atomic strip plan")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate(output_dir: Path) -> dict[str, object]:
    if not (output_dir / "strip_pooling_plan.csv").is_file():
        _reject_legacy_individual_plan(output_dir)

    manifest = json.loads((output_dir / "run_manifest.json").read_text(encoding="utf-8"))
    strips = read_csv(output_dir / "strip_pooling_plan.csv")
    compounds = read_csv(output_dir / "compound_final_mapping.csv")
    pools = read_csv(output_dir / "pool_qc.csv")
    batches = read_csv(output_dir / "batch_plan.csv")
    loads = read_csv(output_dir / "workstation_load_plan.csv")
    queue = read_csv(output_dir / "run_queue.csv")
    jobs_document = json.loads(
        (output_dir / "protocol_jobs.json").read_text(encoding="utf-8")
    )
    jobs = jobs_document["jobs"]
    results = manifest["results"]

    queue_hashes = {row["Plan_SHA256"] for row in queue}
    if manifest["status"] != "SUCCESS":
        raise AssertionError("Run manifest is not SUCCESS")
    if manifest["plan_version"] != "direct-atomic-strip-10in1-v2":
        raise AssertionError("Unexpected atomic plan version")
    if len(queue_hashes) != 1 or not (
        manifest["plan_sha256"]
        == jobs_document["plan_sha256"]
        == next(iter(queue_hashes))
    ):
        raise AssertionError("Plan SHA-256 differs between output interfaces")
    if len(strips) != 190 or len(compounds) != 1520 or len(pools) != 152:
        raise AssertionError("Expected 190 strips, 1520 compounds, and 152 pools")
    if len(batches) != 2 or len(loads) != 4 or len(queue) != 4 or len(jobs) != 4:
        raise AssertionError("Expected two children and four workstation jobs")

    strip_keys = [(row["Source_Plate"], row["Source_Column"]) for row in strips]
    strip_ids = [row["Strip_ID"] for row in strips]
    if len(set(strip_keys)) != 190 or len(set(strip_ids)) != 190:
        raise AssertionError("A source strip appears more than once")
    if set(Counter(plate for plate, _ in strip_keys).values()) != {10}:
        raise AssertionError("Every source plate must contain ten strips")
    for row in strips:
        source_col = row["Source_Column"]
        target_col = row["Target_Column"]
        if row["Source_Wells_A_to_H"] != f"A{source_col}:H{source_col}":
            raise AssertionError("Source strip does not describe A-H in one column")
        if row["Target_Wells_A_to_H"] != f"A{target_col}:H{target_col}":
            raise AssertionError("A-H target columns are inconsistent")
        if len(split_pipe(row["Compound_IDs_A_to_H"])) != 8:
            raise AssertionError("Strip compound list does not contain eight members")

    target_strip_counts = Counter(
        (row["Target_Plate"], row["Target_Column"]) for row in strips
    )
    expected_target_columns = Counter(
        {
            **{("DIRECTPOOL 0001", col): 10 for col in optimizer.COLUMNS},
            **{("DIRECTPOOL 0002", col): 10 for col in optimizer.COLUMNS[:9]},
        }
    )
    if target_strip_counts != expected_target_columns:
        raise AssertionError("Target child columns do not match the 10+9 layout")

    source_wells = [(row["Source_Plate"], row["Source_Well"]) for row in compounds]
    compound_ids = [row["Compound_ID"] for row in compounds]
    if len(set(source_wells)) != 1520 or len(set(compound_ids)) != 1520:
        raise AssertionError("A compound or source well appears more than once")
    compounds_by_strip: dict[str, list[dict[str, str]]] = defaultdict(list)
    compounds_by_target: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    child_by_source_plate: dict[str, set[str]] = defaultdict(set)
    for row in compounds:
        if row["Source_Row"] != row["Target_Row"]:
            raise AssertionError("A-H row preservation is invalid")
        if row["Target_Well"] != f"{row['Target_Row']}{row['Target_Column']}":
            raise AssertionError("Target well does not match row and column")
        compounds_by_strip[row["Strip_ID"]].append(row)
        compounds_by_target[(row["Target_Plate"], row["Target_Well"])].append(row)
        child_by_source_plate[row["Source_Plate"]].add(row["Target_Plate"])
    if any(len(rows) != 8 for rows in compounds_by_strip.values()):
        raise AssertionError("Each strip must expand to exactly eight compounds")
    if any(len(children) != 1 for children in child_by_source_plate.values()):
        raise AssertionError("A source plate was split across child plates")
    child_source_counts = Counter(
        next(iter(children)) for children in child_by_source_plate.values()
    )
    if child_source_counts != Counter({"DIRECTPOOL 0001": 10, "DIRECTPOOL 0002": 9}):
        raise AssertionError("Child source-plate split is not 10 plus 9")

    gap_u = optimizer.to_micro(Decimal(str(manifest["configuration"]["gap_da"])))
    minimum: int | None = None
    hard_conflicts = 0
    for target, members in compounds_by_target.items():
        if len(members) != 10:
            raise AssertionError(f"Target pool {target} does not contain ten compounds")
        masses = sorted(optimizer.to_micro(Decimal(row["Primary_mz"])) for row in members)
        for first, second in zip(masses, masses[1:]):
            delta = second - first
            minimum = delta if minimum is None else min(minimum, delta)
            hard_conflicts += int(delta < gap_u)
    if hard_conflicts:
        raise AssertionError(f"Atomic plan contains {hard_conflicts} hard conflicts")
    if len(compounds_by_target) != 152:
        raise AssertionError("Target layout does not contain 152 final pools")

    pool_by_target = {(row["Target_Plate"], row["Target_Well"]): row for row in pools}
    if set(pool_by_target) != set(compounds_by_target):
        raise AssertionError("Pool QC does not cover the final target layout")
    if any(
        int(row["Compound_Count"]) != 10 or int(row["Hard_Conflict_Count"]) != 0
        for row in pools
    ):
        raise AssertionError("Pool QC contains an invalid pool")

    load_sources: set[str] = set()
    for expected_round, load in enumerate(loads, start=1):
        if int(load["Load_Round"]) != expected_round:
            raise AssertionError("Load rounds are not contiguous")
        sources = split_pipe(load["Source_Plates"])
        if len(sources) != int(load["Source_Plate_Count"]):
            raise AssertionError("Load source count is inconsistent")
        if any(source in load_sources for source in sources):
            raise AssertionError("A source plate is loaded more than once")
        load_sources.update(sources)
        if int(load["Tip_Rack_Count"]) != len(sources) or len(sources) > 5:
            raise AssertionError("One tip rack per source plate is not satisfied")
    if [int(row["Source_Plate_Count"]) for row in loads] != [5, 5, 5, 4]:
        raise AssertionError("Expected workstation loads 5, 5, 5, 4")

    strip_destination = {
        row["Strip_ID"]: (row["Target_Plate"], row["Target_Column"])
        for row in strips
    }
    action_counts = []
    action_strip_ids: set[str] = set()
    for queue_row, job in zip(queue, jobs):
        if queue_row["Job_ID"] != job["job_id"]:
            raise AssertionError("Queue order and jobs document differ")
        actions = job["actions"]
        action_counts.append(len(actions))
        tips = set()
        for action in actions:
            strip_id = action["strip_id"]
            if strip_id in action_strip_ids:
                raise AssertionError("A strip action appears in more than one job")
            action_strip_ids.add(strip_id)
            if strip_destination[strip_id] != (
                action["target_plate"], action["target_column"]
            ):
                raise AssertionError("Action JSON cannot reconstruct the strip plan")
            tip = (action["tiprack_slot"], action["tip_column"])
            if tip in tips:
                raise AssertionError("A tip column is reused within a job")
            tips.add(tip)
        protocol_path = output_dir / job["protocol_file"]
        if _sha256(protocol_path) != queue_row["Protocol_SHA256"]:
            raise AssertionError("Generated protocol SHA-256 mismatch")
        if protocol_generator.read_embedded_payload(protocol_path)["run_plan"] != job:
            raise AssertionError("Generated protocol does not embed the source job")
    if action_counts != [50, 50, 50, 40] or action_strip_ids != set(strip_ids):
        raise AssertionError("Expected four jobs with 50, 50, 50, and 40 actions")

    if results["strip_count"] != len(strips) or results["compound_count"] != len(compounds):
        raise AssertionError("Manifest totals differ from reconstructed outputs")
    result: dict[str, Any] = {
        "status": "PASS",
        "plan_sha256": manifest["plan_sha256"],
        "strip_count": len(strips),
        "compound_count": len(compounds),
        "source_plate_count": len(child_by_source_plate),
        "child_plate_count": 2,
        "pool_count": len(compounds_by_target),
        "hard_conflict_count": hard_conflicts,
        "minimum_primary_gap_da": optimizer.from_micro(minimum or 0),
        "workstation_load_round_count": len(loads),
        "actions_per_job": action_counts,
        "source_wells_unique": True,
        "row_preservation": True,
        "atomic_strips": True,
        "csv_utf8_bom": True,
    }
    (output_dir / "independent_validation.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate atomic direct-pooling outputs")
    parser.add_argument("output_dir")
    args = parser.parse_args()
    print(json.dumps(validate(Path(args.output_dir)), ensure_ascii=False))


if __name__ == "__main__":
    main()
