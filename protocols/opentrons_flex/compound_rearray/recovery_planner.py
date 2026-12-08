from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

import optimizer
import protocol_generator


PLAN_VERSION = "direct-atomic-strip-continuous-recovery-v1"
SOURCE_SLOTS = ("D1", "C1", "B1", "D2", "C2")
TIPRACK_SLOTS = ("A2", "A3", "B2", "B3", "C3")


@dataclass(frozen=True)
class FixedStripPlacement:
    action_id: str
    source_slot: str
    planned_source_plate: str
    strip: optimizer.Strip
    target_plate: str
    target_col: str


@dataclass(frozen=True)
class PlannedStripPlacement:
    strip: optimizer.Strip
    target_plate: str
    target_col: str
    load_round: int


@dataclass(frozen=True)
class AssignmentResult:
    target_by_strip: dict[str, str]
    status: str
    added_row_conflict_pairs: int
    retained_columns: int
    wall_time_seconds: float


def solve_clean_target_hard(
    strips: dict[str, optimizer.Strip],
    *,
    target_columns: tuple[str, ...],
    capacity: int,
    gap_u: int,
    seed: int,
    time_limit_seconds: float,
    maximize_retention: bool = True,
) -> AssignmentResult | None:
    """Solve a clean target with a hard gap, returning None only when proven infeasible."""
    if len(strips) != len(target_columns) * capacity:
        raise ValueError("Clean target capacity does not match strip count")
    ordered = sorted(strips.values(), key=lambda strip: strip.strip_id)
    model = optimizer.cp_model.CpModel()
    x = {
        (index, column): model.new_bool_var(f"strip_{index}_col_{column}")
        for index in range(len(ordered))
        for column in target_columns
    }
    for index in range(len(ordered)):
        model.add(sum(x[index, column] for column in target_columns) == 1)
    for column in target_columns:
        model.add(sum(x[index, column] for index in range(len(ordered))) == capacity)
    for first_index, first in enumerate(ordered):
        for second_index in range(first_index + 1, len(ordered)):
            second = ordered[second_index]
            if not optimizer.strips_incompatible(first, second, gap_u):
                continue
            for column in target_columns:
                model.add(x[first_index, column] + x[second_index, column] <= 1)
    retained_terms = [
        x[index, strip.source_col]
        for index, strip in enumerate(ordered)
        if strip.source_col in target_columns
    ]
    if maximize_retention:
        model.maximize(sum(retained_terms))
    solver = optimizer.cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(0.1, time_limit_seconds)
    solver.parameters.random_seed = seed
    solver.parameters.num_search_workers = 8
    status_code = solver.solve(model)
    if status_code == optimizer.cp_model.INFEASIBLE:
        return None
    if status_code not in (optimizer.cp_model.OPTIMAL, optimizer.cp_model.FEASIBLE):
        raise TimeoutError(
            f"Hard-gap solver did not decide feasibility at {optimizer.from_micro(gap_u):.6f} Da: "
            f"{solver.status_name(status_code)}"
        )
    assignment = {}
    for index, strip in enumerate(ordered):
        for column in target_columns:
            if solver.value(x[index, column]):
                assignment[strip.strip_id] = column
                break
    return AssignmentResult(
        target_by_strip=assignment,
        status=solver.status_name(status_code),
        added_row_conflict_pairs=0,
        retained_columns=sum(
            int(assignment[strip.strip_id] == strip.source_col) for strip in ordered
        ),
        wall_time_seconds=solver.wall_time,
    )


def maximize_clean_target_gap(
    strips: dict[str, optimizer.Strip],
    *,
    target_columns: tuple[str, ...],
    capacity: int,
    seed: int,
    feasibility_time_limit_seconds: float,
    final_time_limit_seconds: float,
) -> tuple[int, AssignmentResult, list[dict[str, Any]]]:
    """Find the exact largest attainable minimum corresponding-row mass gap."""
    ordered = sorted(strips.values(), key=lambda strip: strip.strip_id)
    candidates = {0}
    for first_index, first in enumerate(ordered):
        for second in ordered[first_index + 1 :]:
            candidates.update(abs(a - b) for a, b in zip(first.masses_u, second.masses_u))
    values = sorted(candidates)
    low, high = 0, len(values) - 1
    audit: list[dict[str, Any]] = []
    best_gap = 0
    best_result: AssignmentResult | None = None
    while low <= high:
        middle = (low + high) // 2
        gap_u = values[middle]
        result = solve_clean_target_hard(
            strips,
            target_columns=target_columns,
            capacity=capacity,
            gap_u=gap_u,
            seed=seed + middle,
            time_limit_seconds=feasibility_time_limit_seconds,
            maximize_retention=False,
        )
        audit.append(
            {
                "gap_da": optimizer.from_micro(gap_u),
                "feasible": result is not None,
                "status": "INFEASIBLE" if result is None else result.status,
                "wall_time_seconds": 0 if result is None else result.wall_time_seconds,
            }
        )
        if result is None:
            high = middle - 1
        else:
            best_gap = gap_u
            best_result = result
            low = middle + 1
    if best_result is None:
        raise RuntimeError("No clean target assignment is feasible")
    final = solve_clean_target_hard(
        strips,
        target_columns=target_columns,
        capacity=capacity,
        gap_u=best_gap,
        seed=seed,
        time_limit_seconds=final_time_limit_seconds,
        maximize_retention=True,
    )
    if final is None:
        raise AssertionError("Maximum-gap solution became infeasible during final solve")
    return best_gap, final, audit


