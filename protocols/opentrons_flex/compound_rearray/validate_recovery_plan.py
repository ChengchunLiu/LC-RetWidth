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
    return [item.strip() for item in value.split("|")] if value else []


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate(output_dir: Path) -> dict[str, Any]:
    manifest = json.loads((output_dir / "run_manifest.json").read_text(encoding="utf-8"))
    strips = read_csv(output_dir / "strip_pooling_plan.csv")
    compounds = read_csv(output_dir / "compound_final_mapping.csv")
    pools = read_csv(output_dir / "pool_qc.csv")
    ledger = read_csv(output_dir / "actual_job01_transfer_ledger.csv")
    loads = read_csv(output_dir / "workstation_load_plan.csv")
    queue = read_csv(output_dir / "run_queue.csv")
    jobs_doc = json.loads((output_dir / "protocol_jobs.json").read_text(encoding="utf-8"))
    jobs = jobs_doc["jobs"]

    if manifest["status"] != "RECOVERY_PLAN_GENERATED_NOT_AUTHORIZED_FOR_EXECUTION":
        raise AssertionError("Recovery plan has an unexpected status")
    if manifest["plan_sha256"] != jobs_doc["plan_sha256"]:
        raise AssertionError("Manifest and jobs plan hashes differ")
    if len(strips) != 190 or len(compounds) != 1520 or len(pools) != 152:
        raise AssertionError("Recovery output dimensions are invalid")
    if len(ledger) != 50:
        raise AssertionError("Actual Job01 ledger must contain 50 strips")
    if Counter(row["Execution_State"] for row in strips) != Counter(
        {"ACTUAL_COMPLETED": 50, "PLANNED": 140}
    ):
        raise AssertionError("Actual and planned strip states are invalid")

    strip_ids = [row["Strip_ID"] for row in strips]
    if len(set(strip_ids)) != 190:
        raise AssertionError("A source strip is missing or duplicated")
    if Counter(row["Source_Plate"] for row in strips) != Counter(
        {f"PLATE {number:04d}": 10 for number in range(51, 70)}
    ):
        raise AssertionError("Source plate coverage is invalid")
    expected_round = {
        **{f"PLATE {number:04d}": "1" for number in range(51, 56)},
        **{f"PLATE {number:04d}": "2" for number in range(56, 61)},
        **{f"PLATE {number:04d}": "3" for number in range(61, 66)},
        **{f"PLATE {number:04d}": "4" for number in range(66, 70)},
    }
    if any(row["Load_Round"] != expected_round[row["Source_Plate"]] for row in strips):
        raise AssertionError("Source plates are not in continuous load rounds")
    target_counts = Counter((row["Target_Plate"], row["Target_Column"]) for row in strips)
    expected_targets = Counter(
        {
            **{("DIRECTPOOL 0001", column): 10 for column in optimizer.COLUMNS},
            **{("DIRECTPOOL 0002", column): 10 for column in optimizer.COLUMNS[:9]},
        }
    )
    if target_counts != expected_targets:
        raise AssertionError("Final target columns are not 10-in-1")

    by_target: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    source_wells = set()
    for row in compounds:
        if row["Source_Row"] != row["Target_Row"]:
            raise AssertionError("A-H row preservation failed")
        if row["Target_Well"] != row["Target_Row"] + row["Target_Column"]:
            raise AssertionError("Target well is inconsistent")
        source_wells.add((row["Source_Plate"], row["Source_Well"]))
        by_target[row["Target_Plate"], row["Target_Well"]].append(row)
    if len(source_wells) != 1520 or any(len(rows) != 10 for rows in by_target.values()):
        raise AssertionError("Compound traceability or 10-in-1 membership failed")

    gap_u = optimizer.to_micro(Decimal(str(manifest["hard_limits"]["gap_da"])))
    conflict_pairs = 0
    added_pairs = 0
    affected_wells = 0
    for target, members in by_target.items():
        ordered = sorted(
            (optimizer.to_micro(Decimal(row["Primary_mz"])), row) for row in members
        )
        well_conflicts = 0
        for first_index, (first_mass, first) in enumerate(ordered):
            for second_mass, second in ordered[first_index + 1 :]:
                if second_mass - first_mass >= gap_u:
                    break
                conflict_pairs += 1
                well_conflicts += 1
                if not (
                    optimizer.plate_number(first["Source_Plate"]) <= 55
                    and optimizer.plate_number(second["Source_Plate"]) <= 55
                ):
                    added_pairs += 1
        affected_wells += int(well_conflicts > 0)
    if conflict_pairs != 11 or affected_wells != 11 or added_pairs != 0:
        raise AssertionError(
            f"Expected 11 existing conflicts in 11 wells and zero added; got "
            f"{conflict_pairs}, {affected_wells}, {added_pairs}"
        )
    if any(int(row["Added_Conflict_Pair_Count"]) for row in pools):
        raise AssertionError("Pool QC reports an added conflict")

    mismatch_slots = {
        row["Source_Slot"]
        for row in ledger
        if row["Plate_Mismatch"].lower() == "true"
    }
    if mismatch_slots != {"B1", "D2", "C2"}:
        raise AssertionError("Actual Job01 slot mismatch audit is incomplete")
    if [int(row["Source_Plate_Count"]) for row in loads] != [5, 5, 5, 4]:
        raise AssertionError("Load rounds are not 5, 5, 5, 4")

    if len(queue) != 3 or len(jobs) != 3:
        raise AssertionError("Recovery queue must contain only the three future jobs")
    if [len(job["actions"]) for job in jobs] != [50, 50, 40]:
        raise AssertionError("Future job action counts are invalid")
    if any(row["Execution_Gate"] != "REQUIRES_EXPLICIT_USER_APPROVAL" for row in queue):
        raise AssertionError("Robot execution is not safely gated")
    if any(job.get("execution_authorized") is not False for job in jobs):
        raise AssertionError("Job JSON must remain unauthorized")
    expected_job_plates = [
        [f"PLATE {number:04d}" for number in range(56, 61)],
        [f"PLATE {number:04d}" for number in range(61, 66)],
        [f"PLATE {number:04d}" for number in range(66, 70)],
    ]
    future_action_ids = set()
    for queue_row, job, expected_plates in zip(queue, jobs, expected_job_plates):
        if split_pipe(queue_row["Source_Plates"]) != expected_plates:
            raise AssertionError("Queue source plates are not consecutive")
        protocol_path = output_dir / job["protocol_file"]
        if sha256(protocol_path) != queue_row["Protocol_SHA256"]:
            raise AssertionError("Protocol hash differs from queue")
        if protocol_generator.read_embedded_payload(protocol_path)["run_plan"] != job:
            raise AssertionError("Generated protocol does not embed its job JSON")
        for action in job["actions"]:
            if action["strip_id"] in future_action_ids:
                raise AssertionError("A future strip action is duplicated")
            future_action_ids.add(action["strip_id"])
            if action["source_plate"] not in expected_plates:
                raise AssertionError("Action source plate is outside its load round")
    expected_future = {
        row["Strip_ID"] for row in strips if row["Execution_State"] == "PLANNED"
    }
    if future_action_ids != expected_future:
        raise AssertionError("Future actions cannot rebuild the corrected strip plan")

    result = {
        "status": "PASS",
        "plan_sha256": manifest["plan_sha256"],
        "gap_da": manifest["hard_limits"]["gap_da"],
        "strip_count": len(strips),
        "compound_count": len(compounds),
        "actual_completed_strips": 50,
        "future_actions": [50, 50, 40],
        "existing_conflict_pairs": conflict_pairs,
        "affected_wells": affected_wells,
        "added_conflict_pairs": added_pairs,
        "continuous_loads": True,
        "atomic_a_to_h": True,
        "execution_authorized": False,
        "csv_utf8_bom": True,
    }
    (output_dir / "independent_validation.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate a preserved-Job01 recovery plan")
    parser.add_argument("output_dir")
    args = parser.parse_args()
    print(json.dumps(validate(Path(args.output_dir)), ensure_ascii=False))


if __name__ == "__main__":
    main()
