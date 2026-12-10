import csv
import io
import json
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch


APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

from charts import chromatogram, peak_labels
from inference import Predictor
from peak_data import (
    METHOD_DEFAULT, adjacent_pairs, export_csv, export_recommendations, gaussian_samples, load_case,
    load_methods, ordered_peaks, parse_samples, rank_candidates, weight_catalog, WeightSelection,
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
        start, stop = full["layer"][1]["layer"][0]["encoding"]["x"]["scale"]["domain"]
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
        spec = json.loads(chart.spec)
        params = {param["name"]: param for param in spec["params"]}
        self.assertEqual(params["time_span"]["bind"]["input"], "range")
        self.assertEqual(params["prediction_style"]["bind"]["options"], ["dashed", "solid"])
        self.assertEqual(params["time_pan"]["bind"], "scales")
        self.assertIn("time_span", params["time_window"]["expr"])
        self.assertIn("time_pan.time", params["time_center"]["expr"])
        x_scale = spec["layer"][1]["layer"][0]["encoding"]["x"]["scale"]
        self.assertEqual(x_scale["domainRaw"]["expr"], "time_window")

    def test_streamlit_renders_lc_recommendation_details(self):
        from streamlit.testing.v1 import AppTest

        page = AppTest.from_file(str(APP / "app.py"), default_timeout=30).run()
        page.button_group(key="mode").set_value("recommend").run()
        self.assertEqual(page.button_group(key="recommend_engine").value, "lc_live")
        page.multiselect(key="recommend_filter_temperature").set_value([25.0])
        page.multiselect(key="recommend_filter_flow").set_value([1.0])
        page.multiselect(key="recommend_filter_gradient").set_value(["G3"])
        page.button(key="example").click().run()
        self.assertEqual(page.text_area(key="smiles_input").value.splitlines(), [
            "CC(=O)Nc1ccccc1 Acetanilide", "Cc1ccccc1 Toluene", "O=C(c1ccccc1)c1ccccc1",
        ])
        self.assertFalse(page.get("image") or page.get("imgs"))
        page.button(key="refresh_structures").click().run()
        self.assertEqual(len(page.get("image") or page.get("imgs")), 3)
        self.assertEqual([caption.value for caption in page.caption[1:4]],
                         ["CC(=O)Nc1ccccc1", "Cc1ccccc1", "O=C(c1ccccc1)c1ccccc1"])
        self.assertFalse(page.get("download_button"))
        page.button(key="run_recommendation").click().run()

        self.assertFalse(page.exception)
        candidates = page.session_state["recommendation"]
        self.assertEqual({candidate.result.method.code for candidate in candidates}, {"C03", "C13-2"})
        self.assertEqual(len(page.selectbox(key="recommendation_detail").options), 2)
        self.assertTrue(any(heading.value == "Peak Results" for heading in page.subheader))
        self.assertEqual(sum(heading.value == "Molecular Structures" for heading in page.subheader), 1)
        self.assertEqual(len(page.get("download_button")), 2)

    def assert_recommendation_displayed(self, page, expected):
        self.assertFalse(page.exception)
        self.assertEqual(bool(page.get("vega_lite_chart")), expected)
        self.assertEqual(any(widget.key == "recommendation_detail" for widget in page.selectbox), expected)
        self.assertEqual(len(page.get("download_button")), 2 if expected else 0)

    def test_live_recommendation_invalidation(self):
        from streamlit.testing.v1 import AppTest

        page = AppTest.from_file(str(APP / "app.py"), default_timeout=30).run()
        page.button_group(key="mode").set_value("recommend").run()
        page.multiselect(key="recommend_filter_column").set_value(["C18"])
        page.multiselect(key="recommend_filter_temperature").set_value([25.0])
        page.multiselect(key="recommend_filter_flow").set_value([1.0])
        page.multiselect(key="recommend_filter_gradient").set_value(["G3"])
        page.button(key="example").click().run()
        page.button(key="run_recommendation").click().run()
        self.assert_recommendation_displayed(page, True)

        # The threshold classifies already-scored methods; it does not change the model inputs.
        page.number_input(key="threshold_recommend").set_value(2.0).run()
        self.assert_recommendation_displayed(page, True)
        page.multiselect(key="recommend_filter_gradient").set_value([]).run()
        self.assertTrue(page.button(key="run_recommendation").disabled)
        self.assert_recommendation_displayed(page, False)
        page.multiselect(key="recommend_filter_gradient").set_value(["G2"]).run()
        page.button(key="run_recommendation").click().run()
        self.assertEqual(page.selectbox(key="recommendation_detail").value, "C02")

        page.button(key="weights_rt_toggle").click().run()
        self.assert_recommendation_displayed(page, True)
        page.checkbox(key="weight_rt_42.pt").uncheck().run()
        self.assert_recommendation_displayed(page, False)
        page.button(key="run_recommendation").click().run()
        self.assert_recommendation_displayed(page, True)

        # With identical inputs an unsuccessful resubmission must still invalidate the last run.
        with patch.object(Predictor, "predict_many", side_effect=RuntimeError("simulated model failure")):
            page.button(key="run_recommendation").click().run()
        self.assertTrue(page.error)
        self.assert_recommendation_displayed(page, False)
        page.button(key="run_recommendation").click().run()
        self.assert_recommendation_displayed(page, True)
        page.text_area(key="smiles_input").input("CCO").run()
        self.assert_recommendation_displayed(page, False)
        page.button(key="run_recommendation").click().run()
        self.assertTrue(page.error)
        self.assert_recommendation_displayed(page, False)

    def test_recommendation_batches_and_excludes_failed_methods(self):
        samples = parse_samples("CC(=O)Nc1ccccc1\nCc1ccccc1\nO=C(c1ccccc1)c1ccccc1")
        weights = WeightSelection(("rt_42.pt",), ("fwhm_42.pt",))
        methods = [self.methods["C03"], self.methods["C13-2"]]
        results = self.predictor.predict_many(samples, methods, weights)
        for method, result in zip(methods, results, strict=True):
            self.assertEqual(result.method, method)
            self.assertEqual(result.weights, weights)
            self.assertEqual(len(adjacent_pairs(result)), 2)
            single = self.predictor.predict(samples, method, weights)
            for many, one in zip(result.peaks, single.peaks, strict=True):
                self.assertAlmostEqual(many.prediction.rt_min, one.prediction.rt_min, places=4)
                self.assertAlmostEqual(many.prediction.width_s, one.prediction.width_s, places=4)
        self.assertTrue(all(sample.smiles not in self.predictor.library.graphs for sample in samples))

        tie = replace(results[0], method=methods[1])
        failed = replace(results[0], method=self.methods["C01"], peaks=(
            replace(results[0].peaks[0], prediction=None, error="prediction_failed"), *results[0].peaks[1:]
        ))
        ranked = rank_candidates([tie, failed, results[0]])
        self.assertEqual([(item.rank, item.result.method.code) for item in ranked], [(1, "C03"), (2, "C13-2"), (None, "C01")])
        rows = list(csv.DictReader(io.StringIO(export_recommendations(ranked, 1e6).decode("utf-8-sig"))))
        self.assertEqual([row["status"] for row in rows], ["below_threshold", "below_threshold", "incomplete"])
        self.assertEqual(rows[2]["failed_input_rows"], "1")
        self.assertTrue(all(row["rt_weight_files"] == "rt_42.pt" for row in rows))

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