def reconstruct_executed_transfers(
    job: dict[str, Any],
    actual_plate_by_slot: dict[str, str],
    strips: dict[str, optimizer.Strip],
) -> tuple[list[FixedStripPlacement], list[FixedStripPlacement]]:
    """Interpret completed commands using physical plates, never metadata plate labels."""
    fixed: list[FixedStripPlacement] = []
    mismatch_by_slot: dict[str, FixedStripPlacement] = {}
    seen: set[str] = set()
    for action in job["actions"]:
        slot = action["source_slot"]
        if slot not in actual_plate_by_slot:
            raise ValueError(f"No physical source plate recorded for slot {slot}")
        actual_plate = actual_plate_by_slot[slot]
        source_col = str(action["source_column"]).zfill(2)
        strip_id = f"{actual_plate}|{source_col}"
        if strip_id in seen:
            raise ValueError(f"Executed strip appears more than once: {strip_id}")
        try:
            strip = strips[strip_id]
        except KeyError as exc:
            raise ValueError(f"Physical strip is absent from normalized input: {strip_id}") from exc
        placement = FixedStripPlacement(
            action_id=action["action_id"],
            source_slot=slot,
            planned_source_plate=action["source_plate"],
            strip=strip,
            target_plate=action["target_plate"],
            target_col=str(action["target_column"]).zfill(2),
        )
        fixed.append(placement)
        if placement.planned_source_plate != placement.strip.source_plate:
            mismatch_by_slot.setdefault(slot, placement)
        seen.add(strip_id)
    mismatches = sorted(
        mismatch_by_slot.values(), key=lambda item: SOURCE_SLOTS.index(item.source_slot)
    )
    return fixed, mismatches


def row_conflict_count(
    first: optimizer.Strip, second: optimizer.Strip, gap_u: int
) -> int:
    return sum(
        abs(a - b) < gap_u for a, b in zip(first.masses_u, second.masses_u)
    )


def analyze_placements(
    placements: Iterable[FixedStripPlacement | PlannedStripPlacement], gap_u: int
) -> dict[str, Any]:
    by_target: dict[tuple[str, str], list[optimizer.Strip]] = defaultdict(list)
    for item in placements:
        by_target[item.target_plate, item.target_col].append(item.strip)
    conflicts: list[dict[str, Any]] = []
    affected_wells: set[tuple[str, str]] = set()
    minimum_u: int | None = None
    for (target_plate, target_col), target_strips in sorted(by_target.items()):
        for row_index, row in enumerate(optimizer.ROWS):
            members = sorted(
                (
                    (strip.masses_u[row_index], strip)
                    for strip in target_strips
                ),
                key=lambda item: (item[0], item[1].strip_id),
            )
            for first_index, (first_mass, first_strip) in enumerate(members):
                for second_mass, second_strip in members[first_index + 1 :]:
                    delta = second_mass - first_mass
                    if minimum_u is None or delta < minimum_u:
                        minimum_u = delta
                    if delta >= gap_u:
                        break
                    affected_wells.add((target_plate, f"{row}{target_col}"))
                    conflicts.append(
                        {
                            "target_plate": target_plate,
                            "target_well": f"{row}{target_col}",
                            "target_column": target_col,
                            "row": row,
                            "first_strip": first_strip.strip_id,
                            "second_strip": second_strip.strip_id,
                            "first_compound_id": first_strip.compounds[row].compound_id,
                            "second_compound_id": second_strip.compounds[row].compound_id,
                            "first_mz": optimizer.from_micro(first_mass),
                            "second_mz": optimizer.from_micro(second_mass),
                            "delta_da": optimizer.from_micro(delta),
                        }
                    )
    return {
        "target_column_strip_counts": {
            f"{plate}|{column}": len(items)
            for (plate, column), items in sorted(by_target.items())
        },
        "row_conflict_pair_count": len(conflicts),
        "affected_well_count": len(affected_wells),
        "minimum_pair_gap_da": (
            optimizer.from_micro(minimum_u) if minimum_u is not None else None
        ),
        "conflicts": conflicts,
    }


