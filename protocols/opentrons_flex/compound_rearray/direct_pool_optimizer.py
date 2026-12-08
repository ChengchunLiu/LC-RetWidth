from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import time
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

import optimizer
import protocol_generator


PLAN_VERSION = "direct-10in1-v1"
POOLS_PER_CHILD_PLATE = len(optimizer.ROWS) * len(optimizer.COLUMNS)
ATOMIC_PLAN_VERSION = "direct-atomic-strip-10in1-v2"
SOURCE_SLOTS = ("D1", "C1", "B1", "D2", "C2")
TIPRACK_SLOTS = ("A2", "A3", "B2", "B3", "C3")


@dataclass(frozen=True)
class PoolAssignment:
    batch_no: int
    pool_id: str
    child_plate: str
    target_row: str
    target_col: str
    compounds: tuple[optimizer.Compound, ...]

    @property
    def target_well(self) -> str:
        return f"{self.target_row}{self.target_col}"


@dataclass(frozen=True)
class StripSolveResult:
    assignment: dict[str, tuple[int, int]]
    status: str
    retained_columns: int
    wall_time_seconds: float


@dataclass(frozen=True)
class AtomicStripAssignment:
    batch_no: int
    child_plate: str
    target_col: str
    strip: optimizer.Strip


def solve_strip_assignment(
    strips: dict[str, optimizer.Strip],
    *,
    child_bin_counts: tuple[int, ...],
    child_plate_counts: tuple[int, ...],
    bin_capacity: int,
    gap_u: int,
    seed: int,
    time_limit_seconds: float,
    child_columns: tuple[tuple[str, ...], ...] | None = None,
) -> StripSolveResult:
    """Globally assign indivisible A-H strips to capacity-constrained child columns."""
    if len(child_bin_counts) != len(child_plate_counts):
        raise ValueError("Child bin and source-plate counts must have equal length")
    if sum(child_bin_counts) * bin_capacity != len(strips):
        raise ValueError("Child column capacity does not equal the strip count")
    plates = sorted({strip.source_plate for strip in strips.values()}, key=optimizer.plate_number)
    if sum(child_plate_counts) != len(plates):
        raise ValueError("Child source-plate counts do not cover every source plate")
    if child_columns is not None:
        if len(child_columns) != len(child_bin_counts) or any(
            len(columns) != count
            for columns, count in zip(child_columns, child_bin_counts)
        ):
            raise ValueError("Child target columns do not match child bin counts")

    ordered = sorted(strips.values(), key=lambda strip: strip.strip_id)
    bins = [
        (child_index, local_bin)
        for child_index, count in enumerate(child_bin_counts)
        for local_bin in range(count)
    ]
    model = optimizer.cp_model.CpModel()
    x = {
        (strip_index_value, bin_index): model.new_bool_var(
            f"strip_{strip_index_value}_bin_{bin_index}"
        )
        for strip_index_value in range(len(ordered))
        for bin_index in range(len(bins))
    }
    y = {
        (plate_index, child_index): model.new_bool_var(
            f"plate_{plate_index}_child_{child_index}"
        )
        for plate_index in range(len(plates))
        for child_index in range(len(child_bin_counts))
    }
    plate_index = {plate: index for index, plate in enumerate(plates)}

    for strip_index_value in range(len(ordered)):
        model.add(sum(x[strip_index_value, b] for b in range(len(bins))) == 1)
    for bin_index in range(len(bins)):
        model.add(
            sum(x[strip_index_value, bin_index] for strip_index_value in range(len(ordered)))
            == bin_capacity
        )
    for plate_index_value in range(len(plates)):
        model.add(
            sum(y[plate_index_value, child] for child in range(len(child_bin_counts)))
            == 1
        )
    for child_index, count in enumerate(child_plate_counts):
        model.add(sum(y[p, child_index] for p in range(len(plates))) == count)
    for strip_index_value, strip in enumerate(ordered):
        p = plate_index[strip.source_plate]
        for bin_index, (child_index, _) in enumerate(bins):
            model.add(x[strip_index_value, bin_index] <= y[p, child_index])

    bad_pairs = []
    for first_index, first in enumerate(ordered):
        for second_index in range(first_index + 1, len(ordered)):
            second = ordered[second_index]
            if optimizer.strips_incompatible(first, second, gap_u):
                bad_pairs.append((first_index, second_index))
    for first_index, second_index in bad_pairs:
        for bin_index in range(len(bins)):
            model.add(x[first_index, bin_index] + x[second_index, bin_index] <= 1)

    retention_terms = []
    if child_columns is not None:
        for strip_index_value, strip in enumerate(ordered):
            for bin_index, (child_index, local_bin) in enumerate(bins):
                if strip.source_col == child_columns[child_index][local_bin]:
                    retention_terms.append(x[strip_index_value, bin_index])
    if retention_terms:
        model.maximize(sum(retention_terms))

    solver = optimizer.cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(0.1, time_limit_seconds)
    solver.parameters.random_seed = seed
    solver.parameters.num_search_workers = 8
    status_code = solver.solve(model)
    if status_code not in (optimizer.cp_model.OPTIMAL, optimizer.cp_model.FEASIBLE):
        raise RuntimeError(
            json.dumps(
                {
                    "status": solver.status_name(status_code),
                    "strip_count": len(ordered),
                    "incompatible_strip_pair_count": len(bad_pairs),
                },
                ensure_ascii=False,
            )
        )
    assignment = {}
    for strip_index_value, strip in enumerate(ordered):
        for bin_index, destination in enumerate(bins):
            if solver.value(x[strip_index_value, bin_index]):
                assignment[strip.strip_id] = destination
                break
    return StripSolveResult(
        assignment=assignment,
        status=solver.status_name(status_code),
        retained_columns=int(solver.objective_value) if retention_terms else 0,
        wall_time_seconds=solver.wall_time,
    )


