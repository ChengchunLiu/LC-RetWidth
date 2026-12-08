import importlib.util
import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace


MODULE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MODULE_DIR))
MODULE_PATH = MODULE_DIR / "direct_pool_optimizer.py"
SPEC = importlib.util.spec_from_file_location("direct_pool_optimizer", MODULE_PATH)
direct = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = direct
SPEC.loader.exec_module(direct)
import protocol_generator  # noqa: E402

VALIDATOR_PATH = Path(__file__).resolve().parents[1] / "validate_direct_pooling.py"
VALIDATOR_SPEC = importlib.util.spec_from_file_location(
    "validate_direct_pooling", VALIDATOR_PATH
)
validator = importlib.util.module_from_spec(VALIDATOR_SPEC)
sys.modules[VALIDATOR_SPEC.name] = validator
VALIDATOR_SPEC.loader.exec_module(validator)


def fake_compound(compound_id, mass_u):
    return SimpleNamespace(compound_id=compound_id, ion=SimpleNamespace(primary_mz_u=mass_u))


class ExactCyclicPartitionTests(unittest.TestCase):
    def test_exact_gap_is_allowed(self):
        compounds = [fake_compound(str(i), mass) for i, mass in enumerate([
            0, 500_000, 1_000_000, 2_000_000, 2_500_000, 3_000_000,
        ])]
        pools, stats = direct.exact_cyclic_partition(compounds, 2, 2_000_000)
        self.assertIsNotNone(pools)
        self.assertEqual(stats["status"], "OPTIMAL_CONSTRUCTION")
        self.assertEqual(min(pool[1].ion.primary_mz_u - pool[0].ion.primary_mz_u for pool in pools), 2_000_000)

    def test_p_plus_one_clique_is_proven_infeasible(self):
        compounds = [fake_compound(str(i), mass) for i, mass in enumerate([
            0, 500_000, 1_000_000, 1_999_999, 4_000_000, 6_000_000,
        ])]
        pools, stats = direct.exact_cyclic_partition(compounds, 2, 2_000_000)
        self.assertIsNone(pools)
        self.assertEqual(stats["reason"], "P_PLUS_ONE_MASS_CLIQUE")
        self.assertEqual(stats["witness_size"], 4)

    def test_nineteen_sources_use_five_five_five_four_loads(self):
        assignments = []
        for number in range(1, 20):
            plate = f"PLATE {number:04d}"
            compound = SimpleNamespace(source_plate=plate)
            batch_no = 1 if number <= 10 else 2
            assignments.append(SimpleNamespace(
                batch_no=batch_no,
                child_plate=f"DIRECTPOOL {batch_no:04d}",
                compounds=(compound,),
            ))
        batch_records = [
            {"batch_no": 1, "source_plates": [f"PLATE {number:04d}" for number in range(1, 11)]},
            {"batch_no": 2, "source_plates": [f"PLATE {number:04d}" for number in range(11, 20)]},
        ]
        loads = direct.build_load_rounds(assignments, batch_records, 5, 1, 5)
        self.assertEqual([load["source_plate_count"] for load in loads], [5, 5, 5, 4])
        self.assertEqual([load["target_plate_count"] for load in loads], [1, 1, 1, 1])
        self.assertEqual([load["tip_rack_count"] for load in loads], [5, 5, 5, 4])
        self.assertEqual(sum(load["transfer_count"] for load in loads), 19)


class StripPlanValidationTests(unittest.TestCase):
    def test_old_individual_well_plan_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            old_output = Path(directory)
            with (old_output / "direct_pooling_plan.csv").open(
                "w", encoding="utf-8-sig", newline=""
            ) as f:
                writer = csv.writer(f)
                writer.writerow(["Source_Plate", "Source_Well", "Target_Plate", "Target_Column"])
                for row in "ABCDEFGH":
                    writer.writerow(["PLATE 0051", row + "02", "DIRECTPOOL 0001",
                                     ("03" if row == "H" else "02")])
            with self.assertRaisesRegex(AssertionError, "A-H target columns are inconsistent"):
                validator.validate(old_output)


class AtomicStripSolverTests(unittest.TestCase):
    def test_solver_keeps_each_source_plate_on_one_child_plate(self):
        strips = {}
        for plate_number in range(1, 5):
            plate = f"PLATE {plate_number:04d}"
            for column_number in (2, 3):
                strip_id = f"{plate}|{column_number:02d}"
                base = (plate_number * 100 + column_number * 10) * 1_000_000
                strips[strip_id] = SimpleNamespace(
                    strip_id=strip_id,
                    source_plate=plate,
                    source_col=f"{column_number:02d}",
                    masses_u=tuple(base + row * 20_000_000 for row in range(8)),
                )

        result = direct.solve_strip_assignment(
            strips,
            child_bin_counts=(2, 2),
            child_plate_counts=(2, 2),
            bin_capacity=2,
            gap_u=2_000_000,
            seed=20260826,
            time_limit_seconds=5,
        )

        self.assertEqual(set(result.assignment), set(strips))
        bins = {}
        children_by_plate = {}
        for strip_id, destination in result.assignment.items():
            bins.setdefault(destination, []).append(strip_id)
            children_by_plate.setdefault(strips[strip_id].source_plate, set()).add(
                destination[0]
            )
        self.assertEqual(sorted(map(len, bins.values())), [2, 2, 2, 2])
        self.assertTrue(all(len(children) == 1 for children in children_by_plate.values()))
