import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "model"))

from colgeognn import DESCRIPTORS
from data import Library


class DescriptorCompatibilityTest(unittest.TestCase):
    def test_new_structure_uses_training_acceptor_definition(self):
        library = Library(ROOT / "data")
        smiles = "Cn1ccnc1"  # 1-methylimidazole, absent from the archived library
        self.assertNotIn(smiles, library.descriptors)
        canonical = library.prepare_smiles(smiles)
        index = DESCRIPTORS.index("NumHAcceptors")
        model_input = library.descriptors[canonical][0, index].item()
        raw_count = model_input * library.scales[index] + library.medians[index]
        self.assertEqual(raw_count, 2)