def make_strip_assignments(
    *,
    strips: dict[str, optimizer.Strip],
    gap_u: int,
    child_prefix: str,
    child_plate_start: int,
    seed: int,
    time_limit_seconds: float,
) -> tuple[list[AtomicStripAssignment], list[dict[str, Any]], dict[str, Any]]:
    if len({strip.source_plate for strip in strips.values()}) != 19 or len(strips) != 190:
        raise ValueError("Atomic direct pooling currently requires 19 complete source plates")
    child_columns = (tuple(optimizer.COLUMNS), tuple(optimizer.COLUMNS[:9]))
    solved = solve_strip_assignment(
        strips,
        child_bin_counts=(10, 9),
        child_plate_counts=(10, 9),
        bin_capacity=10,
        gap_u=gap_u,
        seed=seed,
        time_limit_seconds=time_limit_seconds,
        child_columns=child_columns,
    )
    child_names = (
        child_plate_name(child_prefix, child_plate_start),
        child_plate_name(child_prefix, child_plate_start + 1),
    )
    assignments = []
    for strip_id, (child_index, local_bin) in solved.assignment.items():
        assignments.append(
            AtomicStripAssignment(
                batch_no=child_index + 1,
                child_plate=child_names[child_index],
                target_col=child_columns[child_index][local_bin],
                strip=strips[strip_id],
            )
        )
    assignments.sort(
        key=lambda item: (
            item.batch_no,
            optimizer.plate_number(item.strip.source_plate),
            int(item.strip.source_col),
        )
    )
    batch_records = []
    for child_index, child_name in enumerate(child_names):
        batch_assignments = [item for item in assignments if item.batch_no == child_index + 1]
        source_plates = sorted(
            {item.strip.source_plate for item in batch_assignments}, key=optimizer.plate_number
        )
        batch_records.append(
            {
                "batch_no": child_index + 1,
                "source_plates": source_plates,
                "child_plates": [child_name],
                "source_plate_count": len(source_plates),
                "child_plate_count": 1,
                "target_columns": list(child_columns[child_index]),
                "strip_count": len(batch_assignments),
                "compound_count": len(batch_assignments) * len(optimizer.ROWS),
            }
        )
    stats = {
        "status": solved.status,
        "method": "CP_SAT_ATOMIC_STRIP_PARTITION",
        "retained_columns": solved.retained_columns,
        "wall_time_seconds": solved.wall_time_seconds,
    }
    return assignments, batch_records, stats


