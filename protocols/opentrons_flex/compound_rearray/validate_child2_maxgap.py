from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

import optimizer
import protocol_generator


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.read_bytes().startswith(b"\xef\xbb\xbf"):
        raise AssertionError(f"CSV is not UTF-8 BOM: {path.name}")
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate(output: Path) -> dict[str, object]:
    manifest = json.loads((output / "run_manifest.json").read_text(encoding="utf-8"))
    strips = read_csv(output / "strip_pooling_plan.csv")
    compounds = read_csv(output / "compound_final_mapping.csv")
    pools = read_csv(output / "pool_qc.csv")
    ledger = read_csv(output / "actual_completed_transfer_ledger.csv")
    loads = read_csv(output / "workstation_load_plan.csv")
    queue = read_csv(output / "run_queue.csv")
    jobs_doc = json.loads((output / "protocol_jobs.json").read_text(encoding="utf-8"))
    jobs = jobs_doc["jobs"]
    solution = json.loads((output / "child2_maxgap_solution.json").read_text(encoding="utf-8"))
    completion = json.loads((output / "completed_runs" / "job02_completion.json").read_text(encoding="utf-8"))

    if len(strips) != 190 or len(compounds) != 1520 or len(pools) != 152:
        raise AssertionError("Output dimensions are invalid")
    if Counter(row["Execution_State"] for row in strips) != Counter(
        {"ACTUAL_COMPLETED": 100, "PLANNED": 90}
    ):
        raise AssertionError("Completed/planned strip states are invalid")
    if len(ledger) != 100 or Counter(row["Job"] for row in ledger) != Counter(
        {"JOB01": 50, "JOB02": 50}
    ):
        raise AssertionError("Completed transfer ledger is invalid")
    if completion["status"] != "SUCCEEDED" or completion["last_completed_action_id"] != "R02-T050":
        raise AssertionError("Job02 completion evidence is invalid")
    if [row["Execution_Status"] for row in loads] != [
        "ACTUAL_COMPLETED", "ACTUAL_COMPLETED", "PLANNED", "PLANNED"
    ]:
        raise AssertionError("Load-round execution states are invalid")

    target_counts = Counter((row["Target_Plate"], row["Target_Column"]) for row in strips)
    expected = Counter(
        {
            **{("DIRECTPOOL 0001", col): 10 for col in optimizer.COLUMNS},
            **{("DIRECTPOOL 0002", col): 10 for col in optimizer.COLUMNS[:9]},
        }
    )
    if target_counts != expected:
        raise AssertionError("Target columns are not 10-in-1")
    if len({row["Strip_ID"] for row in strips}) != 190:
        raise AssertionError("A strip is missing or duplicated")

    by_target: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for row in compounds:
        if row["Source_Row"] != row["Target_Row"]:
            raise AssertionError("A-H row preservation failed")
        by_target[row["Target_Plate"], row["Target_Well"]].append(row)
    if len(by_target) != 152 or any(len(rows) != 10 for rows in by_target.values()):
        raise AssertionError("Final wells are not 10-in-1")

    results = {}
    for target_plate, gap_u in (("DIRECTPOOL 0001", 1_000_000), ("DIRECTPOOL 0002", 2_990_000)):
        conflict_pairs = 0
        minimum_u = None
        affected = 0
        for (plate, _), members in by_target.items():
            if plate != target_plate:
                continue
            ordered = sorted(optimizer.to_micro(Decimal(row["Primary_mz"])) for row in members)
            well_conflicts = 0
            for first_index, first in enumerate(ordered):
                for second in ordered[first_index + 1 :]:
                    delta = second - first
                    minimum_u = delta if minimum_u is None else min(minimum_u, delta)
                    if delta >= gap_u:
                        break
                    conflict_pairs += 1
                    well_conflicts += 1
            affected += int(well_conflicts > 0)
        results[target_plate] = {
            "minimum_gap_da": optimizer.from_micro(minimum_u or 0),
            "conflict_pairs": conflict_pairs,
            "affected_wells": affected,
        }
    if results["DIRECTPOOL 0001"] != {
        "minimum_gap_da": 0.022, "conflict_pairs": 11, "affected_wells": 11
    }:
        raise AssertionError("Child1 changed after Job02 completion")
    if results["DIRECTPOOL 0002"] != {
        "minimum_gap_da": 2.99, "conflict_pairs": 0, "affected_wells": 0
    }:
        raise AssertionError("Child2 does not attain the 2.990 Da maximum")

    audit = {Decimal(str(row["gap_da"])): row for row in solution["search_audit"]}
    if audit[Decimal("2.990")]["feasible"] is not True or audit[Decimal("2.991")]["feasible"] is not False:
        raise AssertionError("Maximum-gap optimality boundary is not proven")
    if manifest["quality"]["child2"]["maximum_proven"] is not True:
        raise AssertionError("Manifest does not record maximum-gap proof")

    if len(queue) != 2 or len(jobs) != 2 or [len(job["actions"]) for job in jobs] != [50, 40]:
        raise AssertionError("Expected Job03/04 with 50 and 40 actions")
    if any(row["Execution_Gate"] != "REQUIRES_EXPLICIT_USER_APPROVAL" for row in queue):
        raise AssertionError("Future runs are not execution-gated")
    planned_destination = {
        row["Strip_ID"]: (row["Target_Plate"], row["Target_Column"])
        for row in strips if row["Execution_State"] == "PLANNED"
    }
    action_ids = set()
    for queue_row, job in zip(queue, jobs):
        if job.get("execution_authorized") is not False:
            raise AssertionError("A future job is unexpectedly authorized")
        protocol_path = output / job["protocol_file"]
        if sha256(protocol_path) != queue_row["Protocol_SHA256"]:
            raise AssertionError("Protocol hash differs from queue")
        if protocol_generator.read_embedded_payload(protocol_path)["run_plan"] != job:
            raise AssertionError("Protocol embedded JSON differs from job")
        for action in job["actions"]:
            action_ids.add(action["strip_id"])
            if planned_destination[action["strip_id"]] != (
                action["target_plate"], action["target_column"]
            ):
                raise AssertionError("Action cannot rebuild planned target layout")
    if action_ids != set(planned_destination):
        raise AssertionError("Future action coverage is incomplete")

    result = {
        "status": "PASS", "plan_sha256": manifest["plan_sha256"],
        "completed_strips": 100, "future_actions": [50, 40],
        "child1_existing_conflicts": 11, "child2_minimum_gap_da": 2.99,
        "child2_next_infeasible_gap_da": 2.991, "child2_conflicts": 0,
        "maximum_gap_proven": True, "execution_authorized": False,
    }
    (output / "independent_validation.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output_dir")
    args = parser.parse_args()
    print(json.dumps(validate(Path(args.output_dir).resolve()), ensure_ascii=False))


if __name__ == "__main__":
    main()
