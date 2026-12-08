"""Run the published RT and FWHM models in the Streamlit process."""

import hashlib
import json
import logging
import sys
from dataclasses import replace
from threading import Lock

from peak_data import DATA, LIVE_SOURCE, ROOT, Peak, Result, Signal


LOGGER = logging.getLogger(__name__)


class Predictor:
    def __init__(self):
        # The original model scripts use sibling imports from model/.
        model_dir = str(ROOT / "model")
        if model_dir not in sys.path:
            sys.path.insert(0, model_dir)
        import numpy as np
        import pandas as pd
        import torch
        from colgeognn import ColGeoGNN, SEEDS
        from data import Library, loader
        from predict import predictions
        from rdkit import Chem

        torch.set_num_threads(2)
        self.np, self.pd, self.chem = np, pd, Chem
        self.loader, self.score_member = loader, predictions
        self.library = Library(DATA)
        self.archived = frozenset(self.library.graphs)
        self.lock = Lock()
        self.members = {}
        manifest = (ROOT / "model" / "checkpoint_sha256.json").read_bytes()
        digests = json.loads(manifest)
        for target in ("rt", "fwhm"):
            self.members[target] = []
            for seed in SEEDS:
                path = ROOT / "model" / "weights" / f"{target}_{seed}.pt"
                if hashlib.sha256(path.read_bytes()).hexdigest() != digests[path.name]:
                    raise ValueError(f"Checkpoint checksum mismatch: {path.name}")
                model = ColGeoGNN(target, self.library.state["width_train_median_min"])
                model.load_state_dict(torch.load(path, map_location="cpu", weights_only=True), strict=True)
                self.members[target].append(model.eval())
        self.version = f"ColGeoGNN / 6 descriptors / {len(SEEDS)} members per endpoint"
        self.evidence = "model/checkpoint_sha256.json · SHA-256 " + hashlib.sha256(manifest).hexdigest()

    def _predict_batch(self, peaks, method):
        table = self.pd.DataFrame({
            "canonical_model_structure": [peak.canonical for peak in peaks],
            "method": method.code,
        })
        batches = self.loader(self.library, table)
        rt, width = (
            self.np.mean([self.score_member(model, batches, "cpu") for model in self.members[target]], axis=0)
            for target in ("rt", "fwhm")
        )
        return [
            replace(peak, prediction=Signal(float(t), 60 * float(w)))
            if self.np.isfinite([t, w]).all() and t >= 0 and w > 0
            else replace(peak, error="模型返回了无效的保留时间或峰宽。")
            for peak, t, w in zip(peaks, rt, width, strict=True)
        ]

    def _resolve_rows(self, samples):
        params = self.chem.SmilesParserParams()
        params.parseName = False
        seen = {}
        for sample in samples:
            try:
                molecule = self.chem.MolFromSmiles(sample.smiles, params) if sample.smiles else None
                canonical = self.chem.MolToSmiles(molecule, isomericSmiles=True) if molecule else ""
            except (ValueError, RuntimeError):
                canonical = ""
            if not canonical:
                yield Peak(sample, error="无法解析 SMILES。")
                continue
            if canonical in seen:
                yield Peak(sample, canonical, error=f"与第 {seen[canonical]} 行结构重复。")
                continue
            seen[canonical] = sample.row
            try:
                self.library.prepare_smiles(canonical)
            except (ValueError, RuntimeError, IndexError, OverflowError, KeyError):
                LOGGER.exception("Could not prepare structure on input line %s", sample.row)
                yield Peak(sample, canonical, error="无法生成该结构的三维分子图。")
            else:
                yield Peak(sample, canonical)

    def _score_rows(self, peaks, method):
        ready = [peak for peak in peaks if not peak.error]
        if not ready:
            return tuple(peaks)
        try:
            scored = self._predict_batch(ready, method)
        except (ValueError, RuntimeError, IndexError, OverflowError, KeyError):
            # Retry individually so that a model failure identifies the input row.
            LOGGER.exception("Batch prediction failed for %s", method.code)
            scored = []
            for peak in ready:
                try:
                    scored.extend(self._predict_batch([peak], method))
                except (ValueError, RuntimeError, IndexError, OverflowError, KeyError):
                    LOGGER.exception("Prediction failed on input line %s", peak.sample.row)
                    scored.append(replace(peak, error="模型未能完成该结构的预测。"))
        by_row = {peak.sample.row: peak for peak in scored}
        return tuple(by_row.get(peak.sample.row, peak) for peak in peaks)

    def predict(self, samples, method):
        with self.lock:
            try:
                peaks = self._score_rows(list(self._resolve_rows(samples)), method)
            finally:
                # Release temporary conformers created for this request.
                for structure in self.library.graphs.keys() - self.archived:
                    self.library.graphs.pop(structure)
                    self.library.descriptors.pop(structure, None)
        return Result(method, peaks, LIVE_SOURCE, self.version, self.evidence)