def write_csv(path: Path, headers: list[str], rows: Iterable[Iterable[Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(headers)
        writer.writerows(rows)


def child_plate_name(prefix: str, number: int) -> str:
    return f"{prefix} {number:04d}"


def exact_cyclic_partition(
    compounds: list[optimizer.Compound],
    pool_size: int,
    gap_u: int,
) -> tuple[list[list[optimizer.Compound]] | None, dict[str, Any]]:
    """Partition one-dimensional masses exactly, or return an infeasibility witness.

    With P target pools, sort all masses and assign sorted item i to pool i mod P.
    If mass[i + P] - mass[i] is below the gap, items i..i+P form a clique of
    P+1 mutually incompatible compounds, proving that no P-pool solution exists.
    Otherwise the cyclic assignment is valid and balanced.
    """
    if pool_size <= 0 or len(compounds) % pool_size:
        raise ValueError("Compound count must be divisible by the positive pool size")
    pool_count = len(compounds) // pool_size
    ordered = sorted(compounds, key=lambda c: (c.ion.primary_mz_u, c.compound_id))
    for i in range(len(ordered) - pool_count):
        delta = ordered[i + pool_count].ion.primary_mz_u - ordered[i].ion.primary_mz_u
        if delta < gap_u:
            witness = ordered[i : i + pool_count + 1]
            return None, {
                "status": "INFEASIBLE",
                "reason": "P_PLUS_ONE_MASS_CLIQUE",
                "pool_count": pool_count,
                "witness_size": len(witness),
                "witness_min_mz": optimizer.from_micro(witness[0].ion.primary_mz_u),
                "witness_max_mz": optimizer.from_micro(witness[-1].ion.primary_mz_u),
                "witness_span_da": optimizer.from_micro(delta),
                "witness_compound_ids": [c.compound_id for c in witness],
            }
    pools = [[] for _ in range(pool_count)]
    for index, compound in enumerate(ordered):
        pools[index % pool_count].append(compound)
    minimum = min(
        b.ion.primary_mz_u - a.ion.primary_mz_u
        for pool in pools
        for a, b in zip(pool, pool[1:])
    )
    return pools, {
        "status": "OPTIMAL_CONSTRUCTION",
        "method": "SORTED_CYCLIC_EXACT_PARTITION",
        "pool_count": pool_count,
        "pool_size": pool_size,
        "minimum_primary_gap_da": optimizer.from_micro(minimum),
    }


def select_compounds(
    all_compounds: list[optimizer.Compound],
    plate_start: int,
    plate_end: int,
) -> tuple[list[optimizer.Compound], list[str]]:
    if plate_start > plate_end:
        raise ValueError("plate_start must not exceed plate_end")
    plates = [f"PLATE {number:04d}" for number in range(plate_start, plate_end + 1)]
    selected = [c for c in all_compounds if c.source_plate in set(plates)]
    by_plate = defaultdict(list)
    for compound in selected:
        by_plate[compound.source_plate].append(compound)
    missing = [plate for plate in plates if len(by_plate[plate]) != 80]
    if missing:
        detail = {plate: len(by_plate[plate]) for plate in missing}
        raise ValueError(f"Every selected source plate must contain 80 compounds: {detail}")
    return selected, plates


def make_assignments(
    compounds: list[optimizer.Compound],
    plates: list[str],
    pool_size: int,
    source_plates_per_batch: int,
    gap_u: int,
    child_prefix: str,
    child_plate_start: int,
) -> tuple[list[PoolAssignment], list[dict[str, Any]], list[dict[str, Any]]]:
    if source_plates_per_batch <= 0:
        raise ValueError("source_plates_per_batch must be positive")
    by_plate = defaultdict(list)
    for compound in compounds:
        by_plate[compound.source_plate].append(compound)

    assignments: list[PoolAssignment] = []
    batch_records: list[dict[str, Any]] = []
    solver_records: list[dict[str, Any]] = []
    next_child_number = child_plate_start
    for batch_no, offset in enumerate(range(0, len(plates), source_plates_per_batch), start=1):
        batch_plates = plates[offset : offset + source_plates_per_batch]
        batch_compounds = [c for plate in batch_plates for c in by_plate[plate]]
        pools, stats = exact_cyclic_partition(batch_compounds, pool_size, gap_u)
        stats = {"batch_no": batch_no, "source_plates": batch_plates, **stats}
        solver_records.append(stats)
        if pools is None:
            raise RuntimeError(json.dumps(stats, ensure_ascii=False))
        child_count = math.ceil(len(pools) / POOLS_PER_CHILD_PLATE)
        child_plates = [
            child_plate_name(child_prefix, next_child_number + i)
            for i in range(child_count)
        ]
        for pool_index, pool in enumerate(pools):
            child = child_plates[pool_index // POOLS_PER_CHILD_PLATE]
            well_index = pool_index % POOLS_PER_CHILD_PLATE
            target_col = optimizer.COLUMNS[well_index // len(optimizer.ROWS)]
            target_row = optimizer.ROWS[well_index % len(optimizer.ROWS)]
            assignments.append(PoolAssignment(
                batch_no=batch_no,
                pool_id=f"B{batch_no:02d}-P{pool_index + 1:03d}",
                child_plate=child,
                target_row=target_row,
                target_col=target_col,
                compounds=tuple(pool),
            ))
        batch_records.append({
            "batch_no": batch_no,
            "source_plates": batch_plates,
            "child_plates": child_plates,
            "source_plate_count": len(batch_plates),
            "child_plate_count": len(child_plates),
            "pool_count": len(pools),
            "compound_count": len(batch_compounds),
        })
        next_child_number += child_count
    return assignments, batch_records, solver_records


def build_load_rounds(
    assignments: list[PoolAssignment],
    batch_records: list[dict[str, Any]],
    max_source_plates_per_load: int,
    max_target_plates_per_load: int,
    max_tip_racks_per_load: int,
) -> list[dict[str, Any]]:
    if max_source_plates_per_load <= 0:
        raise ValueError("max_source_plates_per_load must be positive")
    if max_target_plates_per_load <= 0:
        raise ValueError("max_target_plates_per_load must be positive")
    if max_tip_racks_per_load <= 0:
        raise ValueError("max_tip_racks_per_load must be positive")
    targets_by_batch_source: dict[tuple[int, str], set[str]] = defaultdict(set)
    transfer_count_by_batch_source: dict[tuple[int, str], int] = defaultdict(int)
    for assignment in assignments:
        for compound in assignment.compounds:
            key = (assignment.batch_no, compound.source_plate)
            targets_by_batch_source[key].add(assignment.child_plate)
            transfer_count_by_batch_source[key] += 1

    load_rounds: list[dict[str, Any]] = []
    for batch in batch_records:
        batch_no = batch["batch_no"]
        plates = batch["source_plates"]
        for offset in range(0, len(plates), max_source_plates_per_load):
            sources = plates[offset : offset + max_source_plates_per_load]
            targets = sorted(
                {target for source in sources for target in targets_by_batch_source[batch_no, source]},
                key=lambda plate: int(plate.split()[-1]),
            )
            if len(targets) > max_target_plates_per_load:
                raise ValueError(
                    f"Load would require {len(targets)} child plates; maximum is "
                    f"{max_target_plates_per_load}. Reduce source_plates_per_batch."
                )
            tip_rack_count = len(sources)
            if tip_rack_count > max_tip_racks_per_load:
                raise ValueError(
                    f"Load would require {tip_rack_count} tip racks; maximum is "
                    f"{max_tip_racks_per_load}."
                )
            load_rounds.append({
                "load_round": len(load_rounds) + 1,
                "batch_no": batch_no,
                "source_plates": sources,
                "target_plates": targets,
                "source_plate_count": len(sources),
                "target_plate_count": len(targets),
                "tip_rack_count": tip_rack_count,
                "transfer_count": sum(transfer_count_by_batch_source[batch_no, source] for source in sources),
            })
    return load_rounds


def emit_outputs(
    output_dir: Path,
    payload: dict[str, Any],
    assignments: list[PoolAssignment],
    batch_records: list[dict[str, Any]],
    solver_records: list[dict[str, Any]],
    args: argparse.Namespace,
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    load_rounds = build_load_rounds(
        assignments,
        batch_records,
        args.max_source_plates_per_load,
        args.max_target_plates_per_load,
        args.max_tip_racks_per_load,
    )
    transfer_volume = "" if args.transfer_volume_ul is None else args.transfer_volume_ul
    plan_rows = []
    pool_rows = []
    transfer_records = []
    global_pool_no = 0
    for assignment in assignments:
        global_pool_no += 1
        masses = [c.ion.primary_mz_u for c in assignment.compounds]
        minimum = min(b - a for a, b in zip(masses, masses[1:]))
        conflict_count = sum(int(b - a < optimizer.to_micro(Decimal(str(args.gap_da)))) for a, b in zip(masses, masses[1:]))
        manual_count = sum(int(c.ion.manual_review) for c in assignment.compounds)
        pool_rows.append([
            assignment.batch_no,
            global_pool_no,
            assignment.pool_id,
            assignment.child_plate,
            assignment.target_well,
            len(assignment.compounds),
            optimizer.from_micro(minimum),
            conflict_count,
            len({c.source_plate for c in assignment.compounds}),
            " | ".join(c.compound_id for c in assignment.compounds),
            " | ".join(f"{c.source_plate}:{c.source_well}" for c in assignment.compounds),
            " | ".join(f"{optimizer.from_micro(c.ion.primary_mz_u):.6f}" for c in assignment.compounds),
            manual_count,
            "MANUAL_REVIEW" if manual_count else ("PASS" if conflict_count == 0 else "FAIL"),
        ])
        for member_no, compound in enumerate(assignment.compounds, start=1):
            transfer_records.append((assignment, member_no, compound))

    transfer_records.sort(key=lambda item: (
        item[0].batch_no,
        optimizer.plate_number(item[2].source_plate),
        int(item[2].source_col),
        optimizer.ROWS.index(item[2].source_row),
    ))
    plate_sequence: dict[tuple[int, str], int] = {}
    for batch in batch_records:
        for sequence, plate in enumerate(batch["source_plates"], start=1):
            plate_sequence[(batch["batch_no"], plate)] = sequence
    load_lookup: dict[tuple[int, str], tuple[int, int]] = {}
    for load in load_rounds:
        for sequence, plate in enumerate(load["source_plates"], start=1):
            load_lookup[(load["batch_no"], plate)] = (load["load_round"], sequence)
    for step, (assignment, member_no, compound) in enumerate(transfer_records, start=1):
        load_round, sequence_in_load = load_lookup[(assignment.batch_no, compound.source_plate)]
        plan_rows.append([
            PLAN_VERSION,
            step,
            assignment.batch_no,
            load_round,
            sequence_in_load,
            plate_sequence[(assignment.batch_no, compound.source_plate)],
            compound.source_plate,
            compound.source_well,
            compound.compound_id,
            f"{optimizer.from_micro(compound.ion.primary_mz_u):.6f}",
            compound.ion.ion_label,
            compound.ion.rule,
            compound.ion.manual_review,
            assignment.child_plate,
            assignment.target_well,
            assignment.target_row,
            assignment.target_col,
            assignment.pool_id,
            member_no,
            args.pool_size,
            transfer_volume,
            "MANUAL_REVIEW" if compound.ion.manual_review else "PASS",
        ])

    write_csv(output_dir / "direct_pooling_plan.csv", [
        "Plan_Version", "Execution_Step", "Batch_No", "Load_Round",
        "Source_Plate_Sequence_In_Load", "Source_Plate_Sequence",
        "Source_Plate", "Source_Well", "Compound_ID", "Primary_mz", "Ion_Label",
        "Ion_Rule", "Manual_Review", "Target_Plate", "Target_Well", "Target_Row",
        "Target_Column", "Pool_ID", "Pool_Member_No", "Pool_Size",
        "Transfer_Volume_uL", "QC_Status",
    ], plan_rows)
    write_csv(output_dir / "pool_qc.csv", [
        "Batch_No", "Global_Pool_No", "Pool_ID", "Target_Plate", "Target_Well",
        "Compound_Count", "Minimum_Gap_Da", "Hard_Conflict_Count",
        "Distinct_Source_Plate_Count", "Compound_IDs", "Source_Locations",
        "Primary_mz_Values", "Manual_Review_Count", "QC_Status",
    ], pool_rows)
    write_csv(output_dir / "batch_plan.csv", [
        "Batch_No", "Source_Plate_Count", "Child_Plate_Count", "Source_Plates",
        "Child_Plates", "Pool_Count", "Compound_Count", "QC_Status",
    ], ([
        b["batch_no"], b["source_plate_count"], b["child_plate_count"],
        " | ".join(b["source_plates"]), " | ".join(b["child_plates"]),
        b["pool_count"], b["compound_count"], "PASS",
    ] for b in batch_records))
    write_csv(output_dir / "workstation_load_plan.csv", [
        "Load_Round", "Batch_No", "Source_Plate_Count", "Target_Plate_Count",
        "Tip_Rack_Count", "Total_Plate_Count", "Total_Deck_Positions",
        "Source_Plates", "Target_Plates", "Transfer_Count", "QC_Status",
    ], ([
        load["load_round"], load["batch_no"], load["source_plate_count"],
        load["target_plate_count"], load["tip_rack_count"],
        load["source_plate_count"] + load["target_plate_count"],
        load["source_plate_count"] + load["target_plate_count"] + load["tip_rack_count"],
        " | ".join(load["source_plates"]), " | ".join(load["target_plates"]),
        load["transfer_count"], "PASS",
    ] for load in load_rounds))

    manifest = {
        "status": "SUCCESS",
        "plan_version": PLAN_VERSION,
        "input": payload["source"],
        "configuration": {
            "plate_start": args.plate_start,
            "plate_end": args.plate_end,
            "gap_da": args.gap_da,
            "gap_rule": "conflict iff absolute delta < gap_da; equality is allowed",
            "pool_size": args.pool_size,
            "source_plates_per_batch": args.source_plates_per_batch,
            "max_source_plates_per_load": args.max_source_plates_per_load,
            "max_target_plates_per_load": args.max_target_plates_per_load,
            "max_tip_racks_per_load": args.max_tip_racks_per_load,
            "tip_rack_policy": "ONE_TIP_RACK_PER_SOURCE_PLATE",
            "child_plate_usable_rows": list(optimizer.ROWS),
            "child_plate_usable_columns": list(optimizer.COLUMNS),
            "child_prefix": args.child_prefix,
            "child_plate_start": args.child_plate_start,
            "transfer_volume_ul": args.transfer_volume_ul,
            "ion_rule_version": optimizer.ION_RULE_VERSION,
        },
        "algorithm": {
            "name": "SORTED_CYCLIC_EXACT_PARTITION",
            "proof": "If mz[i+P]-mz[i] < gap, compounds i..i+P form a P+1 clique; otherwise rank modulo P is a valid balanced partition.",
            "batches": solver_records,
        },
        "results": {
            "source_plate_count": sum(b["source_plate_count"] for b in batch_records),
            "child_plate_count": sum(b["child_plate_count"] for b in batch_records),
            "batch_count": len(batch_records),
            "workstation_load_round_count": len(load_rounds),
            "maximum_source_plates_in_load": max(load["source_plate_count"] for load in load_rounds),
            "maximum_target_plates_in_load": max(load["target_plate_count"] for load in load_rounds),
            "maximum_tip_racks_in_load": max(load["tip_rack_count"] for load in load_rounds),
            "maximum_deck_positions_used": max(
                load["source_plate_count"] + load["target_plate_count"] + load["tip_rack_count"]
                for load in load_rounds
            ),
            "compound_count": len(plan_rows),
            "pool_count": len(pool_rows),
            "unused_target_well_count": sum(b["child_plate_count"] for b in batch_records) * POOLS_PER_CHILD_PLATE - len(pool_rows),
            "hard_conflict_count": sum(row[7] for row in pool_rows),
            "minimum_primary_gap_da": min(row[6] for row in pool_rows),
            "manual_review_compounds": sum(
                int(compound.ion.manual_review)
                for assignment in assignments
                for compound in assignment.compounds
            ),
        },
        "program_input": {
            "canonical_csv": "direct_pooling_plan.csv",
            "load_plan_csv": "workstation_load_plan.csv",
            "sort_order": ["Load_Round", "Source_Plate_Sequence_In_Load", "Source_Well"],
            "one_row_per_transfer": True,
        },
    }
    (output_dir / "run_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest


def build_atomic_load_rounds(
    assignments: list[AtomicStripAssignment],
    batch_records: list[dict[str, Any]],
    max_source_plates_per_load: int,
) -> list[dict[str, Any]]:
    rounds = []
    for batch in batch_records:
        sources = batch["source_plates"]
        for offset in range(0, len(sources), max_source_plates_per_load):
            loaded = sources[offset : offset + max_source_plates_per_load]
            strips_in_load = [
                item
                for item in assignments
                if item.batch_no == batch["batch_no"]
                and item.strip.source_plate in loaded
            ]
            rounds.append(
                {
                    "load_round": len(rounds) + 1,
                    "batch_no": batch["batch_no"],
                    "source_plates": loaded,
                    "target_plate": batch["child_plates"][0],
                    "source_plate_count": len(loaded),
                    "tip_rack_count": len(loaded),
                    "strip_action_count": len(strips_in_load),
                }
            )
    return rounds


def _atomic_plan_hash(
    assignments: list[AtomicStripAssignment], args: argparse.Namespace
) -> str:
    canonical = {
        "plan_version": ATOMIC_PLAN_VERSION,
        "plate_range": [args.plate_start, args.plate_end],
        "gap_da": args.gap_da,
        "volume_ul": args.transfer_volume_ul,
        "assignments": [
            [
                item.strip.strip_id,
                item.child_plate,
                item.target_col,
            ]
            for item in sorted(assignments, key=lambda value: value.strip.strip_id)
        ],
    }
    encoded = json.dumps(
        canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def emit_atomic_outputs(
    output_dir: Path,
    payload: dict[str, Any],
    compounds: list[optimizer.Compound],
    assignments: list[AtomicStripAssignment],
    batch_records: list[dict[str, Any]],
    solver_stats: dict[str, Any],
    args: argparse.Namespace,
    elapsed_seconds: float,
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    gap_u = optimizer.to_micro(Decimal(str(args.gap_da)))
    plan_sha256 = _atomic_plan_hash(assignments, args)
    loads = build_atomic_load_rounds(
        assignments, batch_records, args.max_source_plates_per_load
    )
    load_by_plate = {
        plate: load
        for load in loads
        for plate in load["source_plates"]
    }
    sequence_by_plate = {
        plate: sequence
        for load in loads
        for sequence, plate in enumerate(load["source_plates"], start=1)
    }

    strip_rows = []
    compound_rows = []
    for step, item in enumerate(assignments, start=1):
        strip = item.strip
        load = load_by_plate[strip.source_plate]
        sequence = sequence_by_plate[strip.source_plate]
        compound_ids = [strip.compounds[row].compound_id for row in optimizer.ROWS]
        masses = [optimizer.from_micro(strip.compounds[row].ion.primary_mz_u) for row in optimizer.ROWS]
        manual_count = sum(int(strip.compounds[row].ion.manual_review) for row in optimizer.ROWS)
        strip_rows.append(
            [
                ATOMIC_PLAN_VERSION,
                step,
                item.batch_no,
                load["load_round"],
                sequence,
                strip.strip_id,
                strip.source_plate,
                strip.source_col,
                f"A{strip.source_col}:H{strip.source_col}",
                item.child_plate,
                item.target_col,
                f"A{item.target_col}:H{item.target_col}",
                " | ".join(compound_ids),
                " | ".join(f"{mass:.6f}" for mass in masses),
                args.transfer_volume_ul,
                manual_count,
                "MANUAL_REVIEW" if manual_count else "PASS",
            ]
        )
        for row in optimizer.ROWS:
            compound = strip.compounds[row]
            compound_rows.append(
                [
                    compound.cdid,
                    compound.compound_id,
                    compound.source_plate,
                    compound.source_well,
                    compound.source_row,
                    compound.source_col,
                    optimizer.from_micro(compound.ion.primary_mz_u),
                    compound.ion.ion_label,
                    compound.ion.rule,
                    compound.ion.manual_review,
                    item.child_plate,
                    f"{row}{item.target_col}",
                    row,
                    item.target_col,
                    item.batch_no,
                    load["load_round"],
                    strip.strip_id,
                    args.transfer_volume_ul,
                    "MANUAL_REVIEW" if compound.ion.manual_review else "PASS",
                ]
            )

    write_csv(
        output_dir / "strip_pooling_plan.csv",
        [
            "Plan_Version",
            "Execution_Step",
            "Batch_No",
            "Load_Round",
            "Source_Plate_Sequence_In_Load",
            "Strip_ID",
            "Source_Plate",
            "Source_Column",
            "Source_Wells_A_to_H",
            "Target_Plate",
            "Target_Column",
            "Target_Wells_A_to_H",
            "Compound_IDs_A_to_H",
            "Primary_mz_A_to_H",
            "Transfer_Volume_uL",
            "Manual_Review_Count",
            "QC_Status",
        ],
        strip_rows,
    )
    write_csv(
        output_dir / "compound_final_mapping.csv",
        [
            "CDID",
            "Compound_ID",
            "Source_Plate",
            "Source_Well",
            "Source_Row",
            "Source_Column",
            "Primary_mz",
            "Ion_Label",
            "Ion_Rule",
            "Manual_Review",
            "Target_Plate",
            "Target_Well",
            "Target_Row",
            "Target_Column",
            "Batch_No",
            "Load_Round",
            "Strip_ID",
            "Transfer_Volume_uL",
            "QC_Status",
        ],
        compound_rows,
    )

    pool_rows = []
    hard_conflicts = 0
    global_minimum: int | None = None
    pool_number = 0
    for batch in batch_records:
        for target_col in batch["target_columns"]:
            strips_in_column = [
                item.strip
                for item in assignments
                if item.child_plate == batch["child_plates"][0]
                and item.target_col == target_col
            ]
            if len(strips_in_column) != 10:
                raise AssertionError("Every target column must contain exactly ten strips")
            for row in optimizer.ROWS:
                pool_number += 1
                members = [strip.compounds[row] for strip in strips_in_column]
                ordered = sorted(members, key=lambda compound: compound.ion.primary_mz_u)
                deltas = [
                    second.ion.primary_mz_u - first.ion.primary_mz_u
                    for first, second in zip(ordered, ordered[1:])
                ]
                minimum = min(deltas)
                conflicts = sum(int(delta < gap_u) for delta in deltas)
                hard_conflicts += conflicts
                global_minimum = minimum if global_minimum is None else min(global_minimum, minimum)
                manual_count = sum(int(compound.ion.manual_review) for compound in members)
                pool_rows.append(
                    [
                        f"P{pool_number:03d}",
                        batch["batch_no"],
                        batch["child_plates"][0],
                        f"{row}{target_col}",
                        row,
                        target_col,
                        len(members),
                        optimizer.from_micro(minimum),
                        conflicts,
                        manual_count,
                        " | ".join(compound.compound_id for compound in ordered),
                        " | ".join(
                            f"{optimizer.from_micro(compound.ion.primary_mz_u):.6f}"
                            for compound in ordered
                        ),
                        "FAIL" if conflicts else ("MANUAL_REVIEW" if manual_count else "PASS"),
                    ]
                )
    if hard_conflicts:
        raise AssertionError(f"Atomic strip solution contains {hard_conflicts} conflicts")
    write_csv(
        output_dir / "pool_qc.csv",
        [
            "Pool_ID",
            "Batch_No",
            "Target_Plate",
            "Target_Well",
            "Target_Row",
            "Target_Column",
            "Compound_Count",
            "Minimum_Gap_Da",
            "Hard_Conflict_Count",
            "Manual_Review_Count",
            "Compound_IDs_By_mz",
            "Primary_mz_Values",
            "QC_Status",
        ],
        pool_rows,
    )

    write_csv(
        output_dir / "batch_plan.csv",
        [
            "Batch_No",
            "Source_Plate_Count",
            "Source_Plates",
            "Target_Plate",
            "Target_Columns",
            "Strip_Count",
            "Compound_Count",
            "QC_Status",
        ],
        (
            [
                batch["batch_no"],
                batch["source_plate_count"],
                " | ".join(batch["source_plates"]),
                batch["child_plates"][0],
                " | ".join(batch["target_columns"]),
                batch["strip_count"],
                batch["compound_count"],
                "PASS",
            ]
            for batch in batch_records
        ),
    )

    if any(
        value is not None
        for value in (
            args.aspirate_flow_ul_s,
            args.dispense_flow_ul_s,
            args.blow_out_flow_ul_s,
        )
    ):
        if not all(
            value is not None
            for value in (
                args.aspirate_flow_ul_s,
                args.dispense_flow_ul_s,
                args.blow_out_flow_ul_s,
            )
        ):
            raise ValueError("All three absolute flow rates must be provided together")
        flow_rate_multiplier = None
        aspirate_flow_ul_s = args.aspirate_flow_ul_s
        dispense_flow_ul_s = args.dispense_flow_ul_s
        blow_out_flow_ul_s = args.blow_out_flow_ul_s
    else:
        flow_rate_multiplier = args.flow_rate_multiplier
        aspirate_flow_ul_s = round(
            protocol_generator.P1000_T1000_DEFAULT_FLOW_UL_S * flow_rate_multiplier,
            6,
        )
        dispense_flow_ul_s = aspirate_flow_ul_s
        blow_out_flow_ul_s = aspirate_flow_ul_s

    parameters = {
        "volume_ul": args.transfer_volume_ul,
        "liquid_name": "DMSO",
        "configure_for_volume_ul": args.transfer_volume_ul,
        "air_gap_ul": 0.0,
        "aspirate_bottom_z_mm": args.aspirate_bottom_z_mm,
        "dispense_top_z_mm": args.dispense_top_z_mm,
        "blow_out_top_z_mm": args.blow_out_top_z_mm,
        "flow_rate_multiplier": flow_rate_multiplier,
        "reference_default_flow_ul_s": (
            protocol_generator.P1000_T1000_DEFAULT_FLOW_UL_S
        ),
        "aspirate_flow_ul_s": aspirate_flow_ul_s,
        "dispense_flow_ul_s": dispense_flow_ul_s,
        "blow_out_flow_ul_s": blow_out_flow_ul_s,
    }
    jobs = []
    generated_protocols = []
    source_definition_path = Path(args.source_labware_json)
    target_definition_path = Path(args.target_labware_json)
    for load in loads:
        job_number = load["load_round"]
        job_id = f"POOL-{args.plate_start:04d}-{args.plate_end:04d}-J{job_number:02d}"
        source_layout = []
        for sequence, plate in enumerate(load["source_plates"]):
            source_layout.append(
                {
                    "source_plate": plate,
                    "source_slot": SOURCE_SLOTS[sequence],
                    "tiprack_slot": TIPRACK_SLOTS[sequence],
                }
            )
        layout_by_plate = {item["source_plate"]: item for item in source_layout}
        load_assignments = sorted(
            (
                item
                for item in assignments
                if item.strip.source_plate in layout_by_plate
            ),
            key=lambda item: (
                optimizer.plate_number(item.strip.source_plate),
                int(item.strip.source_col),
            ),
        )
        actions = []
        for action_number, item in enumerate(load_assignments, start=1):
            layout = layout_by_plate[item.strip.source_plate]
            actions.append(
                {
                    "action_id": f"J{job_number:02d}-T{action_number:03d}",
                    "type": "transfer_strip",
                    "strip_id": item.strip.strip_id,
                    "source_plate": item.strip.source_plate,
                    "source_slot": layout["source_slot"],
                    "source_column": item.strip.source_col,
                    "tiprack_slot": layout["tiprack_slot"],
                    "tip_column": item.strip.source_col,
                    "target_plate": item.child_plate,
                    "target_column": item.target_col,
                    "volume_ul": args.transfer_volume_ul,
                    "compound_ids_a_to_h": [
                        item.strip.compounds[row].compound_id for row in optimizer.ROWS
                    ],
                }
            )
        protocol_file = f"generated_protocols/job_{job_number:02d}.py"
        job_json_file = f"jobs/job_{job_number:02d}.json"
        job = {
            "schema_version": 1,
            "job_id": job_id,
            "queue_order": job_number,
            "plan_sha256": plan_sha256,
            "plan_version": ATOMIC_PLAN_VERSION,
            "batch_no": load["batch_no"],
            "load_round": job_number,
            "target_plate": load["target_plate"],
            "target_change": "LOAD_NEW" if job_number in (1, 3) else "KEEP_LOADED",
            "protocol_file": protocol_file,
            "job_json_file": job_json_file,
            "deck": {
                "heater_shaker_slot": "A1",
                "waste_chute": "external",
                "source_layout": source_layout,
            },
            "parameters": parameters,
            "actions": actions,
        }
        jobs.append(job)
        job_path = output_dir / job_json_file
        job_path.parent.mkdir(parents=True, exist_ok=True)
        job_path.write_text(
            json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        generated_protocols.append(
            protocol_generator.generate_protocol(
                job,
                output_dir / protocol_file,
                source_definition_path=source_definition_path,
                target_definition_path=target_definition_path,
            )
        )

    jobs_document = {
        "schema_version": 1,
        "plan_sha256": plan_sha256,
        "plan_version": ATOMIC_PLAN_VERSION,
        "jobs": jobs,
    }
    (output_dir / "protocol_jobs.json").write_text(
        json.dumps(jobs_document, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    protocol_result_by_job = {item["job_id"]: item for item in generated_protocols}
    write_csv(
        output_dir / "run_queue.csv",
        [
            "Queue_Order",
            "Job_ID",
            "Job_JSON",
            "Protocol_File",
            "Protocol_SHA256",
            "Plan_SHA256",
            "Batch_No",
            "Load_Round",
            "Target_Plate",
            "Target_Change",
            "Source_Plates",
            "Source_Slots",
            "Tiprack_Slots",
            "Expected_Strip_Actions",
        ],
        (
            [
                job["queue_order"],
                job["job_id"],
                job["job_json_file"],
                job["protocol_file"],
                protocol_result_by_job[job["job_id"]]["protocol_sha256"],
                plan_sha256,
                job["batch_no"],
                job["load_round"],
                job["target_plate"],
                job["target_change"],
                " | ".join(item["source_plate"] for item in job["deck"]["source_layout"]),
                " | ".join(item["source_slot"] for item in job["deck"]["source_layout"]),
                " | ".join(item["tiprack_slot"] for item in job["deck"]["source_layout"]),
                len(job["actions"]),
            ]
            for job in jobs
        ),
    )
    write_csv(
        output_dir / "workstation_load_plan.csv",
        [
            "Load_Round",
            "Batch_No",
            "Source_Plate_Count",
            "Target_Plate_Count",
            "Tip_Rack_Count",
            "Total_Deck_Positions",
            "Source_Plates",
            "Target_Plate",
            "Strip_Action_Count",
            "QC_Status",
        ],
        (
            [
                load["load_round"],
                load["batch_no"],
                load["source_plate_count"],
                1,
                load["tip_rack_count"],
                load["source_plate_count"] + load["tip_rack_count"] + 1,
                " | ".join(load["source_plates"]),
                load["target_plate"],
                load["strip_action_count"],
                "PASS",
            ]
            for load in loads
        ),
    )

    manifest = {
        "status": "SUCCESS",
        "plan_version": ATOMIC_PLAN_VERSION,
        "plan_sha256": plan_sha256,
        "input": payload["source"],
        "configuration": {
            "plate_start": args.plate_start,
            "plate_end": args.plate_end,
            "gap_da": args.gap_da,
            "gap_rule": "conflict iff corresponding-row absolute delta < gap_da; equality is allowed",
            "pool_size": 10,
            "strip_rows": list(optimizer.ROWS),
            "source_columns": list(optimizer.COLUMNS),
            "target_columns_by_child": [list(optimizer.COLUMNS), list(optimizer.COLUMNS[:9])],
            "max_source_plates_per_load": args.max_source_plates_per_load,
            "transfer_parameters": parameters,
            "seed": args.seed,
            "time_limit_seconds": args.time_limit_seconds,
            "ion_rule_version": optimizer.ION_RULE_VERSION,
        },
        "algorithm": solver_stats,
        "results": {
            "source_plate_count": 19,
            "child_plate_count": 2,
            "strip_count": len(assignments),
            "compound_count": len(compound_rows),
            "pool_count": len(pool_rows),
            "load_round_count": len(loads),
            "actions_per_job": [len(job["actions"]) for job in jobs],
            "hard_conflict_count": hard_conflicts,
            "minimum_primary_gap_da": optimizer.from_micro(global_minimum or 0),
            "retained_columns": solver_stats["retained_columns"],
            "unused_target_well_count": 8,
            "elapsed_seconds": elapsed_seconds,
        },
        "outputs": {
            "strip_plan": "strip_pooling_plan.csv",
            "compound_mapping": "compound_final_mapping.csv",
            "pool_qc": "pool_qc.csv",
            "protocol_jobs": "protocol_jobs.json",
            "run_queue": "run_queue.csv",
            "generated_protocols": [job["protocol_file"] for job in jobs],
        },
    }
    (output_dir / "run_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def parse_args() -> argparse.Namespace:
    default_source, default_target = protocol_generator._default_labware_paths()
    parser = argparse.ArgumentParser(
        description="Create atomic A-H strip 10-in-1 child-plate pooling plans"
    )
    parser.add_argument("--input-json", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--plate-start", type=int, required=True)
    parser.add_argument("--plate-end", type=int, required=True)
    parser.add_argument("--gap-da", type=float, default=2.0)
    parser.add_argument("--pool-size", type=int, default=10)
    parser.add_argument("--source-plates-per-batch", type=int, default=10)
    parser.add_argument("--max-source-plates-per-load", type=int, default=5)
    parser.add_argument("--max-target-plates-per-load", type=int, default=1)
    parser.add_argument("--max-tip-racks-per-load", "--tip-rack-count", dest="max_tip_racks_per_load", type=int, default=5)
    parser.add_argument("--child-prefix", default="DIRECTPOOL")
    parser.add_argument("--child-plate-start", type=int, default=1)
    parser.add_argument("--transfer-volume-ul", type=float, default=50.0)
    parser.add_argument("--seed", type=int, default=20260826)
    parser.add_argument("--time-limit-seconds", type=float, default=1200.0)
    parser.add_argument("--source-labware-json", default=str(default_source))
    parser.add_argument("--target-labware-json", default=str(default_target))
    parser.add_argument("--aspirate-bottom-z-mm", type=float, default=1.0)
    parser.add_argument("--dispense-top-z-mm", type=float, default=-3.0)
    parser.add_argument("--blow-out-top-z-mm", type=float, default=-2.0)
    parser.add_argument("--flow-rate-multiplier", type=float, default=0.8)
    parser.add_argument("--aspirate-flow-ul-s", type=float)
    parser.add_argument("--dispense-flow-ul-s", type=float)
    parser.add_argument("--blow-out-flow-ul-s", type=float)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if (args.plate_start, args.plate_end) != (51, 69):
        raise ValueError("This atomic direct-pooling profile is fixed to plates 51-69")
    if args.pool_size != 10 or args.source_plates_per_batch != 10:
        raise ValueError("This atomic direct-pooling profile requires pool size 10")
    if args.max_source_plates_per_load != 5:
        raise ValueError("The deck profile requires five source plates per full load")
    if args.max_target_plates_per_load != 1 or args.max_tip_racks_per_load != 5:
        raise ValueError("The deck profile requires one target and at most five tip racks")
    if not 0 < args.flow_rate_multiplier <= 3:
        raise ValueError("flow-rate-multiplier must be greater than 0 and at most 3")
    started = time.monotonic()
    payload, all_compounds, all_strips = optimizer.load_input(Path(args.input_json))
    compounds, strips = optimizer.select_plate_range(
        all_compounds, all_strips, args.plate_start, args.plate_end
    )
    try:
        assignments, batches, solver_stats = make_strip_assignments(
            strips=strips,
            gap_u=optimizer.to_micro(Decimal(str(args.gap_da))),
            child_prefix=args.child_prefix,
            child_plate_start=args.child_plate_start,
            seed=args.seed,
            time_limit_seconds=args.time_limit_seconds,
        )
    except RuntimeError as error:
        output_dir = Path(args.output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        try:
            solver_diagnostic = json.loads(str(error))
        except json.JSONDecodeError:
            solver_diagnostic = {"detail": str(error)}
        failure = {
            "status": "FAILURE",
            "plan_version": ATOMIC_PLAN_VERSION,
            "reason": "NO_ZERO_CONFLICT_ATOMIC_STRIP_SOLUTION",
            "constraints_not_relaxed": [
                "A-H strips remain atomic",
                "corresponding rows preserve A-H",
                f"mass gap remains >= {args.gap_da:.6f} Da",
                "each source plate belongs to one child plate",
            ],
            "solver": solver_diagnostic,
            "elapsed_seconds": time.monotonic() - started,
        }
        (output_dir / "failure_diagnostic.json").write_text(
            json.dumps(failure, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (output_dir / "run_manifest.json").write_text(
            json.dumps(failure, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(json.dumps(failure, ensure_ascii=False))
        return 2
    manifest = emit_atomic_outputs(
        Path(args.output_dir),
        payload,
        compounds,
        assignments,
        batches,
        solver_stats,
        args,
        time.monotonic() - started,
    )
    print(json.dumps({"status": "SUCCESS", **manifest["results"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
