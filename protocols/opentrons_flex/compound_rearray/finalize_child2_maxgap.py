from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

import optimizer
import protocol_generator


PLAN_VERSION = "direct-atomic-continuous-child2-maxgap-v2"
SOURCE_SLOTS = ("D1", "C1", "B1", "D2", "C2")
TIPRACK_SLOTS = ("A2", "A3", "B2", "B3", "C3")


@dataclass(frozen=True)
class Placement:
    strip: optimizer.Strip
    target_plate: str
    target_col: str
    load_round: int
    execution_state: str


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def write_csv(path: Path, headers: list[str], rows: Iterable[Iterable[Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(headers)
        writer.writerows(rows)


def plan_hash(placements: list[Placement], child2_gap_u: int) -> str:
    value = {
        "plan_version": PLAN_VERSION,
        "child1_acceptance_gap_da": 1.0,
        "child2_maximum_minimum_gap_u": child2_gap_u,
        "placements": [
            [item.strip.strip_id, item.target_plate, item.target_col]
            for item in sorted(placements, key=lambda row: row.strip.strip_id)
        ],
    }
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description="Finalize Job03/04 at the exact child2 maximum gap")
    parser.add_argument("--base-dir", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--solution-json", required=True)
    parser.add_argument("--input-json", required=True)
    args = parser.parse_args()
    base = Path(args.base_dir).resolve()
    output = Path(args.output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    solution = json.loads(Path(args.solution_json).read_text(encoding="utf-8"))
    child2_gap_u = int(solution["maximum_minimum_gap_u"])
    child2_gap_da = optimizer.from_micro(child2_gap_u)
    child2_targets = solution["result"]["target_by_strip"]

    input_json = Path(args.input_json).resolve()
    _, _, strips = optimizer.load_input(input_json)
    prior_rows = read_csv(base / "strip_pooling_plan.csv")
    prior_target = {
        row["Strip_ID"]: (row["Target_Plate"], row["Target_Column"])
        for row in prior_rows
        if optimizer.plate_number(row["Source_Plate"]) <= 60
    }
    placements: list[Placement] = []
    for strip_id, strip in sorted(strips.items()):
        number = optimizer.plate_number(strip.source_plate)
        if not 51 <= number <= 69:
            continue
        if number <= 60:
            target_plate, target_col = prior_target[strip_id]
            load_round = 1 if number <= 55 else 2
            state = "ACTUAL_COMPLETED"
        else:
            target_plate, target_col = "DIRECTPOOL 0002", child2_targets[strip_id]
            load_round = 3 if number <= 65 else 4
            state = "PLANNED"
        placements.append(
            Placement(strip, target_plate, target_col, load_round, state)
        )
    if len(placements) != 190:
        raise AssertionError("Expected 190 strip placements")
    current_plan_hash = plan_hash(placements, child2_gap_u)

    connection = sqlite3.connect(base / "queue_state.sqlite3")
    connection.row_factory = sqlite3.Row
    try:
        job2_state = dict(
            connection.execute(
                "SELECT * FROM jobs WHERE job_id = ?",
                ("RECOVERY-0051-0069-J02",),
            ).fetchone()
        )
    finally:
        connection.close()
    if job2_state["status"] != "SUCCEEDED" or job2_state["last_completed_action_id"] != "R02-T050":
        raise AssertionError("Job02 is not fully succeeded")

    write_csv(
        output / "strip_pooling_plan.csv",
        [
            "Execution_State", "Load_Round", "Strip_ID", "Source_Plate", "Source_Column",
            "Target_Plate", "Target_Column", "Compound_IDs_A_to_H", "Primary_mz_A_to_H",
        ],
        (
            [
                item.execution_state, item.load_round, item.strip.strip_id,
                item.strip.source_plate, item.strip.source_col, item.target_plate,
                item.target_col,
                " | ".join(item.strip.compounds[row].compound_id for row in optimizer.ROWS),
                " | ".join(
                    f"{optimizer.from_micro(item.strip.compounds[row].ion.primary_mz_u):.6f}"
                    for row in optimizer.ROWS
                ),
            ]
            for item in placements
        ),
    )

    compound_rows = []
    for item in placements:
        for row in optimizer.ROWS:
            compound = item.strip.compounds[row]
            compound_rows.append(
                [
                    item.execution_state, item.load_round, compound.cdid, compound.compound_id,
                    compound.source_plate, compound.source_well, compound.source_row,
                    compound.source_col, optimizer.from_micro(compound.ion.primary_mz_u),
                    compound.ion.ion_label, compound.ion.rule, compound.ion.manual_review,
                    item.target_plate, f"{row}{item.target_col}", row, item.target_col,
                    item.strip.strip_id, 50.0,
                    "MANUAL_REVIEW" if compound.ion.manual_review else "TRACEABLE",
                ]
            )
    write_csv(
        output / "compound_final_mapping.csv",
        [
            "Execution_State", "Load_Round", "CDID", "Compound_ID", "Source_Plate",
            "Source_Well", "Source_Row", "Source_Column", "Primary_mz", "Ion_Label",
            "Ion_Rule", "Manual_Review", "Target_Plate", "Target_Well", "Target_Row",
            "Target_Column", "Strip_ID", "Transfer_Volume_uL", "Trace_Status",
        ],
        compound_rows,
    )

    by_target: dict[tuple[str, str], list[optimizer.Strip]] = defaultdict(list)
    for item in placements:
        by_target[item.target_plate, item.target_col].append(item.strip)
    pool_rows = []
    child_stats: dict[str, dict[str, Any]] = {}
    for target_plate in ("DIRECTPOOL 0001", "DIRECTPOOL 0002"):
        required_gap_u = 1_000_000 if target_plate == "DIRECTPOOL 0001" else child2_gap_u
        conflicts_total = 0
        minimum_u: int | None = None
        affected = 0
        target_columns = optimizer.COLUMNS if target_plate.endswith("0001") else optimizer.COLUMNS[:9]
        for target_col in target_columns:
            target_strips = by_target[target_plate, target_col]
            if len(target_strips) != 10:
                raise AssertionError("Target column is not 10-in-1")
            for row_index, row in enumerate(optimizer.ROWS):
                members = sorted(
                    (strip.masses_u[row_index], strip) for strip in target_strips
                )
                deltas = [second[0] - first[0] for first, second in zip(members, members[1:])]
                minimum = min(deltas)
                minimum_u = minimum if minimum_u is None else min(minimum_u, minimum)
                conflicts = 0
                for first_index, (first_mass, _) in enumerate(members):
                    for second_mass, _ in members[first_index + 1 :]:
                        if second_mass - first_mass >= required_gap_u:
                            break
                        conflicts += 1
                conflicts_total += conflicts
                affected += int(conflicts > 0)
                manual_count = sum(
                    int(strip.compounds[row].ion.manual_review) for _, strip in members
                )
                pool_rows.append(
                    [
                        target_plate, f"{row}{target_col}", row, target_col, 10,
                        optimizer.from_micro(minimum), optimizer.from_micro(required_gap_u),
                        conflicts, manual_count,
                        " | ".join(strip.compounds[row].compound_id for _, strip in members),
                        " | ".join(f"{optimizer.from_micro(mass):.6f}" for mass, _ in members),
                        "FAIL_EXISTING_CONFLICT" if conflicts else ("MANUAL_REVIEW" if manual_count else "PASS"),
                    ]
                )
        child_stats[target_plate] = {
            "minimum_gap_da": optimizer.from_micro(minimum_u or 0),
            "required_gap_da": optimizer.from_micro(required_gap_u),
            "conflict_pairs": conflicts_total,
            "affected_wells": affected,
        }
    if child_stats["DIRECTPOOL 0001"]["conflict_pairs"] != 11:
        raise AssertionError("Child1 existing conflict count changed")
    if child_stats["DIRECTPOOL 0002"]["minimum_gap_da"] != child2_gap_da:
        raise AssertionError("Child2 assignment does not attain the exact maximum gap")
    if child_stats["DIRECTPOOL 0002"]["conflict_pairs"]:
        raise AssertionError("Child2 has a hard conflict")
    write_csv(
        output / "pool_qc.csv",
        [
            "Target_Plate", "Target_Well", "Target_Row", "Target_Column",
            "Compound_Count", "Minimum_Gap_Da", "Required_Gap_Da", "Conflict_Pair_Count",
            "Manual_Review_Count", "Compound_IDs_By_mz", "Primary_mz_Values", "QC_Status",
        ],
        pool_rows,
    )

    old_job2 = json.loads((base / "jobs" / "job_02.json").read_text(encoding="utf-8"))
    job2_action = {action["strip_id"]: action for action in old_job2["actions"]}
    job1_ledger = read_csv(base / "actual_job01_transfer_ledger.csv")
    actual_rows = [
        [
            "JOB01", row["Action_ID"], 1, row["Source_Slot"], row["Actual_Source_Plate"],
            row["Source_Column"], row["Target_Plate"], row["Target_Column"], row["Strip_ID"],
            row["Compound_IDs_A_to_H"], row["Primary_mz_A_to_H"],
        ]
        for row in job1_ledger
    ]
    for item in placements:
        if item.load_round != 2:
            continue
        action = job2_action[item.strip.strip_id]
        actual_rows.append(
            [
                "JOB02", action["action_id"], 2, action["source_slot"],
                item.strip.source_plate, item.strip.source_col, item.target_plate,
                item.target_col, item.strip.strip_id,
                " | ".join(item.strip.compounds[row].compound_id for row in optimizer.ROWS),
                " | ".join(
                    f"{optimizer.from_micro(item.strip.compounds[row].ion.primary_mz_u):.6f}"
                    for row in optimizer.ROWS
                ),
            ]
        )
    write_csv(
        output / "actual_completed_transfer_ledger.csv",
        [
            "Job", "Action_ID", "Load_Round", "Source_Slot", "Actual_Source_Plate",
            "Source_Column", "Target_Plate", "Target_Column", "Strip_ID",
            "Compound_IDs_A_to_H", "Primary_mz_A_to_H",
        ],
        actual_rows,
    )

    write_csv(
        output / "workstation_load_plan.csv",
        [
            "Load_Round", "Source_Plate_Count", "Source_Plates", "Source_Slots",
            "Tiprack_Slots", "Target_Plate", "Target_Change", "Strip_Action_Count",
            "Execution_Status",
        ],
        [
            [1, 5, " | ".join(f"PLATE {n:04d}" for n in range(51, 56)), "D1 | C1 | B1 | D2 | C2", "A2 | A3 | B2 | B3 | C3", "DIRECTPOOL 0001", "ALREADY_LOADED", 50, "ACTUAL_COMPLETED"],
            [2, 5, " | ".join(f"PLATE {n:04d}" for n in range(56, 61)), "D1 | C1 | B1 | D2 | C2", "A2 | A3 | B2 | B3 | C3", "DIRECTPOOL 0001", "KEPT_LOADED", 50, "ACTUAL_COMPLETED"],
            [3, 5, " | ".join(f"PLATE {n:04d}" for n in range(61, 66)), "D1 | C1 | B1 | D2 | C2", "A2 | A3 | B2 | B3 | C3", "DIRECTPOOL 0002", "LOAD_NEW", 50, "PLANNED"],
            [4, 4, " | ".join(f"PLATE {n:04d}" for n in range(66, 70)), "D1 | C1 | B1 | D2", "A2 | A3 | B2 | B3", "DIRECTPOOL 0002", "KEEP_LOADED", 40, "PLANNED"],
        ],
    )

    parameters = old_job2["parameters"]
    future_by_round: dict[int, list[Placement]] = defaultdict(list)
    for item in placements:
        if item.execution_state == "PLANNED":
            future_by_round[item.load_round].append(item)
    jobs = []
    protocol_results = []
    source_definition, target_definition = protocol_generator._default_labware_paths()
    for queue_order, load_round in enumerate((3, 4), start=1):
        plates = [f"PLATE {n:04d}" for n in (range(61, 66) if load_round == 3 else range(66, 70))]
        layout = [
            {"source_plate": plate, "source_slot": SOURCE_SLOTS[i], "tiprack_slot": TIPRACK_SLOTS[i]}
            for i, plate in enumerate(plates)
        ]
        by_plate = {row["source_plate"]: row for row in layout}
        actions = []
        for action_number, item in enumerate(
            sorted(future_by_round[load_round], key=lambda row: (optimizer.plate_number(row.strip.source_plate), int(row.strip.source_col))),
            start=1,
        ):
            deck = by_plate[item.strip.source_plate]
            actions.append(
                {
                    "action_id": f"M{load_round:02d}-T{action_number:03d}",
                    "type": "transfer_strip", "strip_id": item.strip.strip_id,
                    "source_plate": item.strip.source_plate, "source_slot": deck["source_slot"],
                    "source_column": item.strip.source_col, "tiprack_slot": deck["tiprack_slot"],
                    "tip_column": item.strip.source_col, "target_plate": item.target_plate,
                    "target_column": item.target_col, "volume_ul": 50.0,
                    "compound_ids_a_to_h": [item.strip.compounds[row].compound_id for row in optimizer.ROWS],
                }
            )
        job_id = f"MAXGAP-0051-0069-J{load_round:02d}"
        job = {
            "schema_version": 1, "job_id": job_id, "execution_authorized": False,
            "execution_gate": "REQUIRES_EXPLICIT_USER_APPROVAL", "queue_order": queue_order,
            "plan_sha256": current_plan_hash, "plan_version": PLAN_VERSION,
            "batch_no": 2, "load_round": load_round, "target_plate": "DIRECTPOOL 0002",
            "target_change": "LOAD_NEW" if load_round == 3 else "KEEP_LOADED",
            "protocol_file": f"generated_protocols/job_{load_round:02d}.py",
            "job_json_file": f"jobs/job_{load_round:02d}.json",
            "deck": {"heater_shaker_slot": "A1", "waste_chute": "external", "source_layout": layout},
            "parameters": parameters,
            "quality_target": {"child_plate_minimum_gap_da": child2_gap_da, "optimality": "PROVEN_MAXIMUM"},
            "actions": actions,
        }
        jobs.append(job)
        job_path = output / job["job_json_file"]
        job_path.parent.mkdir(parents=True, exist_ok=True)
        job_path.write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        protocol_results.append(
            protocol_generator.generate_protocol(job, output / job["protocol_file"], source_definition_path=source_definition, target_definition_path=target_definition)
        )
    (output / "protocol_jobs.json").write_text(
        json.dumps({"schema_version": 1, "plan_sha256": current_plan_hash, "plan_version": PLAN_VERSION, "jobs": jobs}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    protocol_by_job = {row["job_id"]: row for row in protocol_results}
    write_csv(
        output / "run_queue.csv",
        [
            "Queue_Order", "Job_ID", "Job_JSON", "Protocol_File", "Protocol_SHA256",
            "Plan_SHA256", "Load_Round", "Target_Plate", "Target_Change", "Source_Plates",
            "Source_Slots", "Tiprack_Slots", "Expected_Strip_Actions", "Execution_Gate",
        ],
        (
            [
                job["queue_order"], job["job_id"], job["job_json_file"], job["protocol_file"],
                protocol_by_job[job["job_id"]]["protocol_sha256"], current_plan_hash,
                job["load_round"], job["target_plate"], job["target_change"],
                " | ".join(row["source_plate"] for row in job["deck"]["source_layout"]),
                " | ".join(row["source_slot"] for row in job["deck"]["source_layout"]),
                " | ".join(row["tiprack_slot"] for row in job["deck"]["source_layout"]),
                len(job["actions"]), "REQUIRES_EXPLICIT_USER_APPROVAL",
            ]
            for job in jobs
        ),
    )

    shutil.copy2(input_json, output / ".normalized_input.json")
    shutil.copy2(base / "calibration_registry.json", output / "calibration_registry.json")
    shutil.copy2(Path(args.solution_json), output / "child2_maxgap_solution.json")
    completion_source = base / "run_archives" / job2_state["run_id"] / "completion.json"
    completion_target = output / "completed_runs" / "job02_completion.json"
    completion_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(completion_source, completion_target)

    manifest = {
        "status": "MAXGAP_PLAN_GENERATED_NOT_AUTHORIZED_FOR_EXECUTION",
        "plan_version": PLAN_VERSION, "plan_sha256": current_plan_hash,
        "completed": {
            "load_rounds": [1, 2], "strip_count": 100,
            "job02_run_id": job2_state["run_id"], "job02_last_completed_action_id": job2_state["last_completed_action_id"],
        },
        "quality": {
            "child1": child_stats["DIRECTPOOL 0001"],
            "child2": {
                **child_stats["DIRECTPOOL 0002"],
                "maximum_proven": True, "next_infeasible_gap_da": 2.991,
            },
        },
        "future_jobs": {"count": 2, "actions": [50, 40], "execution_authorized": False},
        "deck_profile": {"source_slots": list(SOURCE_SLOTS), "tiprack_slots": list(TIPRACK_SLOTS), "heater_shaker": "A1", "waste_chute": "external"},
    }
    (output / "run_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(manifest, ensure_ascii=False))


if __name__ == "__main__":
    main()
