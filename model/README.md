# ColGeoGNN for paired peak properties

This directory contains the **uncalibrated six-descriptor, 128-channel ColGeoGNN** used for the parent-compound benchmark. It includes separate RT and FWHM regressors, ten frozen checkpoints per endpoint, the conformer feature cache, training-only scaling and programs for prediction and retraining. Figure 6 and Table S34 report fixed test-set calibration curves and their numerical values from additional support-specific fits. Figure 7 uses a separate three-member, 33-point, whole-well configuration. The repository's data directory provides predictions and calibration assignments for those experiments.

## Run the models

From the repository root with Python 3.11:

~~~bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r model/requirements.txt
python model/predict.py --compound F6488-1482 --method C03-2
python model/predict.py --smiles 'CC(=O)Nc1ccc(O)cc1' --output predictions.csv
~~~

The first prediction command evaluates both endpoints for one of the 441 registered structures under one measured method. Omitting the method evaluates the structure under all 40 method combinations. A supplied SMILES uses the archived conformer if it matches a canonical model structure; otherwise RDKit constructs a new geometry. The output gives molecular structure, method identifier, column, temperature, flow, gradient, RT in minutes and width in minutes and seconds. Results for newly supplied molecules are uncalibrated estimates. Method coverage is limited to this two-column library.

The historical fits used Python 3.11.2, PyTorch 2.5.0 with CUDA 12.4, PyTorch Geometric 2.7.0, NumPy 1.26.4, pandas 2.2.3 and RDKit 2024.03.5. Select the PyTorch installation for the available hardware. The programs default to CPU. The device option accepts cuda:0 for CUDA execution. The requirements file records the original package versions. CPU checkpoint replay was additionally verified with Python 3.12, PyTorch 2.15.0 and PyTorch Geometric 2.8.1.

## Repeat the reference predictions

~~~bash
python model/predict.py --split validation --verify --output validation.csv
python model/predict.py --split test --verify --output test.csv
~~~

These commands run every frozen checkpoint, check its SHA-256, and compare each individual prediction with the archived member on the same record. Predictions are averaged by record before calculating an ensemble score. The seeds option can select one or several members. CPU inference with all 20 checkpoints reproduced the following results:

| Partition | Compounds | Peaks | Endpoint | R² | MAE (s) | MAPE (%) |
|---|---:|---:|---|---:|---:|---:|
| Validation | 44 | 652 | RT | 0.8950 | 57.2043 | 7.9005 |
| Validation | 44 | 652 | FWHM | 0.4312 | 0.4524 | 10.7185 |
| Test | 44 | 662 | RT | 0.9049 | 59.5672 | 7.1939 |
| Test | 44 | 662 | FWHM | 0.4584 | 0.4573 | 11.1258 |

## Fit a member from initialization

~~~bash
python model/train.py --endpoint rt --seed 388 --device cuda:0 --output results/rt388
python model/train.py --endpoint fwhm --seed 388 --device cuda:0 --output results/fwhm388
python model/predict.py --endpoint rt --checkpoint results/rt388/model.pt --split test
~~~

The fit writes a new directory with the best validation checkpoint, per-epoch validation history and fit summary. Use --epochs 1 for an installation check. The program implements the frozen parent-split experiment. Changing the split requires recomputing the molecular and column scaling. Training row identities are checked. Both targets use 5,345 training measurements (353 parents) and 652 validation measurements (44 other parents). Target values are in minutes during fitting. Hardware and software differences can affect floating-point reductions and optimization trajectories. The released checkpoints and per-record predictions provide the reference for numerical reproduction.

The six descriptor inputs, in order, are molecular weight, cLogP, TPSA, rotatable bonds, H-bond donors and H-bond acceptors. The preprocessing JSON gives the training-record medians and interquartile ranges used for imputation and scaling. The model-input tables under data/03_model_inputs supply the raw six-descriptor values and the 74 active method features: 59 gradient values, temperature, flow and 13 standardized column features. The model appends 25 zeros to preserve the trained method encoder's 99 inputs. The 59 gradient features are minute-indexed samples of the water/acetonitrile ratio and include terminal-composition padding beyond the 32-minute run.

The molecular_graphs.npz file stores 441 structures using numeric arrays and offsets. NumPy loads it with allow_pickle=False. The atom–bond graph contains directed bonds and self-loops, nine atom categories, three bond categories and the 3D bond length. The bond–angle graph contains turning angles for consecutive directed bonds. The five optional molecule-level angle channels are fixed at zero in this configuration. For a new structure the graph builder attempts ten RDKit ETKDGv3 conformers (seed 388), uses MMFF optimization where available and then the default retained conformer. The original study reused 372 previously cached geometries and generated 69 additional geometries. The released cache preserves the actual model inputs for both groups.

The two endpoint models have independent five-layer graph encoders and condition bond updates on chromatographic method. The readout combines a pooled molecular-graph embedding, method embedding and molecular descriptor embedding. The RT model minimizes smooth L1 loss. The FWHM model produces positive widths for a point estimate and two auxiliary quantiles (0.1 and 0.9). Evaluation uses the point estimate. The training entry point implements the endpoint-specific validation stopping criteria from the supplemental methods. The original training seeds were 388, 42, 2026, 73, 137, 271, 541, 811, 1237 and 1879.
