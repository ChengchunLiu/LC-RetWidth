import sys
import unittest
from pathlib import Path


APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

from library import export_library_csv, load_library, replay_case, screen_library
from structures import molecule_png


class LibraryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = load_library()

    def test_catalog_matches_handover(self):
        self.assertEqual(len(self.data.compounds), 441)
        self.assertEqual(len(self.data.methods), 40)
        self.assertEqual(len(self.data.examples), 3)
        rt, width = self.data.predictions["F6356-0336"][0]
        self.assertAlmostEqual(rt, 11.48782635, places=6)
        self.assertAlmostEqual(width, 3.11456345, places=6)

    def test_library_screening_ranks_conditions(self):
        ids = self.data.examples[0]["ids"][:3]
        candidates = screen_library(ids, self.data.methods, 1.5)
        self.assertEqual(len(candidates), 40)
        self.assertEqual(candidates[0].method.code, "C03")
        self.assertAlmostEqual(candidates[0].predicted.critical.resolution, 30.564729874441174, places=6)
        self.assertEqual(candidates[0].predicted.groups, 3)
        self.assertEqual(candidates[1].method.code, "C01")

    def test_recorded_case_replay(self):
        candidates = replay_case(0, 1.5)
        self.assertEqual([item.method.code for item in candidates], ["C20", "C19"])
        self.assertAlmostEqual(candidates[0].predicted.critical.resolution, 2.78604, places=5)
        self.assertAlmostEqual(candidates[0].observed.critical.resolution, 1.644145, places=5)
        self.assertAlmostEqual(candidates[1].predicted.critical.resolution, 1.025871, places=5)
        self.assertAlmostEqual(candidates[1].observed.critical.resolution, 1.20804, places=5)

    def test_export_uses_handover_columns(self):
        candidates = replay_case(0, 1.5)
        rows = export_library_csv(candidates, "replay", 1.5, "mixture 1", "en").decode("utf-8-sig").splitlines()
        self.assertEqual(
            rows[0],
            "rank,mode,column,temperature_C,flow_mL_min,gradient,threshold,predicted_min_Rs,"
            "predicted_groups,critical_pair,observed_min_Rs,mixture,method_id,gradient_id",
        )
        self.assertIn("replay", rows[1])
        self.assertNotEqual(rows[1].split(",")[10], "")

    def test_structure_renderer(self):
        png = molecule_png("CC(=O)Nc1ccccc1")
        self.assertIsNotNone(png)
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertIsNone(molecule_png("not-a-smiles"))


if __name__ == "__main__":
    unittest.main()
