import csv
import io
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

from charts import chromatogram, peak_labels
from inference import Predictor
from peak_data import (
    METHOD_DEFAULT, adjacent_pairs, export_csv, gaussian_samples, load_case,
    load_methods, ordered_peaks, parse_samples, weight_catalog, WeightSelection,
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
        self.assertTrue(all(not row["rt_weight_files"] and not row["fwhm_weight_files"] for row in rows))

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
                            peak_labels(peaks, "zh"), "zh", focus=focus).to_dict()
        displayed = [point for dataset in spec["datasets"].values() for point in dataset]
        self.assertEqual({point["compound"] for point in displayed}, {peak_labels(peaks, "zh")[focus.first.sample.row]})
        self.assertEqual({point["source"] for point in displayed}, {"预测", "实测参数"})
        self.assertEqual(len([point for point in displayed if "end" in point]), 2)
        full = chromatogram(peaks, {1}, ("prediction", "measured"), peak_labels(peaks)).to_dict()
        start, stop = full["layer"][0]["encoding"]["x"]["scale"]["domain"]
        self.assertEqual(start, 0)
        self.assertGreater(stop, max(p.prediction.rt_min for p in peaks))
        self.assertLess(stop, 32)

    def test_streamlit_serializes_both_chart_datasets(self):
        from streamlit.testing.v1 import AppTest

        page = AppTest.from_file(str(APP / "app.py")).run()
        next(group for group in page.get("button_group") if group.key == "mode").set_value("replay").run()
        self.assertFalse(page.exception)
        chart = page.get("vega_lite_chart")[0].proto
        self.assertEqual(len(chart.datasets), 2)
        self.assertTrue(all(dataset.data.data for dataset in chart.datasets))

    def assert_live_output(self, page, expected):
        self.assertFalse(page.exception)
        self.assertEqual(len(page.get("vega_lite_chart")), int(expected))
        self.assertEqual(len(page.get("download_button")), int(expected))

    def test_edits_invalidate_live_chart_and_csv(self):
        from streamlit.testing.v1 import AppTest

        page = AppTest.from_file(str(APP / "app.py"), default_timeout=30).run()
        page.button(key="example").click().run()
        page.button(key="predict").click().run()
        self.assert_live_output(page, True)

        page.selectbox(key="method_input").select("C01").run()
        self.assert_live_output(page, False)
        page.button(key="predict").click().run()
        self.assert_live_output(page, True)

        page.button(key="weights_rt_toggle").click().run()
        self.assert_live_output(page, True)
        page.checkbox(key="weight_rt_42.pt").uncheck().run()
        self.assert_live_output(page, False)
        page.button(key="predict").click().run()
        self.assert_live_output(page, True)

        page.text_area(key="smiles_input").input("").run()
        self.assert_live_output(page, False)
        page.button(key="predict").click().run()
        self.assertTrue(page.error)
        self.assert_live_output(page, False)

    def test_failed_repeat_prediction_clears_live_output(self):
        from streamlit.testing.v1 import AppTest

        page = AppTest.from_file(str(APP / "app.py"), default_timeout=30).run()
        page.button(key="example").click().run()
        page.button(key="predict").click().run()
        self.assert_live_output(page, True)
        with patch.object(Predictor, "predict", side_effect=RuntimeError("test prediction failure")):
            page.button(key="predict").click().run()
        self.assertTrue(page.error)
        self.assert_live_output(page, False)

    def test_new_smiles_and_another_method(self):
        input_rows = parse_samples("CC(=O)Nc1ccccc1\t乙酰苯胺")
        self.assertNotIn(input_rows[0].smiles, self.predictor.archived)
        self.assertEqual(input_rows[0].name, "乙酰苯胺")
        result = self.predictor.predict(input_rows, self.method)
        self.assertAlmostEqual(result.peaks[0].prediction.rt_min, 7.495109, places=5)
        self.assertAlmostEqual(result.peaks[0].prediction.width_s, 3.604254, places=5)
        self.assertFalse(adjacent_pairs(result))
        alternate = self.predictor.predict(input_rows, self.methods["C01"])
        self.assertNotAlmostEqual(alternate.peaks[0].prediction.rt_min, result.peaks[0].prediction.rt_min, places=3)
        self.assertNotIn(input_rows[0].smiles, self.predictor.library.graphs)

    def test_independent_weight_selection_and_cli(self):
        catalogue = weight_catalog()
        samples = parse_samples("CC(=O)Nc1ccccc1\nc1ccccc1")
        self.assertEqual({target: len(options) for target, options in catalogue.items()}, {"rt": 10, "fwhm": 10})
        default = self.predictor.predict(samples, self.method)
        full = self.predictor.predict(samples, self.method, WeightSelection(tuple(catalogue["rt"]), tuple(catalogue["fwhm"])))
        self.assertEqual(full, default)
        rt_only = self.predictor.predict(samples, self.method, WeightSelection(("rt_42.pt",), full.weights.fwhm))
        self.assertEqual([p.prediction.width_s for p in rt_only.peaks], [p.prediction.width_s for p in full.peaks])
        self.assertNotEqual([p.prediction.rt_min for p in rt_only.peaks], [p.prediction.rt_min for p in full.peaks])
        selected = WeightSelection(("rt_42.pt",), ("fwhm_42.pt",))
        live = self.predictor.predict(samples[:1], self.method, selected)
        original_cli = subprocess.run(
            [sys.executable, "-B", str(APP.parent / "model" / "predict.py"), "--smiles", samples[0].smiles,
             "--method", self.method.code, "--seeds", "42"],
            cwd=APP.parent, capture_output=True, text=True, check=True, timeout=90,
        )
        cli = next(csv.DictReader(io.StringIO(original_cli.stdout)))
        self.assertAlmostEqual(live.peaks[0].prediction.rt_min, float(cli["predicted_rt_min"]), places=9)
        self.assertAlmostEqual(live.peaks[0].prediction.width_s, float(cli["predicted_fwhm_s"]), places=9)
        row = next(csv.DictReader(io.StringIO(export_csv(live, 1.5).decode("utf-8-sig"))))
        self.assertEqual((row["rt_weight_files"], row["fwhm_weight_files"]), ("rt_42.pt", "fwhm_42.pt"))
        with self.assertRaises(ValueError):
            self.predictor.predict(samples, self.method, WeightSelection((), ("fwhm_42.pt",)))

    def test_ten_compounds_and_partial_failure(self):
        ten = parse_samples("CC(=O)Nc1ccccc1\nc1ccccc1\n" + "\n".join(
            peak.sample.smiles for peak in self.case.peaks[:8]
        ))
        mixture = self.predictor.predict(ten, self.method)
        self.assertEqual(len(ordered_peaks(mixture)), 10)
        self.assertEqual(len(adjacent_pairs(mixture)), 9)
        samples = parse_samples("  c1ccccc1  Benzene sample \n\ninvalid CCO\nC1=CC=CC=C1")
        mixed = self.predictor.predict(samples, self.method)
        self.assertEqual([peak.sample.row for peak in mixed.peaks], [1, 3, 4])
        self.assertEqual(len(ordered_peaks(mixed)), 1)
        self.assertEqual(list(peak_labels(ordered_peaks(mixed)).values()), ["01 · Benzene sample"])
        self.assertEqual(mixed.peaks[1].error, "invalid_smiles")
        self.assertEqual(mixed.peaks[2].error, "duplicate")
        self.assertEqual(adjacent_pairs(mixed), [])
        rows = list(csv.DictReader(io.StringIO(export_csv(mixed, 1.5).decode("utf-8-sig"))))
        self.assertEqual([r["status"] for r in rows], ["ok", "failed", "failed"])
        self.assertEqual((rows[0]["smiles"], rows[0]["name"]), ("c1ccccc1", "Benzene sample"))
        self.assertEqual({r["group_status"] for r in rows}, {"incomplete"})
        self.assertTrue(all(not row["minimum_predicted_rs"] for row in rows))
        self.assertIn("32/5", rows[0]["gradient_nodes_min_pct_B"])
        with self.assertRaises(ValueError):
            parse_samples("\n ")
        with self.assertRaises(ValueError):
            parse_samples("CCO\n" * 11)


if __name__ == "__main__":
    unittest.main()