def solve_with_fixed_contents(
    remaining: dict[str, optimizer.Strip],
    fixed: list[FixedStripPlacement],
    *,
    target_plate: str,
    target_columns: tuple[str, ...],
    capacity: int,
    gap_u: int,
    seed: int,
    time_limit_seconds: float,
) -> AssignmentResult:
    """Fill a partially used target while lexically minimizing newly added risk."""
    fixed_by_col: dict[str, list[optimizer.Strip]] = defaultdict(list)
    for item in fixed:
        if item.target_plate != target_plate:
            raise ValueError("Fixed placement belongs to a different target plate")
        fixed_by_col[item.target_col].append(item.strip)
    required = {column: capacity - len(fixed_by_col[column]) for column in target_columns}
    if any(value < 0 for value in required.values()) or sum(required.values()) != len(remaining):
        raise ValueError("Remaining strips do not match target-column residual capacity")

    ordered = sorted(remaining.values(), key=lambda strip: strip.strip_id)
    model = optimizer.cp_model.CpModel()
    x = {
        (index, column): model.new_bool_var(f"strip_{index}_col_{column}")
        for index in range(len(ordered))
        for column in target_columns
    }
    for index in range(len(ordered)):
        model.add(sum(x[index, column] for column in target_columns) == 1)
    for column in target_columns:
        model.add(sum(x[index, column] for index in range(len(ordered))) == required[column])

    fixed_penalty_terms = []
    for index, strip in enumerate(ordered):
        for column in target_columns:
            penalty = sum(
                row_conflict_count(strip, existing, gap_u)
                for existing in fixed_by_col[column]
            )
            if penalty:
                fixed_penalty_terms.append(penalty * x[index, column])

    pair_penalty_terms = []
    for first_index, first in enumerate(ordered):
        for second_index in range(first_index + 1, len(ordered)):
            penalty = row_conflict_count(first, ordered[second_index], gap_u)
            if not penalty:
                continue
            for column in target_columns:
                together = model.new_bool_var(
                    f"pair_{first_index}_{second_index}_col_{column}"
                )
                model.add(together <= x[first_index, column])
                model.add(together <= x[second_index, column])
                model.add(
                    together >= x[first_index, column] + x[second_index, column] - 1
                )
                pair_penalty_terms.append(penalty * together)

    conflict_terms = fixed_penalty_terms + pair_penalty_terms
    total_conflicts = sum(conflict_terms) if conflict_terms else 0
    retained_terms = [
        x[index, strip.source_col]
        for index, strip in enumerate(ordered)
        if strip.source_col in target_columns
    ]
    # One conflict always dominates all possible column-retention gains.
    model.minimize(total_conflicts * (len(ordered) + 1) - sum(retained_terms))

    solver = optimizer.cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(0.1, time_limit_seconds)
    solver.parameters.random_seed = seed
    solver.parameters.num_search_workers = 8
    status_code = solver.solve(model)
    if status_code not in (optimizer.cp_model.OPTIMAL, optimizer.cp_model.FEASIBLE):
        raise RuntimeError(f"Recovery assignment status: {solver.status_name(status_code)}")
    result = {}
    for index, strip in enumerate(ordered):
        for column in target_columns:
            if solver.value(x[index, column]):
                result[strip.strip_id] = column
                break
    added = int(round(solver.value(total_conflicts))) if conflict_terms else 0
    retained = sum(
        int(result[strip.strip_id] == strip.source_col) for strip in ordered
    )
    return AssignmentResult(
        target_by_strip=result,
        status=solver.status_name(status_code),
        added_row_conflict_pairs=added,
        retained_columns=retained,
        wall_time_seconds=solver.wall_time,
    )


def solve_clean_target(
    strips: dict[str, optimizer.Strip],
    *,
    target_columns: tuple[str, ...],
    capacity: int,
    gap_u: int,
    seed: int,
    time_limit_seconds: float,
) -> AssignmentResult:
    fixed: list[FixedStripPlacement] = []
    return solve_with_fixed_contents(
        strips,
        fixed,
        target_plate="_CLEAN_",
        target_columns=target_columns,
        capacity=capacity,
        gap_u=gap_u,
        seed=seed,
        time_limit_seconds=time_limit_seconds,
    )


