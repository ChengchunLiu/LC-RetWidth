import csv
import io
import sys
import unittest
from pathlib import Path


APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

from charts import chromatogram, peak_labels
from inference import Predictor
from peak_data import (
    METHOD_DEFAULT, adjacent_pairs, export_csv, gaussian_samples, load_case,
    load_methods, ordered_peaks, parse_samples,
)


class WorkbenchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.methods = load_methods()
        cls.method = cls.methods[METHOD_DEFAULT]
        cls.case = load_case(cls.method)
        cls.predictor = Predictor()

    def test_b3_replay(self):
        self.assertEqual(len(self.methods), 40)
        self.assertEqual(self.method.nodes[-1], (32, 5))
        for field, expected in [("prediction", 2.7267934819939437), ("measured", 3.0376768332251722)]:
            self.assertEqual([p.sample.row for p in ordered_peaks(self.case, field)], list(range(1, 11)))
            pairs = adjacent_pairs(self.case, field)
            self.assertEqual(len(pairs), 9)
            critical = min(pairs, key=lambda pair: pair.resolution)
            self.assertEqual((critical.first.sample.name, critical.second.sample.name), ("F6448-2090", "F6443-9747"))
            self.assertAlmostEqual(critical.resolution, expected, places=12)
        rows = list(csv.DictReader(io.StringIO(export_csv(self.case, 1.5).decode("utf-8-sig"))))
        self.assertEqual(len(rows), 10)
        self.assertTrue(all(row["model_version"] and row["measured_height_uV"] for row in rows))

    def test_gaussian_and_zoom(self):
        peak = self.case.peaks[0]
        signal = peak.prediction
        samples = gaussian_samples(signal, 1)
        center = len(samples) // 2
        self.assertEqual(samples[center], (signal.rt_min, 1))
        left, right = samples[center - 10], samples[center + 10]
        self.assertAlmostEqual(left[1], 0.5)
        self.assertAlmostEqual(right[1], 0.5)
        self.assertAlmostEqual((right[0] - left[0]) * 60, signal.width_s)
        peaks = ordered_peaks(self.case)
        focus = min(adjacent_pairs(self.case), key=lambda pair: pair.resolution)
        spec = chromatogram(peaks, {focus.first.sample.row}, ("prediction", "measured"),
                            peak_labels(peaks), 32, focus=focus).to_dict()
        displayed = [point for dataset in spec["datasets"].values() for point in dataset]
        self.assertEqual({point["compound"] for point in displayed}, {peak_labels(peaks)[focus.first.sample.row]})
        self.assertEqual({point["source"] for point in displayed}, {"预测", "实测参数"})
        self.assertEqual(len([point for point in displayed if "end" in point]), 2)

    def test_streamlit_serializes_both_chart_datasets(self):
        from streamlit.testing.v1 import AppTest

        page = AppTest.from_file(str(APP / "app.py")).run()
        page.get("button_group")[0].set_value("论文案例回放").run()
        self.assertFalse(page.exception)
        chart = page.get("vega_lite_chart")[0].proto
        self.assertEqual(len(chart.datasets), 2)
        self.assertTrue(all(dataset.data.data for dataset in chart.datasets))

    def test_new_smiles_and_another_method(self):
        input_rows = parse_samples("CC(=O)Nc1ccccc1\t乙酰苯胺")
        self.assertNotIn(input_rows[0].smiles, self.predictor.archived)
        result = self.predictor.predict(input_rows, self.method)
        self.assertAlmostEqual(result.peaks[0].prediction.rt_min, 7.495109, places=5)
        self.assertAlmostEqual(result.peaks[0].prediction.width_s, 3.604254, places=5)
        self.assertFalse(adjacent_pairs(result))
        alternate = self.predictor.predict(input_rows, self.methods["C01"])
        self.assertNotAlmostEqual(alternate.peaks[0].prediction.rt_min, result.peaks[0].prediction.rt_min, places=3)
        self.assertNotIn(input_rows[0].smiles, self.predictor.library.graphs)

    def test_ten_compounds_and_partial_failure(self):
        ten = parse_samples("CC(=O)Nc1ccccc1\nc1ccccc1\n" + "\n".join(
            peak.sample.smiles for peak in self.case.peaks[:8]
        ))
        mixture = self.predictor.predict(ten, self.method)
        self.assertEqual(len(ordered_peaks(mixture)), 10)
        self.assertEqual(len(adjacent_pairs(mixture)), 9)
        mixed = self.predictor.predict(parse_samples("c1ccccc1\t苯\n\ninvalid\nC1=CC=CC=C1"), self.method)
        self.assertEqual([peak.sample.row for peak in mixed.peaks], [1, 3, 4])
        self.assertEqual(len(ordered_peaks(mixed)), 1)
        self.assertIn("重复", mixed.peaks[2].error)
        self.assertEqual(adjacent_pairs(mixed), [])
        rows = list(csv.DictReader(io.StringIO(export_csv(mixed, 1.5).decode("utf-8-sig"))))
        self.assertEqual([r["status"] for r in rows], ["ok", "failed", "failed"])
        self.assertEqual({r["group_status"] for r in rows}, {"incomplete"})
        self.assertTrue(all(not row["minimum_predicted_rs"] for row in rows))
        self.assertIn("32/5", rows[0]["gradient_nodes_min_pct_B"])
        with self.assertRaises(ValueError):
            parse_samples("\n ")
        with self.assertRaises(ValueError):
            parse_samples("CCO\n" * 11)


if __name__ == "__main__":
    unittest.main()
