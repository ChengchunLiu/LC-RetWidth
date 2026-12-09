"""Run the published RT and FWHM models in the Streamlit process."""

import hashlib
import json
import logging
import sys
from dataclasses import replace
from threading import Lock

from peak_data import DATA, LIVE_SOURCE, ROOT, WEIGHT_MANIFEST, Peak, Result, Signal, WeightSelection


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
        manifest = WEIGHT_MANIFEST.read_bytes()
        digests = json.loads(manifest)
        for target in ("rt", "fwhm"):
            self.members[target] = {}
            for seed in SEEDS:
                path = ROOT / "model" / "weights" / f"{target}_{seed}.pt"
                if hashlib.sha256(path.read_bytes()).hexdigest() != digests[path.name]:
                    raise ValueError(f"Checkpoint checksum mismatch: {path.name}")
                model = ColGeoGNN(target, self.library.state["width_train_median_min"])
                model.load_state_dict(torch.load(path, map_location="cpu", weights_only=True), strict=True)
                self.members[target][path.name] = model.eval()
        self.default_weights = WeightSelection(tuple(self.members["rt"]), tuple(self.members["fwhm"]))
        self.version = "ColGeoGNN / 6 descriptors"
        self.evidence = "model/checkpoint_sha256.json · SHA-256 " + hashlib.sha256(manifest).hexdigest()

    def _selection(self, weights):
        if weights is None:
            return self.default_weights
        ordered = {}
        for target in ("rt", "fwhm"):
            names = getattr(weights, target)
            members = self.members[target]
            if not names or len(names) != len(set(names)) or set(names) - members.keys():
                raise ValueError(f"Invalid {target} weight selection")
            ordered[target] = tuple(name for name in members if name in names)
        return WeightSelection(**ordered)

    def _predict_batch(self, requests, weights):
        table = self.pd.DataFrame({
            "canonical_model_structure": [peak.canonical for _, peak in requests],
            "method": [method for method, _ in requests],
        })
        batches = self.loader(self.library, table)
        endpoints = []
        for target in ("rt", "fwhm"):
            selected = [self.score_member(self.members[target][name], batches, "cpu")
                        for name in getattr(weights, target)]
            endpoints.append(selected[0] if len(selected) == 1 else self.np.mean(selected, axis=0))
        rt, width = endpoints
        return [
            replace(peak, prediction=Signal(float(t), 60 * float(w)))
            if self.np.isfinite([t, w]).all() and t >= 0 and w > 0
            else replace(peak, error="invalid_peak")
            for (_, peak), t, w in zip(requests, rt, width, strict=True)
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
                yield Peak(sample, error="invalid_smiles")
                continue
            if canonical in seen:
                yield Peak(sample, canonical, error="duplicate", duplicate_of=seen[canonical])
                continue
            seen[canonical] = sample.row
            try:
                self.library.prepare_smiles(canonical)
            except (ValueError, RuntimeError, IndexError, OverflowError, KeyError):
                LOGGER.exception("Could not prepare structure on input line %s", sample.row)
                yield Peak(sample, canonical, error="invalid_graph")
            else:
                yield Peak(sample, canonical)

    def _retry_method(self, requests, weights):
        try:
            return self._predict_batch(requests, weights)
        except (ValueError, RuntimeError, IndexError, OverflowError, KeyError):
            LOGGER.exception("Batch prediction failed for %s", requests[0][0])
            scored = []
            for method, peak in requests:
                try:
                    scored.extend(self._predict_batch([(method, peak)], weights))
                except (ValueError, RuntimeError, IndexError, OverflowError, KeyError):
                    LOGGER.exception("Prediction failed for %s on input line %s", method, peak.sample.row)
                    scored.append(replace(peak, error="prediction_failed"))
            return scored

    def _score_methods(self, peaks, methods, weights):
        ready = [peak for peak in peaks if not peak.error]
        if not ready:
            return [tuple(peaks)] * len(methods)
        requests = [(method.code, peak) for method in methods for peak in ready]
        try:
            scored = self._predict_batch(requests, weights)
        except (ValueError, RuntimeError, IndexError, OverflowError, KeyError):
            # Isolate failed methods and rows while keeping successful candidates.
            LOGGER.exception("Prediction batch failed for %s methods", len(methods))
            scored = [peak for method in methods
                      for peak in self._retry_method([(method.code, peak) for peak in ready], weights)]
        lookup = {(method, peak.sample.row): peak for (method, _), peak in zip(requests, scored, strict=True)}
        return [tuple(lookup.get((method.code, peak.sample.row), peak) for peak in peaks) for method in methods]

    def predict(self, samples, method, weights=None):
        return self.predict_many(samples, [method], weights)[0]

    def predict_many(self, samples, methods, weights=None):
        methods = tuple(methods)
        if not methods or len({method.code for method in methods}) != len(methods):
            raise ValueError("Expected at least one method and distinct method IDs")
        weights = self._selection(weights)
        with self.lock:
            try:
                peaks_by_method = self._score_methods(list(self._resolve_rows(samples)), methods, weights)
            finally:
                # Release temporary conformers created for this request.
                for structure in self.library.graphs.keys() - self.archived:
                    self.library.graphs.pop(structure)
                    self.library.descriptors.pop(structure, None)
        return tuple(Result(method, peaks, LIVE_SOURCE, self.version, self.evidence, weights)
                     for method, peaks in zip(methods, peaks_by_method, strict=True))