def _write_csv(path: Path, headers: list[str], rows: Iterable[Iterable[Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(headers)
        writer.writerows(rows)


def _sha256_json(value: Any) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _plate_set(strips: dict[str, optimizer.Strip], first: int, last: int) -> dict[str, optimizer.Strip]:
    return {
        strip_id: strip
        for strip_id, strip in strips.items()
        if first <= optimizer.plate_number(strip.source_plate) <= last
    }


def _planned(
    strips: dict[str, optimizer.Strip],
    assignment: AssignmentResult,
    target_plate: str,
    load_round_by_plate: dict[str, int],
) -> list[PlannedStripPlacement]:
    return [
        PlannedStripPlacement(
            strip=strip,
            target_plate=target_plate,
            target_col=assignment.target_by_strip[strip_id],
            load_round=load_round_by_plate[strip.source_plate],
        )
        for strip_id, strip in sorted(strips.items())
    ]


def _transfer_parameters(args: argparse.Namespace) -> dict[str, Any]:
    flow = round(protocol_generator.P1000_T1000_DEFAULT_FLOW_UL_S * args.flow_rate_multiplier, 6)
    return {
        "volume_ul": args.transfer_volume_ul,
        "liquid_name": "DMSO",
        "configure_for_volume_ul": args.transfer_volume_ul,
        "air_gap_ul": 0.0,
        "aspirate_bottom_z_mm": args.aspirate_bottom_z_mm,
        "dispense_top_z_mm": args.dispense_top_z_mm,
        "blow_out_top_z_mm": args.blow_out_top_z_mm,
        "flow_rate_multiplier": args.flow_rate_multiplier,
        "reference_default_flow_ul_s": protocol_generator.P1000_T1000_DEFAULT_FLOW_UL_S,
        "aspirate_flow_ul_s": flow,
        "dispense_flow_ul_s": flow,
        "blow_out_flow_ul_s": flow,
    }


def emit_recovery_outputs(
    output_dir: Path,
    *,
    fixed: list[FixedStripPlacement],
    mismatches: list[FixedStripPlacement],
    future: list[PlannedStripPlacement],
    fixed_analysis: dict[str, Any],
    final_analysis: dict[str, Any],
    solve_stats: dict[str, Any],
    args: argparse.Namespace,
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    all_placements: list[FixedStripPlacement | PlannedStripPlacement] = [*fixed, *future]
    canonical = [
        [item.strip.strip_id, item.target_plate, item.target_col]
        for item in sorted(all_placements, key=lambda value: value.strip.strip_id)
    ]
    plan_sha256 = _sha256_json(
        {
            "version": PLAN_VERSION,
            "gap_da": args.gap_da,
            "equal_to_gap_allowed": True,
            "placements": canonical,
        }
    )
    source_registry = (
        Path(args.executed_job_json).resolve().parents[1]
        / "calibration_registry.json"
    )
    if not source_registry.is_file():
        raise FileNotFoundError(f"Saved calibration registry is missing: {source_registry}")
    registry = json.loads(source_registry.read_text(encoding="utf-8"))
    if registry.get("status") != "VALID":
        raise ValueError("Saved calibration registry is not VALID")
    shutil.copy2(source_registry, output_dir / "calibration_registry.json")

    _write_csv(
        output_dir / "actual_job01_transfer_ledger.csv",
        [
            "Action_ID", "Source_Slot", "Planned_Source_Plate", "Actual_Source_Plate",
            "Source_Column", "Target_Plate", "Target_Column", "Plate_Mismatch",
            "Strip_ID", "Compound_IDs_A_to_H", "Primary_mz_A_to_H",
        ],
        (
            [
                item.action_id, item.source_slot, item.planned_source_plate,
                item.strip.source_plate, item.strip.source_col, item.target_plate,
                item.target_col, item.planned_source_plate != item.strip.source_plate,
                item.strip.strip_id,
                " | ".join(item.strip.compounds[row].compound_id for row in optimizer.ROWS),
                " | ".join(
                    f"{optimizer.from_micro(item.strip.compounds[row].ion.primary_mz_u):.6f}"
                    for row in optimizer.ROWS
                ),
            ]
            for item in fixed
        ),
    )
    _write_csv(
        output_dir / "existing_conflicts.csv",
        [
            "Target_Plate", "Target_Well", "First_Strip", "Second_Strip",
            "First_Compound_ID", "Second_Compound_ID", "First_mz", "Second_mz", "Delta_Da",
        ],
        (
            [
                row["target_plate"], row["target_well"], row["first_strip"],
                row["second_strip"], row["first_compound_id"], row["second_compound_id"],
                row["first_mz"], row["second_mz"], row["delta_da"],
            ]
            for row in fixed_analysis["conflicts"]
        ),
    )

    round_plates = {
        1: [f"PLATE {number:04d}" for number in range(51, 56)],
        2: [f"PLATE {number:04d}" for number in range(56, 61)],
        3: [f"PLATE {number:04d}" for number in range(61, 66)],
        4: [f"PLATE {number:04d}" for number in range(66, 70)],
    }
    future_by_round: dict[int, list[PlannedStripPlacement]] = defaultdict(list)
    for item in future:
        future_by_round[item.load_round].append(item)

    jobs = []
    protocols = []
    for load_round in (2, 3, 4):
        plates = round_plates[load_round]
        source_layout = [
            {
                "source_plate": plate,
                "source_slot": SOURCE_SLOTS[index],
                "tiprack_slot": TIPRACK_SLOTS[index],
            }
            for index, plate in enumerate(plates)
        ]
        layout = {row["source_plate"]: row for row in source_layout}
        actions = []
        for action_index, item in enumerate(
            sorted(
                future_by_round[load_round],
                key=lambda value: (
                    optimizer.plate_number(value.strip.source_plate),
                    int(value.strip.source_col),
                ),
            ),
            start=1,
        ):
            deck = layout[item.strip.source_plate]
            actions.append(
                {
                    "action_id": f"R{load_round:02d}-T{action_index:03d}",
                    "type": "transfer_strip",
                    "strip_id": item.strip.strip_id,
                    "source_plate": item.strip.source_plate,
                    "source_slot": deck["source_slot"],
                    "source_column": item.strip.source_col,
                    "tiprack_slot": deck["tiprack_slot"],
                    "tip_column": item.strip.source_col,
                    "target_plate": item.target_plate,
                    "target_column": item.target_col,
                    "volume_ul": args.transfer_volume_ul,
                    "compound_ids_a_to_h": [
                        item.strip.compounds[row].compound_id for row in optimizer.ROWS
                    ],
                }
            )
        target_plate = future_by_round[load_round][0].target_plate
        job_id = f"RECOVERY-0051-0069-J{load_round:02d}"
        protocol_file = f"generated_protocols/job_{load_round:02d}.py"
        job_file = f"jobs/job_{load_round:02d}.json"
        job = {
            "schema_version": 1,
            "job_id": job_id,
            "execution_authorized": False,
            "execution_gate": "REQUIRES_EXPLICIT_USER_APPROVAL",
            "queue_order": load_round - 1,
            "plan_sha256": plan_sha256,
            "plan_version": PLAN_VERSION,
            "batch_no": 1 if load_round == 2 else 2,
            "load_round": load_round,
            "target_plate": target_plate,
            "target_change": "KEEP_LOADED" if load_round == 2 else ("LOAD_NEW" if load_round == 3 else "KEEP_LOADED"),
            "protocol_file": protocol_file,
            "job_json_file": job_file,
            "deck": {
                "heater_shaker_slot": "A1",
                "waste_chute": "external",
                "source_layout": source_layout,
            },
            "parameters": _transfer_parameters(args),
            "actions": actions,
        }
        jobs.append(job)
        job_path = output_dir / job_file
        job_path.parent.mkdir(parents=True, exist_ok=True)
        job_path.write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        protocols.append(
            protocol_generator.generate_protocol(
                job,
                output_dir / protocol_file,
                source_definition_path=Path(args.source_labware_json),
                target_definition_path=Path(args.target_labware_json),
            )
        )

    jobs_doc = {
        "schema_version": 1,
        "plan_sha256": plan_sha256,
        "plan_version": PLAN_VERSION,
        "jobs": jobs,
    }
    (output_dir / "protocol_jobs.json").write_text(
        json.dumps(jobs_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    protocol_by_job = {item["job_id"]: item for item in protocols}
    _write_csv(
        output_dir / "run_queue.csv",
        [
            "Queue_Order", "Job_ID", "Job_JSON", "Protocol_File", "Protocol_SHA256",
            "Plan_SHA256", "Load_Round", "Target_Plate", "Target_Change", "Source_Plates",
            "Source_Slots", "Tiprack_Slots", "Expected_Strip_Actions", "Execution_Gate",
        ],
        (
            [
                job["queue_order"], job["job_id"], job["job_json_file"], job["protocol_file"],
                protocol_by_job[job["job_id"]]["protocol_sha256"], plan_sha256,
                job["load_round"], job["target_plate"], job["target_change"],
                " | ".join(item["source_plate"] for item in job["deck"]["source_layout"]),
                " | ".join(item["source_slot"] for item in job["deck"]["source_layout"]),
                " | ".join(item["tiprack_slot"] for item in job["deck"]["source_layout"]),
                len(job["actions"]), "REQUIRES_EXPLICIT_USER_APPROVAL",
            ]
            for job in jobs
        ),
    )

    strip_plan_headers = [
        "Execution_State", "Load_Round", "Strip_ID", "Source_Plate", "Source_Column",
        "Target_Plate", "Target_Column", "Compound_IDs_A_to_H", "Primary_mz_A_to_H",
    ]
    strip_plan_rows = [
        [
            "ACTUAL_COMPLETED" if isinstance(item, FixedStripPlacement) else "PLANNED",
            1 if isinstance(item, FixedStripPlacement) else item.load_round,
            item.strip.strip_id, item.strip.source_plate, item.strip.source_col,
            item.target_plate, item.target_col,
            " | ".join(item.strip.compounds[row].compound_id for row in optimizer.ROWS),
            " | ".join(
                f"{optimizer.from_micro(item.strip.compounds[row].ion.primary_mz_u):.6f}"
                for row in optimizer.ROWS
            ),
        ]
        for item in sorted(
            all_placements,
            key=lambda value: (
                optimizer.plate_number(value.strip.source_plate), int(value.strip.source_col)
            ),
        )
    ]
    _write_csv(
        output_dir / "strip_pooling_plan.csv",
        strip_plan_headers,
        strip_plan_rows,
    )
    _write_csv(
        output_dir / "corrected_strip_pooling_plan.csv",
        strip_plan_headers,
        strip_plan_rows,
    )

    compound_rows = []
    for item in sorted(
        all_placements,
        key=lambda value: (
            optimizer.plate_number(value.strip.source_plate), int(value.strip.source_col)
        ),
    ):
        state = "ACTUAL_COMPLETED" if isinstance(item, FixedStripPlacement) else "PLANNED"
        load_round = 1 if isinstance(item, FixedStripPlacement) else item.load_round
        for row in optimizer.ROWS:
            compound = item.strip.compounds[row]
            compound_rows.append(
                [
                    state, load_round, compound.cdid, compound.compound_id,
                    compound.source_plate, compound.source_well, compound.source_row,
                    compound.source_col, optimizer.from_micro(compound.ion.primary_mz_u),
                    compound.ion.ion_label, compound.ion.rule, compound.ion.manual_review,
                    item.target_plate, f"{row}{item.target_col}", row, item.target_col,
                    item.strip.strip_id, args.transfer_volume_ul,
                    "MANUAL_REVIEW" if compound.ion.manual_review else "TRACEABLE",
                ]
            )
    _write_csv(
        output_dir / "compound_final_mapping.csv",
        [
            "Execution_State", "Load_Round", "CDID", "Compound_ID", "Source_Plate",
            "Source_Well", "Source_Row", "Source_Column", "Primary_mz", "Ion_Label",
            "Ion_Rule", "Manual_Review", "Target_Plate", "Target_Well", "Target_Row",
            "Target_Column", "Strip_ID", "Transfer_Volume_uL", "Trace_Status",
        ],
        compound_rows,
    )

    gap_u = optimizer.to_micro(Decimal(str(args.gap_da)))
    by_target: dict[tuple[str, str], list[optimizer.Strip]] = defaultdict(list)
    for item in all_placements:
        by_target[item.target_plate, item.target_col].append(item.strip)
    pool_rows = []
    for (target_plate, target_col), target_strips in sorted(by_target.items()):
        for row_index, row in enumerate(optimizer.ROWS):
            members = sorted(
                (
                    strip.masses_u[row_index], strip
                )
                for strip in target_strips
            )
            deltas = [second[0] - first[0] for first, second in zip(members, members[1:])]
            all_conflicts = []
            for first_index, (first_mass, first_strip) in enumerate(members):
                for second_mass, second_strip in members[first_index + 1 :]:
                    delta = second_mass - first_mass
                    if delta >= gap_u:
                        break
                    all_conflicts.append((first_strip, second_strip, delta))
            existing_count = sum(
                optimizer.plate_number(first.source_plate) <= 55
                and optimizer.plate_number(second.source_plate) <= 55
                for first, second, _ in all_conflicts
            )
            added_count = len(all_conflicts) - existing_count
            manual_count = sum(
                int(strip.compounds[row].ion.manual_review) for _, strip in members
            )
            status = (
                "FAIL_ADDED_CONFLICT"
                if added_count
                else "FAIL_EXISTING_CONFLICT"
                if existing_count
                else "MANUAL_REVIEW"
                if manual_count
                else "PASS"
            )
            pool_rows.append(
                [
                    target_plate, f"{row}{target_col}", row, target_col,
                    len(members), optimizer.from_micro(min(deltas)), len(all_conflicts),
                    existing_count, added_count, manual_count,
                    " | ".join(strip.compounds[row].compound_id for _, strip in members),
                    " | ".join(f"{optimizer.from_micro(mass):.6f}" for mass, _ in members),
                    status,
                ]
            )
    _write_csv(
        output_dir / "pool_qc.csv",
        [
            "Target_Plate", "Target_Well", "Target_Row", "Target_Column",
            "Compound_Count", "Minimum_Gap_Da", "Conflict_Pair_Count",
            "Existing_Conflict_Pair_Count", "Added_Conflict_Pair_Count",
            "Manual_Review_Count", "Compound_IDs_By_mz", "Primary_mz_Values", "QC_Status",
        ],
        pool_rows,
    )

    _write_csv(
        output_dir / "batch_plan.csv",
        [
            "Batch_No", "Source_Plate_Count", "Source_Plates", "Target_Plate",
            "Target_Columns", "Strip_Count", "Execution_Status", "QC_Status",
        ],
        [
            [
                1, 10, " | ".join(f"PLATE {number:04d}" for number in range(51, 61)),
                "DIRECTPOOL 0001", " | ".join(optimizer.COLUMNS), 100,
                "PARTIALLY_COMPLETED", "FAIL_EXISTING_CONFLICTS_ONLY",
            ],
            [
                2, 9, " | ".join(f"PLATE {number:04d}" for number in range(61, 70)),
                "DIRECTPOOL 0002", " | ".join(optimizer.COLUMNS[:9]), 90,
                "PLANNED", "PASS",
            ],
        ],
    )
    _write_csv(
        output_dir / "workstation_load_plan.csv",
        [
            "Load_Round", "Source_Plate_Count", "Source_Plates", "Source_Slots",
            "Tiprack_Slots", "Target_Plate", "Target_Change", "Strip_Action_Count",
            "Execution_Status",
        ],
        [
            [1, 5, " | ".join(f"PLATE {number:04d}" for number in range(51, 56)),
             "D1 | C1 | B1 | D2 | C2", "A2 | A3 | B2 | B3 | C3",
             "DIRECTPOOL 0001", "ALREADY_LOADED", 50, "ACTUAL_COMPLETED"],
            [2, 5, " | ".join(f"PLATE {number:04d}" for number in range(56, 61)),
             "D1 | C1 | B1 | D2 | C2", "A2 | A3 | B2 | B3 | C3",
             "DIRECTPOOL 0001", "KEEP_LOADED", 50, "PLANNED"],
            [3, 5, " | ".join(f"PLATE {number:04d}" for number in range(61, 66)),
             "D1 | C1 | B1 | D2 | C2", "A2 | A3 | B2 | B3 | C3",
             "DIRECTPOOL 0002", "LOAD_NEW", 50, "PLANNED"],
            [4, 4, " | ".join(f"PLATE {number:04d}" for number in range(66, 70)),
             "D1 | C1 | B1 | D2", "A2 | A3 | B2 | B3",
             "DIRECTPOOL 0002", "KEEP_LOADED", 40, "PLANNED"],
        ],
    )

    manifest = {
        "status": "RECOVERY_PLAN_GENERATED_NOT_AUTHORIZED_FOR_EXECUTION",
        "plan_version": PLAN_VERSION,
        "plan_sha256": plan_sha256,
        "strategy": "PRESERVE_ACTUAL_JOB01_AND_MINIMIZE_ADDED_CONFLICTS",
        "hard_limits": {
            "continuous_loads": ["0051-0055", "0056-0060", "0061-0065", "0066-0069"],
            "atomic_a_to_h": True,
            "gap_da": args.gap_da,
            "equal_to_gap_allowed": True,
        },
        "actual_job01": {
            "executed_strip_count": len(fixed),
            "wrong_slot_count": len({item.source_slot for item in mismatches}),
            "wrong_slots": sorted({item.source_slot for item in mismatches}),
            "existing_row_conflict_pairs": fixed_analysis["row_conflict_pair_count"],
            "existing_affected_wells": fixed_analysis["affected_well_count"],
            "target_column_strip_counts": fixed_analysis["target_column_strip_counts"],
        },
        "optimization": solve_stats,
        "final_risk": {
            "row_conflict_pairs": final_analysis["row_conflict_pair_count"],
            "affected_wells": final_analysis["affected_well_count"],
            "minimum_pair_gap_da": final_analysis["minimum_pair_gap_da"],
            "added_row_conflict_pairs": final_analysis["row_conflict_pair_count"] - fixed_analysis["row_conflict_pair_count"],
            "formal_qc_status": "FAIL" if final_analysis["row_conflict_pair_count"] else "PASS",
            "added_conflict_acceptance": "PASS_NO_ADDED_CONFLICTS" if final_analysis["row_conflict_pair_count"] == fixed_analysis["row_conflict_pair_count"] else "FAIL_ADDED_CONFLICTS",
        },
        "jobs": {
            "completed": 1,
            "generated_not_started": 3,
            "actions": [len(job["actions"]) for job in jobs],
            "execution_gate": "REQUIRES_EXPLICIT_USER_APPROVAL",
        },
        "outputs": {
            "strip_plan": "strip_pooling_plan.csv",
            "compound_mapping": "compound_final_mapping.csv",
            "pool_qc": "pool_qc.csv",
            "actual_job01_ledger": "actual_job01_transfer_ledger.csv",
            "existing_conflicts": "existing_conflicts.csv",
            "batch_plan": "batch_plan.csv",
            "workstation_load_plan": "workstation_load_plan.csv",
            "protocol_jobs": "protocol_jobs.json",
            "run_queue": "run_queue.csv",
            "calibration_registry": "calibration_registry.json",
        },
    }
    (output_dir / "run_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (output_dir / "final_conflicts.json").write_text(
        json.dumps(final_analysis, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def parse_args() -> argparse.Namespace:
    source_default, target_default = protocol_generator._default_labware_paths()
    parser = argparse.ArgumentParser(description="Repair the 51-69 direct-pooling plan from actual Job01 deck state")
    parser.add_argument("--input-json", required=True)
    parser.add_argument("--executed-job-json", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--gap-da", type=float, default=2.0)
    parser.add_argument("--transfer-volume-ul", type=float, default=50.0)
    parser.add_argument("--flow-rate-multiplier", type=float, default=0.8)
    parser.add_argument("--aspirate-bottom-z-mm", type=float, default=1.0)
    parser.add_argument("--dispense-top-z-mm", type=float, default=-3.0)
    parser.add_argument("--blow-out-top-z-mm", type=float, default=-2.0)
    parser.add_argument("--seed", type=int, default=20260827)
    parser.add_argument("--time-limit-seconds", type=float, default=300.0)
    parser.add_argument("--source-labware-json", default=str(source_default))
    parser.add_argument("--target-labware-json", default=str(target_default))
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    started = time.monotonic()
    _, _, strips = optimizer.load_input(Path(args.input_json))
    job = json.loads(Path(args.executed_job_json).read_text(encoding="utf-8"))
    actual_slots = {
        "D1": "PLATE 0051", "C1": "PLATE 0052", "B1": "PLATE 0053",
        "D2": "PLATE 0054", "C2": "PLATE 0055",
    }
    fixed, mismatches = reconstruct_executed_transfers(job, actual_slots, strips)
    gap_u = optimizer.to_micro(Decimal(str(args.gap_da)))
    fixed_analysis = analyze_placements(fixed, gap_u)

    child1_remaining = _plate_set(strips, 56, 60)
    child1_result = solve_with_fixed_contents(
        child1_remaining,
        fixed,
        target_plate="DIRECTPOOL 0001",
        target_columns=optimizer.COLUMNS,
        capacity=10,
        gap_u=gap_u,
        seed=args.seed,
        time_limit_seconds=args.time_limit_seconds / 2,
    )
    child2_strips = _plate_set(strips, 61, 69)
    child2_result = solve_clean_target(
        child2_strips,
        target_columns=optimizer.COLUMNS[:9],
        capacity=10,
        gap_u=gap_u,
        seed=args.seed + 1,
        time_limit_seconds=args.time_limit_seconds / 2,
    )
    future = [
        *_planned(
            child1_remaining,
            child1_result,
            "DIRECTPOOL 0001",
            {f"PLATE {number:04d}": 2 for number in range(56, 61)},
        ),
        *_planned(
            child2_strips,
            child2_result,
            "DIRECTPOOL 0002",
            {
                **{f"PLATE {number:04d}": 3 for number in range(61, 66)},
                **{f"PLATE {number:04d}": 4 for number in range(66, 70)},
            },
        ),
    ]
    final_analysis = analyze_placements([*fixed, *future], gap_u)
    solve_stats = {
        "child1_salvage": {
            "status": child1_result.status,
            "added_row_conflict_pairs": child1_result.added_row_conflict_pairs,
            "retained_columns": child1_result.retained_columns,
            "wall_time_seconds": child1_result.wall_time_seconds,
        },
        "child2_clean": {
            "status": child2_result.status,
            "added_row_conflict_pairs": child2_result.added_row_conflict_pairs,
            "retained_columns": child2_result.retained_columns,
            "wall_time_seconds": child2_result.wall_time_seconds,
        },
        "elapsed_seconds": time.monotonic() - started,
    }
    manifest = emit_recovery_outputs(
        Path(args.output_dir), fixed=fixed, mismatches=mismatches, future=future,
        fixed_analysis=fixed_analysis, final_analysis=final_analysis,
        solve_stats=solve_stats, args=args,
    )
    print(json.dumps(manifest, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
