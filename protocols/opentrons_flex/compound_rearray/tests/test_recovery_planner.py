import importlib.util
import json
import sys
import unittest
from pathlib import Path


MODULE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MODULE_DIR))
MODULE_PATH = MODULE_DIR / "recovery_planner.py"


class RecoveryPlannerTests(unittest.TestCase):
    def test_job01_is_rebuilt_from_the_physical_slot_map(self):
        spec = importlib.util.spec_from_file_location("recovery_planner", MODULE_PATH)
        recovery = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = recovery
        spec.loader.exec_module(recovery)

        output = MODULE_DIR.parent / "data"
        job = json.loads((output / "j01_preinterruption_plan.json").read_text(encoding="utf-8"))
        _, _, all_strips = recovery.optimizer.load_input(output / "normalized_0051_0069.json")
        actual = {
            "D1": "PLATE 0051",
            "C1": "PLATE 0052",
            "B1": "PLATE 0053",
            "D2": "PLATE 0054",
            "C2": "PLATE 0055",
        }

        fixed, mismatches = recovery.reconstruct_executed_transfers(
            job, actual, all_strips
        )

        self.assertEqual(len(fixed), 50)
        self.assertEqual(
            [(item.source_slot, item.planned_source_plate, item.strip.source_plate) for item in mismatches],
            [
                ("B1", "PLATE 0054", "PLATE 0053"),
                ("D2", "PLATE 0055", "PLATE 0054"),
                ("C2", "PLATE 0058", "PLATE 0055"),
            ],
        )
        self.assertEqual(
            {item.strip.source_plate for item in fixed},
            {f"PLATE {number:04d}" for number in range(51, 56)},
        )

    def test_one_da_recovery_adds_no_conflicts(self):
        spec = importlib.util.spec_from_file_location("recovery_planner", MODULE_PATH)
        recovery = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = recovery
        spec.loader.exec_module(recovery)
        output = MODULE_DIR.parent / "data"
        _, _, strips = recovery.optimizer.load_input(output / "normalized_0051_0069.json")
        job = json.loads((output / "j01_preinterruption_plan.json").read_text(encoding="utf-8"))
        fixed, _ = recovery.reconstruct_executed_transfers(
            job,
            {
                "D1": "PLATE 0051", "C1": "PLATE 0052", "B1": "PLATE 0053",
                "D2": "PLATE 0054", "C2": "PLATE 0055",
            },
            strips,
        )
        before = recovery.analyze_placements(fixed, 1_000_000)
        remaining = recovery._plate_set(strips, 56, 60)

        result = recovery.solve_with_fixed_contents(
            remaining,
            fixed,
            target_plate="DIRECTPOOL 0001",
            target_columns=recovery.optimizer.COLUMNS,
            capacity=10,
            gap_u=1_000_000,
            seed=20260827,
            time_limit_seconds=5,
        )
        planned = recovery._planned(
            remaining,
            result,
            "DIRECTPOOL 0001",
            {f"PLATE {number:04d}": 2 for number in range(56, 61)},
        )
        after = recovery.analyze_placements([*fixed, *planned], 1_000_000)

        self.assertEqual(before["row_conflict_pair_count"], 11)
        self.assertEqual(before["affected_well_count"], 11)
        self.assertEqual(result.status, "OPTIMAL")
        self.assertEqual(result.added_row_conflict_pairs, 0)
        self.assertEqual(after["row_conflict_pair_count"], 11)


if __name__ == "__main__":
    unittest.main()
