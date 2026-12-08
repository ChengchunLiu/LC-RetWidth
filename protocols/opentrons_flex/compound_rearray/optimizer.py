from __future__ import annotations

import argparse
import csv
import hashlib
import heapq
import itertools
import json
import math
import random
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Iterable

from ortools.sat.python import cp_model


ROWS = tuple("ABCDEFGH")
COLUMNS = tuple(f"{i:02d}" for i in range(2, 12))
SCALE = Decimal("1000000")
PROTON = Decimal("1.007276")
SODIUM = Decimal("22.989218")
AMMONIUM = Decimal("18.033823")
ION_RULE_VERSION = "esi-positive-average-mass-v1"
SALT_MASSES = {
    "HCl": Decimal("36.46094"),
    "2 HCl": Decimal("72.92188"),
    "3 HCl": Decimal("109.38282"),
    "(COOH)2": Decimal("90.03488"),
    "HBr": Decimal("80.91194"),
    "C2H5OH": Decimal("46.06844"),
    "Br-": Decimal("79.904"),
    "K+": Decimal("39.0983"),
    "C6H5SO3-": Decimal("157.167"),
    "(CH2OH)3CNH2": Decimal("121.135"),
}


def to_micro(value: Decimal) -> int:
    return int((value * SCALE).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def from_micro(value: int) -> float:
    return float(Decimal(value) / SCALE)


def as_decimal(value: Any, label: str) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid numeric value for {label}: {value!r}") from exc


def plate_number(plate: str) -> int:
    return int(plate.split()[-1])


def replica_name(source_plate: str) -> str:
    return f"REARRAY {plate_number(source_plate):04d}"


def batch_composition(plate_count: int) -> tuple[int, int]:
    """Return (triple_count, quad_count) for the minimum number of 3/4-plate batches."""
    options = []
    for triples in range(plate_count // 3 + 1):
        remainder = plate_count - 3 * triples
        if remainder >= 0 and remainder % 4 == 0:
            quads = remainder // 4
            options.append((triples + quads, triples, quads))
    if not options:
        raise ValueError(f"Plate count {plate_count} cannot be partitioned into 3/4-plate batches")
    _, triples, quads = min(options)
    return triples, quads


@dataclass(frozen=True)
class IonInfo:
    primary_mz_u: int
    ion_label: str
    rule: str
    manual_review: bool
    parent_mass: Decimal | None
    secondary: tuple[tuple[str, int], ...]
    override_used: bool = False


@dataclass
class Compound:
    cdid: int
    compound_id: str
    smiles: str
    source_plate: str
    source_row: str
    source_col: str
    source_well: str
    mw: Decimal
    saltdata: str | None
    weight_mg: Any
    note: Any
    ion: IonInfo
    final_plate: str | None = None
    final_col: str | None = None
    batch_no: int | None = None


@dataclass
class Strip:
    strip_id: str
    source_plate: str
    source_col: str
    compounds: dict[str, Compound]
    masses_u: tuple[int, ...]
    final_source_plate_label: str | None = None
    final_col: str | None = None
    batch_no: int | None = None


@dataclass
class LocalSolution:
    plates: tuple[str, ...]
    assignment: dict[str, str]
    retained: int
    status: str


def derive_ion(record: dict[str, Any], override: dict[str, Any] | None) -> IonInfo:
    mw = as_decimal(record["MW"], f"MW for {record['ID']}")
    if override is not None:
        mz = as_decimal(override["target_mz"], f"target_mz override for {record['ID']}")
        return IonInfo(
            primary_mz_u=to_micro(mz),
            ion_label=str(override.get("ion_label") or "OVERRIDE"),
            rule="USER_OVERRIDE",
            manual_review=False,
            parent_mass=None,
            secondary=(),
            override_used=True,
        )

    salt = None if record.get("SALTDATA") in (None, "") else str(record["SALTDATA"]).strip()
    if salt is not None and salt not in SALT_MASSES:
        raise ValueError(f"Unknown SALTDATA {salt!r} for {record['ID']}")

    manual = False
    secondary: list[tuple[str, int]] = []
    if salt == "Br-":
        primary = mw - SALT_MASSES[salt]
        parent = None
        label, rule = "[M]+", "PERMANENT_CATION_REMOVE_BROMIDE"
    elif salt == "C6H5SO3-":
        primary = mw - SALT_MASSES[salt]
        parent = None
        label, rule = "[M]+", "PERMANENT_CATION_REMOVE_BENZENESULFONATE"
    elif salt == "K+":
        anion = mw - SALT_MASSES[salt]
        parent = anion + PROTON
        primary = parent + PROTON
        label, rule = "[M+H]+ (estimated)", "POTASSIUM_SALT_ESTIMATED_PARENT"
        manual = True
    elif salt == "(CH2OH)3CNH2":
        parent = mw - SALT_MASSES[salt]
        primary = parent + PROTON
        label, rule = "[M+H]+ (estimated)", "TRIS_SALT_ESTIMATED_PARENT"
        manual = True
    else:
        parent = mw - (SALT_MASSES[salt] if salt else Decimal("0"))
        primary = parent + PROTON
        if salt is None:
            label, rule = "[M+H]+", "NEUTRAL_PROTONATED"
        elif salt == "C2H5OH":
            label, rule = "[M+H]+", "REMOVE_ETHANOL_SOLVATE_THEN_PROTONATE"
        else:
            label, rule = "[M+H]+", f"REMOVE_{salt.replace(' ', '_')}_THEN_PROTONATE"

    if parent is not None:
        secondary.append(("[M+Na]+", to_micro(parent + SODIUM)))
        secondary.append(("[M+NH4]+", to_micro(parent + AMMONIUM)))
        if salt == "2 HCl":
            secondary.append(("[M+2H]2+", to_micro((parent + Decimal(2) * PROTON) / Decimal(2))))
        elif salt == "3 HCl":
            secondary.append(("[M+2H]2+", to_micro((parent + Decimal(2) * PROTON) / Decimal(2))))
            secondary.append(("[M+3H]3+", to_micro((parent + Decimal(3) * PROTON) / Decimal(3))))

    return IonInfo(
        primary_mz_u=to_micro(primary),
        ion_label=label,
        rule=rule,
        manual_review=manual,
        parent_mass=parent,
        secondary=tuple(secondary),
    )


def load_input(path: Path) -> tuple[dict[str, Any], list[Compound], dict[str, Strip]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    overrides = {str(r["ID"]): r for r in payload.get("overrides", [])}
    compounds: list[Compound] = []
    seen_ids: set[str] = set()
    seen_cdids: set[int] = set()
    seen_wells: set[tuple[str, str, str]] = set()
    for record in payload["records"]:
        compound_id = str(record["ID"]).strip()
        cdid = int(record["CdId"])
        plate = str(record["Plate"]).strip()
        row = str(record["Row"]).strip().upper()
        col = str(record["Col"]).strip().zfill(2)
        if compound_id in seen_ids:
            raise ValueError(f"Duplicate ID: {compound_id}")
        if cdid in seen_cdids:
            raise ValueError(f"Duplicate CdId: {cdid}")
        if (plate, row, col) in seen_wells:
            raise ValueError(f"Duplicate well: {plate} {row}{col}")
        if row not in ROWS or col not in COLUMNS:
            raise ValueError(f"Unexpected well location: {plate} {row}{col}")
        seen_ids.add(compound_id)
        seen_cdids.add(cdid)
        seen_wells.add((plate, row, col))
        compounds.append(Compound(
            cdid=cdid,
            compound_id=compound_id,
            smiles=str(record["Smiles"]),
            source_plate=plate,
            source_row=row,
            source_col=col,
            source_well=f"{row}{col}",
            mw=as_decimal(record["MW"], f"MW for {compound_id}"),
            saltdata=None if record.get("SALTDATA") in (None, "") else str(record["SALTDATA"]).strip(),
            weight_mg=record.get("Weight, mg"),
            note=record.get("备注"),
            ion=derive_ion(record, overrides.get(compound_id)),
        ))

    grouped: dict[tuple[str, str], dict[str, Compound]] = defaultdict(dict)
    for compound in compounds:
        grouped[(compound.source_plate, compound.source_col)][compound.source_row] = compound
    strips: dict[str, Strip] = {}
    for (plate, col), row_map in grouped.items():
        if set(row_map) != set(ROWS):
            raise ValueError(f"Strip {plate} column {col} does not contain A-H exactly")
        strip_id = f"{plate}|{col}"
        strips[strip_id] = Strip(
            strip_id=strip_id,
            source_plate=plate,
            source_col=col,
            compounds=row_map,
            masses_u=tuple(row_map[r].ion.primary_mz_u for r in ROWS),
        )
    validate_source(compounds, strips)
    return payload, compounds, strips


def validate_source(compounds: list[Compound], strips: dict[str, Strip]) -> None:
    plates = {compound.source_plate for compound in compounds}
    campaign_plates = {f"PLATE {i:04d}" for i in range(51, 70)}
    if len(plates) != 70 and plates != campaign_plates:
        raise ValueError("Expected the 70-plate library or complete archived plates 0051–0069")
    if len(compounds) != 80 * len(plates) or len(strips) != 10 * len(plates):
        raise ValueError("Expected 80 compounds and 10 complete source columns per plate")
    for plate in plates:
        columns = {strip.source_col for strip in strips.values() if strip.source_plate == plate}
        if columns != set(COLUMNS):
            raise ValueError(f"{plate} must have all source columns 02–11")


def select_plate_range(
    compounds: list[Compound],
    strips: dict[str, Strip],
    plate_start: int | None,
    plate_end: int | None,
) -> tuple[list[Compound], dict[str, Strip]]:
    if plate_start is None and plate_end is None:
        return compounds, strips
    if plate_start is None or plate_end is None or plate_start > plate_end:
        raise ValueError("Both --plate-start and --plate-end are required, and start must be <= end")
    wanted = {f"PLATE {number:04d}" for number in range(plate_start, plate_end + 1)}
    available = {c.source_plate for c in compounds}
    missing = sorted(wanted - available, key=plate_number)
    if missing:
        raise ValueError(f"Requested plates are absent: {', '.join(missing)}")
    selected_compounds = [c for c in compounds if c.source_plate in wanted]
    selected_strips = {sid: strip for sid, strip in strips.items() if strip.source_plate in wanted}
    plate_count = len(wanted)
    if len(selected_compounds) != plate_count * 80 or len(selected_strips) != plate_count * 10:
        raise AssertionError("Selected plate range is not complete at 80 compounds / 10 strips per plate")
    batch_composition(plate_count)
    return selected_compounds, selected_strips


def strips_incompatible(a: Strip, b: Strip, gap_u: int) -> bool:
    return any(abs(x - y) < gap_u for x, y in zip(a.masses_u, b.masses_u))


class Optimizer:
    def __init__(self, strips: dict[str, Strip], gap_u: int, seed: int, time_limit_seconds: float):
        self.strips = strips
        self.gap_u = gap_u
        self.seed = seed
        self.rng = random.Random(seed)
        self.deadline = time.monotonic() + time_limit_seconds
        self.plates = sorted({s.source_plate for s in strips.values()}, key=plate_number)
        self.triple_count, self.quad_count = batch_composition(len(self.plates))
        self.batch_count = self.triple_count + self.quad_count
        self.by_plate: dict[str, list[Strip]] = {p: [] for p in self.plates}
        for strip in strips.values():
            self.by_plate[strip.source_plate].append(strip)
        for p in self.plates:
            self.by_plate[p].sort(key=lambda s: s.source_col)
        self.bad_pairs: set[tuple[str, str]] = set()
        all_strips = sorted(strips.values(), key=lambda s: s.strip_id)
        for i, a in enumerate(all_strips):
            for b in all_strips[i + 1:]:
                if strips_incompatible(a, b, gap_u):
                    self.bad_pairs.add((a.strip_id, b.strip_id))
        self.pair_score = self._build_plate_pair_scores()
        self.local_cache: dict[tuple[str, ...], LocalSolution | None] = {}
        self.local_unknown: set[tuple[str, ...]] = set()
        self.seed_covers: list[tuple[tuple[str, ...], ...]] = []

    def remaining(self) -> float:
        return max(0.0, self.deadline - time.monotonic())

    def _build_plate_pair_scores(self) -> dict[tuple[str, str], int]:
        score: dict[tuple[str, str], int] = {}
        for i, p in enumerate(self.plates):
            for q in self.plates[i + 1:]:
                compatible = 0
                for a in self.by_plate[p]:
                    for b in self.by_plate[q]:
                        key = tuple(sorted((a.strip_id, b.strip_id)))
                        if key not in self.bad_pairs:
                            compatible += 1
                score[(p, q)] = compatible
        return score

    def group_score(self, group: tuple[str, ...]) -> int:
        return sum(self.pair_score[tuple(sorted((p, q), key=plate_number))] for p, q in itertools.combinations(group, 2))

    def solve_local(self, group: tuple[str, ...], *, optimize_retention: bool, seconds: float) -> LocalSolution | None:
        group = tuple(sorted(group, key=plate_number))
        if not optimize_retention and group in self.local_cache:
            return self.local_cache[group]
        items = [s for p in group for s in self.by_plate[p]]
        model = cp_model.CpModel()
        x = {(i, d): model.new_bool_var(f"x_{i}_{d}") for i in range(len(items)) for d in range(len(group))}
        for i in range(len(items)):
            model.add(sum(x[i, d] for d in range(len(group))) == 1)
        for d in range(len(group)):
            model.add(sum(x[i, d] for i in range(len(items))) == 10)
        for i, a in enumerate(items):
            for j in range(i + 1, len(items)):
                b = items[j]
                if tuple(sorted((a.strip_id, b.strip_id))) in self.bad_pairs:
                    for d in range(len(group)):
                        model.add(x[i, d] + x[j, d] <= 1)
        if optimize_retention:
            model.maximize(sum(x[i, group.index(item.source_plate)] for i, item in enumerate(items)))
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = max(0.02, seconds)
        solver.parameters.num_search_workers = 1 if optimize_retention else min(8, max(1, len(group) * 2))
        solver.parameters.random_seed = self.seed + sum(plate_number(p) for p in group)
        status = solver.solve(model)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            if not optimize_retention and status == cp_model.INFEASIBLE:
                self.local_cache[group] = None
            elif not optimize_retention:
                self.local_unknown.add(group)
            return None
        assignment: dict[str, str] = {}
        retained = 0
        for i, item in enumerate(items):
            dest_index = next(d for d in range(len(group)) if solver.value(x[i, d]))
            dest = group[dest_index]
            assignment[item.strip_id] = dest
            retained += int(dest == item.source_plate)
        result = LocalSolution(group, assignment, retained, solver.status_name(status))
        if not optimize_retention:
            self.local_cache[group] = result
        return result

    def candidate_groups(self) -> list[tuple[str, ...]]:
        candidates: set[tuple[str, ...]] = set()
        if len(self.plates) <= 22:
            candidates.update(itertools.combinations(self.plates, 3))
            candidates.update(itertools.combinations(self.plates, 4))
        neighbors: dict[str, list[str]] = {}
        for p in self.plates:
            others = [q for q in self.plates if q != p]
            others.sort(key=lambda q: self.pair_score[tuple(sorted((p, q), key=plate_number))], reverse=True)
            neighbors[p] = others
            top3 = others[:14]
            for pair in itertools.combinations(top3, 2):
                candidates.add(tuple(sorted((p, *pair), key=plate_number)))
            top4 = others[:9]
            for trio in itertools.combinations(top4, 3):
                candidates.add(tuple(sorted((p, *trio), key=plate_number)))

        seeded_cover_count = 700 if len(self.plates) >= 50 else 400
        for _ in range(seeded_cover_count):
            order = self.plates[:]
            self.rng.shuffle(order)
            pos = 0
            cover: list[tuple[str, ...]] = []
            for _ in range(self.quad_count):
                group = tuple(sorted(order[pos:pos + 4], key=plate_number))
                candidates.add(group)
                cover.append(group)
                pos += 4
            for _ in range(self.triple_count):
                group = tuple(sorted(order[pos:pos + 3], key=plate_number))
                candidates.add(group)
                cover.append(group)
                pos += 3
            if pos != len(order):
                raise AssertionError("Seeded cover did not consume every plate")
            self.seed_covers.append(tuple(cover))

        for p in self.plates:
            for _ in range(30):
                q = self.rng.choice(neighbors[p][:24])
                r = self.rng.choice(neighbors[q][:24])
                if len({p, q, r}) == 3:
                    candidates.add(tuple(sorted((p, q, r), key=plate_number)))
                s = self.rng.choice(neighbors[r][:24])
                if len({p, q, r, s}) == 4:
                    candidates.add(tuple(sorted((p, q, r, s), key=plate_number)))

        ranked = sorted(candidates, key=lambda g: (self.group_score(g) / math.comb(len(g), 2), len(g)), reverse=True)
        return ranked

    def propose_cover(
        self,
        candidates: list[tuple[str, ...]],
        rejected: set[tuple[str, ...]],
        seconds: float,
        iteration: int,
    ) -> list[tuple[str, ...]] | None:
        """Propose a complete 18-batch cover, favoring already proven local groups."""
        # Keep the master compact. Each prefix contains several complete seeded
        # partitions, so a cover is structurally available before local cuts.
        # Proven-feasible groups accumulate across iterations and let the master
        # splice good pieces from different seeded partitions.
        pool: set[tuple[str, ...]] = {
            group for group, result in self.local_cache.items() if result is not None
        }
        cover_count = min(len(self.seed_covers), max(5, iteration * 5))
        for cover in self.seed_covers[:cover_count]:
            pool.update(cover)
        pool.update(candidates[:500])
        usable = [g for g in pool if g not in rejected]
        model = cp_model.CpModel()
        z = [model.new_bool_var(f"cover_{i}") for i in range(len(usable))]
        by_plate: dict[str, list[int]] = {p: [] for p in self.plates}
        for i, group in enumerate(usable):
            for plate in group:
                by_plate[plate].append(i)
        if any(not indices for indices in by_plate.values()):
            return None
        for indices in by_plate.values():
            model.add(sum(z[i] for i in indices) == 1)
        model.add(sum(z[i] for i, g in enumerate(usable) if len(g) == 3) == self.triple_count)
        model.add(sum(z[i] for i, g in enumerate(usable) if len(g) == 4) == self.quad_count)

        index_by_group = {group: i for i, group in enumerate(usable)}
        hint_cover: tuple[tuple[str, ...], ...] | None = None
        for cover in reversed(self.seed_covers[:cover_count]):
            if all(group in index_by_group for group in cover):
                hint_cover = cover
                break
        if hint_cover is not None:
            hinted = set(hint_cover)
            for i, group in enumerate(usable):
                model.add_hint(z[i], int(group in hinted))

        # A known-feasible group dominates the quality tiebreaker. A small,
        # seeded deterministic jitter prevents repeatedly proposing near-identical
        # covers when several choices have the same compatibility score.
        objective_terms = []
        for i, group in enumerate(usable):
            known_bonus = 1_000_000 if self.local_cache.get(group) is not None else 0
            jitter = (sum((j + 1) * plate_number(p) for j, p in enumerate(group)) + 97 * iteration) % 101
            objective_terms.append((known_bonus + 100 * self.group_score(group) + jitter) * z[i])
        model.maximize(sum(objective_terms))
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = max(0.2, seconds)
        solver.parameters.num_search_workers = 8
        solver.parameters.random_seed = self.seed + iteration
        status = solver.solve(model)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return None
        return [group for i, group in enumerate(usable) if solver.value(z[i])]

    def solve_master(self, feasible: dict[tuple[str, ...], LocalSolution], seconds: float = 3.0) -> list[LocalSolution] | None:
        triples = [g for g in feasible if len(g) == 3]
        quads = [g for g in feasible if len(g) == 4]
        if len(triples) < self.triple_count or len(quads) < self.quad_count:
            return None
        model = cp_model.CpModel()
        groups = triples + quads
        z = [model.new_bool_var(f"g_{i}") for i in range(len(groups))]
        for plate in self.plates:
            indices = [i for i, g in enumerate(groups) if plate in g]
            if not indices:
                return None
            model.add(sum(z[i] for i in indices) == 1)
        model.add(sum(z[i] for i, g in enumerate(groups) if len(g) == 3) == self.triple_count)
        model.add(sum(z[i] for i, g in enumerate(groups) if len(g) == 4) == self.quad_count)
        model.maximize(sum(feasible[g].retained * z[i] for i, g in enumerate(groups)))
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = max(0.1, seconds)
        solver.parameters.num_search_workers = 8
        solver.parameters.random_seed = self.seed
        status = solver.solve(model)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return None
        return [feasible[g] for i, g in enumerate(groups) if solver.value(z[i])]

    def solve_one_visit(self) -> tuple[list[LocalSolution] | None, dict[str, Any]]:
        candidates = self.candidate_groups()
        feasible: dict[tuple[str, ...], LocalSolution] = {}
        rejected: set[tuple[str, ...]] = set()
        evaluated = 0
        selected: list[LocalSolution] | None = None
        started = time.monotonic()
        retention_groups_optimized = 0
        retention_phase_seconds = 0.0
        iteration = 0
        while self.remaining() > 8 and iteration < 100:
            iteration += 1
            proposed = self.propose_cover(
                candidates,
                rejected,
                seconds=min(2.0, max(0.3, self.remaining() / 20)),
                iteration=iteration,
            )
            if proposed is None:
                break
            cover_solutions: list[LocalSolution] = []
            newly_rejected = 0
            for group in proposed:
                cached = self.local_cache.get(group) if group in self.local_cache else None
                if cached is not None:
                    cover_solutions.append(cached)
                    continue
                local = self.solve_local(
                    group,
                    optimize_retention=False,
                    seconds=min(0.5, max(0.08, self.remaining() / 100)),
                )
                evaluated += 1
                if local is None:
                    rejected.add(group)
                    newly_rejected += 1
                else:
                    feasible[group] = local
                    cover_solutions.append(local)
            print(json.dumps({
                "event": "cover_iteration",
                "iteration": iteration,
                "evaluated": evaluated,
                "feasible": len(feasible),
                "rejected": len(rejected),
                "selected_infeasible": newly_rejected,
                "remaining_seconds": round(self.remaining(), 1),
            }), flush=True)
            if newly_rejected == 0 and len(cover_solutions) == self.batch_count:
                selected = cover_solutions
                break

            if iteration % 10 == 0 and len(feasible) >= 18:
                exact = self.solve_master(feasible, seconds=min(1.5, max(0.2, self.remaining() / 30)))
                if exact is not None:
                    selected = exact
                    break

        # Expand deliberately around the highest-complementarity groups if the
        # lazy cover loop has not yet assembled a complete proven cover.
        sequential_evaluated = 0
        if selected is None:
            for group in candidates:
                if self.remaining() < 8:
                    break
                if group in self.local_cache or group in rejected:
                    continue
                local = self.solve_local(
                    group,
                    optimize_retention=False,
                    seconds=min(0.12, max(0.04, self.remaining() / 5000)),
                )
                evaluated += 1
                sequential_evaluated += 1
                if local is not None:
                    feasible[group] = local
                if sequential_evaluated % 250 == 0:
                    exact = self.solve_master(feasible, seconds=min(2.0, max(0.3, self.remaining() / 20)))
                    print(json.dumps({
                        "event": "ranked_expansion",
                        "evaluated": evaluated,
                        "feasible": len(feasible),
                        "feasible_triples": sum(len(g) == 3 for g in feasible),
                        "feasible_quads": sum(len(g) == 4 for g in feasible),
                        "remaining_seconds": round(self.remaining(), 1),
                    }), flush=True)
                    if exact is not None:
                        selected = exact
                        break

        if selected is None and feasible and self.remaining() > 1:
            selected = self.solve_master(feasible, seconds=min(8.0, self.remaining()))
        if selected is not None and self.remaining() > 15:
            retention_started = time.monotonic()
            retention_deadline = min(self.deadline - 12, retention_started + min(600.0, self.remaining() * 0.65))

            # Add more proven groups before the secondary movement objective.
            # The chosen cover itself is always retained, so this phase cannot
            # lose the already-found zero-conflict solution.
            for group in candidates:
                if time.monotonic() >= min(retention_deadline, retention_started + 180.0) or len(feasible) >= 5000:
                    break
                if group in feasible or group in self.local_cache or group in rejected:
                    continue
                local = self.solve_local(group, optimize_retention=False, seconds=0.10)
                evaluated += 1
                if local is not None:
                    feasible[group] = local

            selected_groups = {local.plates for local in selected}
            ranked_feasible = sorted(
                feasible,
                key=lambda g: (g not in selected_groups, -self.group_score(g), tuple(plate_number(p) for p in g)),
            )
            retention_pool: dict[tuple[str, ...], LocalSolution] = {}
            for group in ranked_feasible[:3000]:
                if time.monotonic() >= retention_deadline:
                    break
                requested = 0.60 if group in selected_groups else 0.20
                seconds = min(requested, max(0.05, retention_deadline - time.monotonic()))
                better = self.solve_local(group, optimize_retention=True, seconds=seconds)
                if better is not None:
                    retention_pool[group] = better
                    retention_groups_optimized += 1
            if all(group in retention_pool for group in selected_groups):
                improved_cover = self.solve_master(retention_pool, seconds=min(30.0, max(0.5, self.remaining() - 8)))
                if improved_cover is not None:
                    selected = improved_cover
            retention_phase_seconds = time.monotonic() - retention_started

        if selected is not None:
            refined: list[LocalSolution] = []
            for local in selected:
                seconds = min(2.0, max(0.1, self.remaining() / max(1, len(selected) - len(refined))))
                better = self.solve_local(local.plates, optimize_retention=True, seconds=seconds)
                refined.append(better or local)
            selected = sorted(refined, key=lambda s: min(plate_number(p) for p in s.plates))
        stats = {
            "candidate_groups_total": len(candidates),
            "candidate_groups_evaluated": evaluated,
            "feasible_candidate_groups": len(feasible),
            "rejected_candidate_groups": len(rejected),
            "cover_iterations": iteration,
            "ranked_expansion_evaluated": sequential_evaluated,
            "feasible_triples": sum(len(g) == 3 for g in feasible),
            "feasible_quads": sum(len(g) == 4 for g in feasible),
            "retention_groups_optimized": retention_groups_optimized,
            "retention_phase_seconds": round(retention_phase_seconds, 3),
            "elapsed_seconds": round(time.monotonic() - started, 3),
        }
        return selected, stats


def assign_columns(selected: list[LocalSolution], strips: dict[str, Strip]) -> list[dict[str, Any]]:
    batches: list[dict[str, Any]] = []
    for batch_no, solution in enumerate(selected, start=1):
        by_dest: dict[str, list[Strip]] = {p: [] for p in solution.plates}
        for strip_id, dest in solution.assignment.items():
            by_dest[dest].append(strips[strip_id])
        for dest, items in by_dest.items():
            retained = [s for s in items if s.source_plate == dest]
            moved = [s for s in items if s.source_plate != dest]
            used_cols = {s.source_col for s in retained}
            free_cols = [c for c in COLUMNS if c not in used_cols]
            for strip in retained:
                strip.final_col = strip.source_col
            for strip, col in zip(sorted(moved, key=lambda s: (plate_number(s.source_plate), s.source_col)), free_cols):
                strip.final_col = col
            for strip in items:
                strip.final_source_plate_label = dest
                strip.batch_no = batch_no
                for compound in strip.compounds.values():
                    compound.final_plate = replica_name(dest)
                    compound.final_col = strip.final_col
                    compound.batch_no = batch_no
        batches.append({
            "batch_no": batch_no,
            "source_plates": list(solution.plates),
            "target_plates": [replica_name(p) for p in solution.plates],
            "source_plate_count": len(solution.plates),
            "target_plate_count": len(solution.plates),
            "retained_strips": solution.retained,
            "reassigned_strips": len(solution.assignment) - solution.retained,
        })
    return batches


def solve_repeat_assignment(
    strips: dict[str, Strip],
    gap_u: int,
    seed: int,
    deadline: float,
) -> tuple[dict[str, str] | None, dict[str, Any]]:
    """Repair fallback: balanced min-conflicts strip swaps across all 70 targets."""
    rng = random.Random(seed + 900_001)
    plates = sorted({s.source_plate for s in strips.values()}, key=plate_number)
    all_strips = sorted(strips.values(), key=lambda s: (plate_number(s.source_plate), s.source_col))
    bad: set[tuple[str, str]] = set()
    for i, a in enumerate(all_strips):
        for b in all_strips[i + 1:]:
            if strips_incompatible(a, b, gap_u):
                bad.add(tuple(sorted((a.strip_id, b.strip_id))))

    if len(all_strips) <= 250:
        model = cp_model.CpModel()
        plate_index = {plate: index for index, plate in enumerate(plates)}
        strip_index = {strip.strip_id: index for index, strip in enumerate(all_strips)}
        x = {
            (i, d): model.new_bool_var(f"repair_x_{i}_{d}")
            for i in range(len(all_strips))
            for d in range(len(plates))
        }
        for i in range(len(all_strips)):
            model.add(sum(x[i, d] for d in range(len(plates))) == 1)
        for d in range(len(plates)):
            model.add(sum(x[i, d] for i in range(len(all_strips))) == 10)
        for first_id, second_id in bad:
            i, j = strip_index[first_id], strip_index[second_id]
            for d in range(len(plates)):
                model.add(x[i, d] + x[j, d] <= 1)

        edge_used = {}
        for source in plates:
            source_items = [i for i, strip in enumerate(all_strips) if strip.source_plate == source]
            for d in range(len(plates)):
                edge = model.new_bool_var(f"edge_{plate_index[source]}_{d}")
                edge_used[(source, d)] = edge
                for i in source_items:
                    model.add(x[i, d] <= edge)
                model.add(edge <= sum(x[i, d] for i in source_items))
        retained_expr = sum(
            x[i, plate_index[strip.source_plate]]
            for i, strip in enumerate(all_strips)
        )
        # One retained strip dominates the interaction-edge tiebreaker.
        model.maximize(1000 * retained_expr - sum(edge_used.values()))
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = max(1.0, deadline - time.monotonic())
        solver.parameters.num_search_workers = 8
        solver.parameters.random_seed = seed + 900_001
        status = solver.solve(model)
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            assignment = {}
            for i, strip in enumerate(all_strips):
                dest = next(plates[d] for d in range(len(plates)) if solver.value(x[i, d]))
                assignment[strip.strip_id] = dest
            return assignment, {
                "repeat_repair_status": "SUCCESS",
                "repeat_repair_method": "CP_SAT_GLOBAL_ASSIGNMENT",
                "repeat_repair_solver_status": solver.status_name(status),
                "repeat_repair_retained_strips": int(solver.value(retained_expr)),
                "repeat_repair_source_target_edges": sum(int(solver.value(edge)) for edge in edge_used.values()),
                "repeat_repair_objective": solver.objective_value,
                "repeat_repair_best_bound": solver.best_objective_bound,
            }
        return None, {
            "repeat_repair_status": "FAILED",
            "repeat_repair_method": "CP_SAT_GLOBAL_ASSIGNMENT",
            "repeat_repair_solver_status": solver.status_name(status),
        }

    def pair_bad(a: Strip, b: Strip) -> bool:
        return tuple(sorted((a.strip_id, b.strip_id))) in bad

    def conflict_pairs(items: list[Strip]) -> list[tuple[Strip, Strip]]:
        return [(a, b) for a, b in itertools.combinations(items, 2) if pair_bad(a, b)]

    best_assignment: dict[str, str] | None = None
    best_conflicts = math.inf
    iterations = 0
    restarts = 0
    while time.monotonic() < deadline and restarts < 30:
        restarts += 1
        if restarts == 1:
            bins = {p: sorted((s for s in all_strips if s.source_plate == p), key=lambda s: s.source_col) for p in plates}
        else:
            shuffled = all_strips[:]
            rng.shuffle(shuffled)
            bins = {p: shuffled[i * 10:(i + 1) * 10] for i, p in enumerate(plates)}
        locations = {s.strip_id: p for p, items in bins.items() for s in items}
        stagnant = 0
        while time.monotonic() < deadline:
            conflicts = [(p, a, b) for p, items in bins.items() for a, b in conflict_pairs(items)]
            iterations += 1
            if len(conflicts) < best_conflicts:
                best_conflicts = len(conflicts)
                best_assignment = dict(locations)
                stagnant = 0
            else:
                stagnant += 1
            if not conflicts:
                # Spend a small bounded pass improving retained strips without
                # reintroducing a hard conflict.
                for _ in range(5000):
                    a, b = rng.sample(all_strips, 2)
                    pa, pb = locations[a.strip_id], locations[b.strip_id]
                    if pa == pb:
                        continue
                    gain = int(b.source_plate == pa) + int(a.source_plate == pb) - int(a.source_plate == pa) - int(b.source_plate == pb)
                    if gain <= 0:
                        continue
                    if any(pair_bad(b, other) for other in bins[pa] if other is not a):
                        continue
                    if any(pair_bad(a, other) for other in bins[pb] if other is not b):
                        continue
                    ia, ib = bins[pa].index(a), bins[pb].index(b)
                    bins[pa][ia], bins[pb][ib] = b, a
                    locations[a.strip_id], locations[b.strip_id] = pb, pa
                return dict(locations), {
                    "repeat_repair_status": "SUCCESS",
                    "repeat_repair_iterations": iterations,
                    "repeat_repair_restarts": restarts,
                    "repeat_repair_best_conflicts": 0,
                }

            _, a, _ = rng.choice(conflicts)
            pa = locations[a.strip_id]
            before_a = len(conflict_pairs(bins[pa]))
            candidates = [s for s in all_strips if locations[s.strip_id] != pa]
            rng.shuffle(candidates)
            best_swap = None
            best_delta = math.inf
            best_gain = -math.inf
            for b in candidates[: min(500, len(candidates))]:
                pb = locations[b.strip_id]
                before = before_a + len(conflict_pairs(bins[pb]))
                trial_a = [x for x in bins[pa] if x is not a] + [b]
                trial_b = [x for x in bins[pb] if x is not b] + [a]
                after = len(conflict_pairs(trial_a)) + len(conflict_pairs(trial_b))
                delta = after - before
                gain = int(b.source_plate == pa) + int(a.source_plate == pb) - int(a.source_plate == pa) - int(b.source_plate == pb)
                if (delta, -gain) < (best_delta, -best_gain):
                    best_delta, best_gain, best_swap = delta, gain, b
                    if delta < 0 and after == 0:
                        break
            if best_swap is None:
                break
            b = best_swap
            pb = locations[b.strip_id]
            if best_delta > 0 and stagnant < 50:
                continue
            ia, ib = bins[pa].index(a), bins[pb].index(b)
            bins[pa][ia], bins[pb][ib] = b, a
            locations[a.strip_id], locations[b.strip_id] = pb, pa
            if stagnant > 250:
                break

    return None, {
        "repeat_repair_status": "FAILED",
        "repeat_repair_iterations": iterations,
        "repeat_repair_restarts": restarts,
        "repeat_repair_best_conflicts": None if math.isinf(best_conflicts) else best_conflicts,
    }


def assign_repeat_columns_and_batches(
    assignment: dict[str, str],
    strips: dict[str, Strip],
    seed: int,
    time_limit_seconds: float = 60.0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    by_dest: dict[str, list[Strip]] = defaultdict(list)
    for strip_id, dest in assignment.items():
        by_dest[dest].append(strips[strip_id])
    for dest, items in by_dest.items():
        retained = [s for s in items if s.source_plate == dest]
        moved = [s for s in items if s.source_plate != dest]
        used_cols = {s.source_col for s in retained}
        free_cols = [c for c in COLUMNS if c not in used_cols]
        for strip in retained:
            strip.final_col = strip.source_col
        for strip, col in zip(sorted(moved, key=lambda s: (plate_number(s.source_plate), s.source_col)), free_cols):
            strip.final_col = col
        for strip in items:
            strip.final_source_plate_label = dest
            for compound in strip.compounds.values():
                compound.final_plate = replica_name(dest)
                compound.final_col = strip.final_col

    edge_to_strip_ids: dict[tuple[str, str], list[str]] = defaultdict(list)
    for strip_id, dest in assignment.items():
        edge_to_strip_ids[(strips[strip_id].source_plate, dest)].append(strip_id)

    # Build a deterministic greedy schedule first. It supplies both an upper bound and
    # a complete fallback if the exact scheduler reaches its time limit unexpectedly.
    remaining = set(strips)
    greedy_edge_batches: list[list[tuple[str, str]]] = []
    while remaining:
        edge_counts = Counter((strips[sid].source_plate, assignment[sid]) for sid in remaining)
        seed_edge = max(edge_counts, key=lambda edge: (edge_counts[edge], -plate_number(edge[0]), -plate_number(edge[1])))
        sources, targets = {seed_edge[0]}, {seed_edge[1]}
        while len(sources) < 4 or len(targets) < 4:
            options: list[tuple[int, str, str]] = []
            if len(sources) < 4:
                for source in {edge[0] for edge in edge_counts} - sources:
                    score = sum(count for (s, t), count in edge_counts.items() if s == source and t in targets)
                    options.append((score, "source", source))
            if len(targets) < 4:
                for target in {edge[1] for edge in edge_counts} - targets:
                    score = sum(count for (s, t), count in edge_counts.items() if t == target and s in sources)
                    options.append((score, "target", target))
            if not options:
                break
            score, kind, plate = max(options, key=lambda item: (item[0], -plate_number(item[2])))
            if score <= 0:
                break
            (sources if kind == "source" else targets).add(plate)
        selected_ids = sorted(
            (sid for sid in remaining if strips[sid].source_plate in sources and assignment[sid] in targets),
            key=lambda sid: (plate_number(strips[sid].source_plate), strips[sid].source_col),
        )
        if not selected_ids:
            raise AssertionError("Repeat batch scheduler made no progress")
        greedy_edge_batches.append(sorted({(strips[sid].source_plate, assignment[sid]) for sid in selected_ids}))
        remaining.difference_update(selected_ids)

    edges = sorted(edge_to_strip_ids, key=lambda edge: (plate_number(edge[0]), plate_number(edge[1])))
    sources = sorted({edge[0] for edge in edges}, key=plate_number)
    targets = sorted({edge[1] for edge in edges}, key=plate_number)
    max_batches = len(greedy_edge_batches)
    model = cp_model.CpModel()
    edge_batch = {
        (e, b): model.new_bool_var(f"schedule_edge_{e}_{b}")
        for e in range(len(edges))
        for b in range(max_batches)
    }
    source_in = {
        (b, source): model.new_bool_var(f"schedule_source_{b}_{plate_number(source)}")
        for b in range(max_batches)
        for source in sources
    }
    target_in = {
        (b, target): model.new_bool_var(f"schedule_target_{b}_{plate_number(target)}")
        for b in range(max_batches)
        for target in targets
    }
    used = [model.new_bool_var(f"schedule_used_{b}") for b in range(max_batches)]

    for e in range(len(edges)):
        model.add(sum(edge_batch[e, b] for b in range(max_batches)) == 1)
    for b in range(max_batches):
        batch_vars = [edge_batch[e, b] for e in range(len(edges))]
        model.add_max_equality(used[b], batch_vars)
        for source in sources:
            incident = [edge_batch[e, b] for e, edge in enumerate(edges) if edge[0] == source]
            model.add_max_equality(source_in[b, source], incident)
        for target in targets:
            incident = [edge_batch[e, b] for e, edge in enumerate(edges) if edge[1] == target]
            model.add_max_equality(target_in[b, target], incident)
        model.add(sum(source_in[b, source] for source in sources) <= 4)
        model.add(sum(target_in[b, target] for target in targets) <= 4)
        if b + 1 < max_batches:
            model.add(used[b] >= used[b + 1])

    appearances = sum(source_in.values()) + sum(target_in.values())
    batch_count = sum(used)
    # One plate appearance dominates every possible change in the batch-count tiebreaker.
    model.minimize((max_batches + 1) * appearances + batch_count)

    greedy_batch_by_edge = {
        edge: batch_index
        for batch_index, batch_edges in enumerate(greedy_edge_batches)
        for edge in batch_edges
    }
    for e, edge in enumerate(edges):
        for b in range(max_batches):
            model.add_hint(edge_batch[e, b], int(greedy_batch_by_edge[edge] == b))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(1.0, time_limit_seconds)
    solver.parameters.num_search_workers = 8
    solver.parameters.random_seed = seed + 900_002
    status = solver.solve(model)
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        selected_edge_batches = [
            [edges[e] for e in range(len(edges)) if solver.value(edge_batch[e, b])]
            for b in range(max_batches)
            if solver.value(used[b])
        ]
        schedule_stats = {
            "repeat_schedule_method": "CP_SAT_EDGE_BATCHING",
            "repeat_schedule_solver_status": solver.status_name(status),
            "repeat_schedule_batch_count": int(solver.value(batch_count)),
            "repeat_schedule_plate_appearances": int(solver.value(appearances)),
            "repeat_schedule_objective": solver.objective_value,
            "repeat_schedule_best_bound": solver.best_objective_bound,
            "repeat_schedule_greedy_batch_count": max_batches,
        }
    else:
        selected_edge_batches = greedy_edge_batches
        greedy_appearances = sum(
            len({edge[0] for edge in batch_edges}) + len({edge[1] for edge in batch_edges})
            for batch_edges in greedy_edge_batches
        )
        schedule_stats = {
            "repeat_schedule_method": "GREEDY_FALLBACK",
            "repeat_schedule_solver_status": solver.status_name(status),
            "repeat_schedule_batch_count": max_batches,
            "repeat_schedule_plate_appearances": greedy_appearances,
            "repeat_schedule_greedy_batch_count": max_batches,
        }

    batches: list[dict[str, Any]] = []
    for batch_no, batch_edges in enumerate(selected_edge_batches, start=1):
        selected_ids = sorted(
            (sid for edge in batch_edges for sid in edge_to_strip_ids[edge]),
            key=lambda sid: (plate_number(strips[sid].source_plate), strips[sid].source_col),
        )
        actual_sources = sorted({edge[0] for edge in batch_edges}, key=plate_number)
        actual_targets = sorted({edge[1] for edge in batch_edges}, key=plate_number)
        retained_count = 0
        for sid in selected_ids:
            strip = strips[sid]
            strip.batch_no = batch_no
            retained_count += int(strip.source_plate == assignment[sid])
            for compound in strip.compounds.values():
                compound.batch_no = batch_no
        batches.append({
            "batch_no": batch_no,
            "source_plates": actual_sources,
            "target_plates": [replica_name(p) for p in actual_targets],
            "source_plate_count": len(actual_sources),
            "target_plate_count": len(actual_targets),
            "retained_strips": retained_count,
            "reassigned_strips": len(selected_ids) - retained_count,
        })
    return batches, schedule_stats


def independent_validate(compounds: list[Compound], strips: dict[str, Strip], batches: list[dict[str, Any]], gap_u: int, allow_repeat: bool = False) -> dict[str, Any]:
    source_plate_set = {c.source_plate for c in compounds}
    plate_count = len(source_plate_set)
    triple_count, quad_count = batch_composition(plate_count)
    expected_batch_count = triple_count + quad_count
    if len(compounds) != plate_count * 80 or len(strips) != plate_count * 10:
        raise AssertionError("Source counts changed")
    if any(c.final_plate is None or c.final_col is None or c.batch_no is None for c in compounds):
        raise AssertionError("Some compounds have no final location")
    final_wells = {(c.final_plate, c.source_row, c.final_col) for c in compounds}
    if len(final_wells) != len(compounds):
        raise AssertionError("Duplicate final wells")
    by_plate: dict[str, list[Compound]] = defaultdict(list)
    by_pool: dict[tuple[str, str], list[Compound]] = defaultdict(list)
    for c in compounds:
        by_plate[c.final_plate].append(c)
        by_pool[(c.final_plate, c.source_row)].append(c)
    if len(by_plate) != plate_count or any(len(v) != 80 for v in by_plate.values()):
        raise AssertionError("Final plate capacity validation failed")
    if len(by_pool) != plate_count * len(ROWS) or any(len(v) != 10 for v in by_pool.values()):
        raise AssertionError("Final pool size validation failed")
    failures = 0
    minimum = None
    for items in by_pool.values():
        values = sorted(c.ion.primary_mz_u for c in items)
        for a, b in zip(values, values[1:]):
            delta = b - a
            minimum = delta if minimum is None else min(minimum, delta)
            failures += int(delta < gap_u)
    if failures:
        raise AssertionError(f"Final layout has {failures} hard mass conflicts")
    source_appearances = [p for b in batches for p in b["source_plates"]]
    target_appearances = [p for b in batches for p in b["target_plates"]]
    one_visit = (
        len(batches) == expected_batch_count
        and len(source_appearances) == plate_count
        and len(set(source_appearances)) == plate_count
        and len(target_appearances) == plate_count
        and len(set(target_appearances)) == plate_count
    )
    if not one_visit and not allow_repeat:
        raise AssertionError("One-visit batching validation failed without repeat mode")
    if any(b["source_plate_count"] > 4 or b.get("target_plate_count", len(b["target_plates"])) > 4 for b in batches):
        raise AssertionError("A batch exceeds four source or target plates")
    return {
        "compound_count": len(compounds),
        "strip_count": len(strips),
        "final_plate_count": len(by_plate),
        "pool_count": len(by_pool),
        "batch_count": len(batches),
        "one_visit_solution": one_visit,
        "source_plate_appearances": len(source_appearances),
        "target_plate_appearances": len(target_appearances),
        "extra_source_plate_appearances": len(source_appearances) - plate_count,
        "extra_target_plate_appearances": len(target_appearances) - plate_count,
        "hard_conflict_count": failures,
        "minimum_primary_gap_da": from_micro(minimum or 0),
    }


def write_csv(path: Path, headers: list[str], rows: Iterable[Iterable[Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(headers)
        writer.writerows(rows)


def emit_outputs(output_dir: Path, payload: dict[str, Any], compounds: list[Compound], strips: dict[str, Strip], batches: list[dict[str, Any]], gap_u: int, args: argparse.Namespace, solver_stats: dict[str, Any], elapsed: float) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    compounds_sorted = sorted(compounds, key=lambda c: c.cdid)
    final_sorted = sorted(compounds, key=lambda c: (plate_number(c.final_plate.replace("REARRAY", "PLATE")), c.source_row, int(c.final_col)))

    mapping_headers = ["CdId", "Compound_ID", "Original_Plate", "Original_Well", "Original_Row", "Original_Column", "Original_MW", "SALTDATA", "Primary_Target_mz", "Primary_Ion", "Ion_Rule", "Override_Used", "Manual_Review", "Final_Plate", "Final_Well", "Final_Row", "Final_Column", "Batch_No", "Plate_Reassigned", "Column_Changed", "SMILES", "备注"]
    mapping_rows = []
    for c in compounds_sorted:
        mapping_rows.append([c.cdid, c.compound_id, c.source_plate, c.source_well, c.source_row, c.source_col, float(c.mw), c.saltdata, from_micro(c.ion.primary_mz_u), c.ion.ion_label, c.ion.rule, c.ion.override_used, c.ion.manual_review, c.final_plate, f"{c.source_row}{c.final_col}", c.source_row, c.final_col, c.batch_no, c.final_plate != replica_name(c.source_plate), c.final_col != c.source_col, c.smiles, c.note])
    write_csv(output_dir / "compound_final_mapping.csv", mapping_headers, mapping_rows)

    final_headers = ["Final_Plate", "Final_Well", "Final_Row", "Final_Column", "Compound_ID", "CdId", "Primary_Target_mz", "Primary_Ion", "Original_Plate", "Original_Well", "SALTDATA", "Manual_Review"]
    write_csv(output_dir / "final_plate_layout.csv", final_headers, ([c.final_plate, f"{c.source_row}{c.final_col}", c.source_row, c.final_col, c.compound_id, c.cdid, from_micro(c.ion.primary_mz_u), c.ion.ion_label, c.source_plate, c.source_well, c.saltdata, c.ion.manual_review] for c in final_sorted))

    strip_headers = ["Step_No", "Batch_No", "Source_Plate", "Source_Column", "Source_Wells_A_to_H", "Target_Plate", "Target_Column", "Target_Wells_A_to_H", "Plate_Reassigned", "Column_Changed", "Compound_IDs_A_to_H", "Primary_mz_A_to_H", "Manual_Review_Count", "QC_Status"]
    strip_rows = []
    step = 0
    for batch in batches:
        batch_strips = [s for s in strips.values() if s.batch_no == batch["batch_no"]]
        for s in sorted(batch_strips, key=lambda x: (plate_number(x.source_plate), int(x.source_col))):
            step += 1
            ids = " | ".join(s.compounds[r].compound_id for r in ROWS)
            masses = " | ".join(f"{from_micro(s.compounds[r].ion.primary_mz_u):.6f}" for r in ROWS)
            manual_count = sum(int(s.compounds[r].ion.manual_review) for r in ROWS)
            strip_rows.append([step, batch["batch_no"], s.source_plate, s.source_col, f"A{s.source_col}:H{s.source_col}", replica_name(s.final_source_plate_label), s.final_col, f"A{s.final_col}:H{s.final_col}", s.final_source_plate_label != s.source_plate, s.final_col != s.source_col, ids, masses, manual_count, "MANUAL_REVIEW" if manual_count else "PASS"])
    write_csv(output_dir / "strip_transfer_plan.csv", strip_headers, strip_rows)

    batch_headers = ["Batch_No", "Source_Plate_Count", "Target_Plate_Count", "Source_Plates", "Target_Plates", "Retained_Strips", "Reassigned_Strips", "QC_Status"]
    write_csv(output_dir / "batch_load_plan.csv", batch_headers, ([b["batch_no"], b["source_plate_count"], b.get("target_plate_count", len(b["target_plates"])), " | ".join(b["source_plates"]), " | ".join(b["target_plates"]), b["retained_strips"], b["reassigned_strips"], "PASS"] for b in batches))

    by_pool: dict[tuple[str, str], list[Compound]] = defaultdict(list)
    for c in compounds:
        by_pool[(c.final_plate, c.source_row)].append(c)
    pool_headers = ["Pool_ID", "Final_Plate", "Pool_Row", "Compound_Count", "Min_Primary_mz", "Max_Primary_mz", "Min_Adjacent_Delta_Da", "Conflict_Count", "Manual_Review_Count", "QC_Status", "Compound_IDs_By_mz"]
    pool_rows = []
    for idx, ((plate, row), items) in enumerate(sorted(by_pool.items(), key=lambda kv: (plate_number(kv[0][0].replace("REARRAY", "PLATE")), kv[0][1])), start=1):
        ordered = sorted(items, key=lambda c: c.ion.primary_mz_u)
        deltas = [b.ion.primary_mz_u - a.ion.primary_mz_u for a, b in zip(ordered, ordered[1:])]
        conflicts = sum(int(d < gap_u) for d in deltas)
        manual_count = sum(int(c.ion.manual_review) for c in items)
        qc_status = "FAIL" if conflicts else ("MANUAL_REVIEW" if manual_count else "PASS")
        pool_rows.append([f"P{idx:03d}", plate, row, len(items), from_micro(ordered[0].ion.primary_mz_u), from_micro(ordered[-1].ion.primary_mz_u), from_micro(min(deltas)), conflicts, manual_count, qc_status, " | ".join(c.compound_id for c in ordered)])
    write_csv(output_dir / "pool_validation.csv", pool_headers, pool_rows)

    risk_headers = ["Final_Plate", "Pool_Row", "Compound_ID", "Original_Plate", "Original_Well", "Risk_Type", "Risk_mz", "Conflicting_Compound_ID", "Conflicting_Primary_mz", "Delta_Da", "Severity", "Review_Status"]
    risk_rows = []
    for (plate, row), items in sorted(by_pool.items()):
        for c in items:
            if c.ion.manual_review:
                risk_rows.append([plate, row, c.compound_id, c.source_plate, c.source_well, "MANUAL_TARGET_MZ_REVIEW", from_micro(c.ion.primary_mz_u), "", "", "", "MANUAL_REVIEW", "OPEN"])
            for label, risk_u in c.ion.secondary:
                matches = []
                for other in items:
                    if other.compound_id == c.compound_id:
                        continue
                    delta = abs(risk_u - other.ion.primary_mz_u)
                    if delta < gap_u:
                        matches.append((other, delta))
                if matches:
                    for other, delta in matches:
                        risk_rows.append([plate, row, c.compound_id, c.source_plate, c.source_well, label, from_micro(risk_u), other.compound_id, from_micro(other.ion.primary_mz_u), from_micro(delta), "ADVISORY", "OPEN"])
                else:
                    risk_rows.append([plate, row, c.compound_id, c.source_plate, c.source_well, label, from_micro(risk_u), "", "", "", "INFO", "NOT_DETECTED"])
    write_csv(output_dir / "ion_risk_report.csv", risk_headers, risk_rows)

    validation = independent_validate(compounds, strips, batches, gap_u, allow_repeat=args.allow_repeat)
    manifest = {
        "status": "SUCCESS",
        "input": payload["source"],
        "configuration": {
            "gap_da": args.gap_da,
            "gap_rule": "conflict iff absolute delta < gap_da; equality is allowed",
            "max_source_plates_per_batch": 4,
            "replica_prefix": "REARRAY",
            "seed": args.seed,
            "time_limit_minutes": args.time_limit_minutes,
            "allow_repeat": args.allow_repeat,
            "plate_start": args.plate_start,
            "plate_end": args.plate_end,
            "selected_plate_count": len({c.source_plate for c in compounds}),
            "batch_composition": {
                "triples": batch_composition(len({c.source_plate for c in compounds}))[0],
                "quads": batch_composition(len({c.source_plate for c in compounds}))[1],
            },
            "ion_rule_version": ION_RULE_VERSION,
        },
        "solver": solver_stats,
        "results": {
            **validation,
            "retained_strips": sum(b["retained_strips"] for b in batches),
            "reassigned_strips": sum(b["reassigned_strips"] for b in batches),
            "manual_review_compounds": sum(int(c.ion.manual_review) for c in compounds),
            "ion_risk_rows": len(risk_rows),
            "total_elapsed_seconds": round(elapsed, 3),
        },
        "salt_mass_rules_da": {k: str(v) for k, v in SALT_MASSES.items()},
        "proton_mass_da": str(PROTON),
        "source_reference_url": "https://mscore.web.unc.edu/helpful-info/",
    }
    (output_dir / "run_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def write_failure(output_dir: Path, payload: dict[str, Any], args: argparse.Namespace, stats: dict[str, Any], elapsed: float) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    repeat_failed = args.allow_repeat and stats.get("repeat_repair_status") == "FAILED"
    selected_plate_count = (
        args.plate_end - args.plate_start + 1
        if args.plate_start is not None and args.plate_end is not None
        else 70
    )
    triples, quads = batch_composition(selected_plate_count)
    minimum_batch_count = triples + quads
    manifest = {
        "status": "NO_REPEAT_REPAIR_SOLUTION_FOUND" if repeat_failed else "NO_ONE_VISIT_SOLUTION_FOUND",
        "input": payload["source"],
        "configuration": vars(args),
        "solver": stats,
        "message": (
            "No zero-conflict repeat-repair solution was found within the configured time."
            if repeat_failed
            else f"No {minimum_batch_count}-batch one-visit exact cover was found. Repeat mode was not applied automatically."
        ),
        "total_elapsed_seconds": round(elapsed, 3),
    }
    (output_dir / "run_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Optimize 8-well strip rearraying for 96-well compound libraries")
    parser.add_argument("--input-json", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--gap-da", type=float, default=2.0)
    parser.add_argument("--time-limit-minutes", type=float, default=20.0)
    parser.add_argument("--seed", type=int, default=20260826)
    parser.add_argument("--allow-repeat", action="store_true")
    parser.add_argument("--skip-one-visit", action="store_true")
    parser.add_argument("--plate-start", type=int)
    parser.add_argument("--plate-end", type=int)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    started = time.monotonic()
    payload, all_compounds, all_strips = load_input(Path(args.input_json))
    compounds, strips = select_plate_range(all_compounds, all_strips, args.plate_start, args.plate_end)
    gap_u = to_micro(Decimal(str(args.gap_da)))
    total_seconds = args.time_limit_minutes * 60
    if args.skip_one_visit and not args.allow_repeat:
        raise ValueError("--skip-one-visit requires --allow-repeat")
    if args.skip_one_visit:
        selected = None
        solver_stats = {"one_visit_skipped": True, "reason": "Previously diagnosed as infeasible or explicitly bypassed"}
    else:
        one_visit_seconds = total_seconds * (0.65 if args.allow_repeat else 1.0)
        optimizer = Optimizer(strips, gap_u, args.seed, one_visit_seconds)
        selected, solver_stats = optimizer.solve_one_visit()
    output_dir = Path(args.output_dir)
    if selected is None:
        if not args.allow_repeat:
            write_failure(output_dir, payload, args, solver_stats, time.monotonic() - started)
            print(json.dumps({"status": "NO_ONE_VISIT_SOLUTION_FOUND", **solver_stats}), flush=True)
            return 2
        repair_deadline = started + total_seconds
        assignment, repair_stats = solve_repeat_assignment(strips, gap_u, args.seed, repair_deadline)
        solver_stats.update(repair_stats)
        if assignment is None:
            write_failure(output_dir, payload, args, solver_stats, time.monotonic() - started)
            print(json.dumps({"status": "NO_REPEAT_REPAIR_SOLUTION_FOUND", **solver_stats}), flush=True)
            return 3
        schedule_seconds = max(30.0, total_seconds * 0.15)
        batches, schedule_stats = assign_repeat_columns_and_batches(
            assignment, strips, args.seed, schedule_seconds
        )
        solver_stats.update(schedule_stats)
    else:
        batches = assign_columns(selected, strips)
    manifest = emit_outputs(output_dir, payload, compounds, strips, batches, gap_u, args, solver_stats, time.monotonic() - started)
    print(json.dumps({"status": "SUCCESS", **manifest["results"]}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
