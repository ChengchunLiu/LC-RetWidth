import csv
import io
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from library import export_library_csv, load_library, replay_case, screen_library
from peak_data import LIVE_SOURCE, Peak, Result, Sample, Signal, export_recommendations, rank_candidates


def csv_rows(content):
    return list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))


class RankingExportTest(unittest.TestCase):
    def test_live_ranking_preserves_original_mixture_for_every_candidate(self):
        methods = load_library().by_code
        early = Peak(Sample(5, "", "C1=CC=CC=C1"), prediction=Signal(8.0, 4.0))
        late = Peak(Sample(2, '标准品, "A"', "CC(=O)Nc1ccccc1"), prediction=Signal(10.0, 5.0))
        failed = Peak(early.sample, error="invalid_graph")
        good = Result(methods["C01"], (early, late), LIVE_SOURCE, "test")
        incomplete = Result(methods["C02"], (failed, late), LIVE_SOURCE, "test")
        ranked = rank_candidates([incomplete, good])
        expected = [
            {"input_row": 2, "name": '标准品, "A"', "smiles": "CC(=O)Nc1ccccc1"},
            {"input_row": 5, "name": "", "smiles": "C1=CC=CC=C1"},
        ]
        rows = csv_rows(export_recommendations(ranked, 1.5))
        self.assertEqual([row["method"] for row in rows], ["C01", "C02"])
        self.assertEqual([json.loads(row["mixture_json"]) for row in rows], [expected, expected])
        self.assertEqual(rows[0]["critical_pair_input_rows"], "5 / 2")
        self.assertEqual(rows[1]["status"], "incomplete")
        self.assertEqual(rows[1]["failed_input_rows"], "5")

    def test_archive_csv_has_stable_method_and_gradient_ids_in_both_languages(self):
        archive = load_library()
        datasets = [
            ("deploy", screen_library(archive.examples[0]["ids"][:2], archive.methods, 1.5)),
            ("replay", replay_case(0, 1.5)),
        ]
        for mode, candidates in datasets:
            for lang in ("en", "zh"):
                with self.subTest(mode=mode, lang=lang):
                    rows = csv_rows(export_library_csv(candidates, mode, 1.5, "", lang))
                    expected = [(c.method.code, c.method.gradient) for c in candidates]
                    self.assertEqual([(r["method_id"], r["gradient_id"]) for r in rows], expected)
