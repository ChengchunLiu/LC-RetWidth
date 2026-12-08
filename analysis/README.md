# Reproduce the LC-RetWidth analyses

Run these commands from the repository root. The benchmark script requires Python 3.8 or newer and uses the standard library. The functional-group script also requires RDKit. Both scripts write CSV to standard output. By default it reads the released tables from `data/`. To read the original supplement directly, place `--data /path/to/Data_S1.zip` before the subcommand. An extracted Data S1 directory also works.

## Functional-group classification of measured parent structures

In a Python environment with RDKit installed, run:

```sh
python3 analysis/functional_groups.py
python3 analysis/functional_groups.py --view pie
python3 analysis/functional_groups.py --view multiplicity
```

To export the stand-alone Figure 2a pie as SVG, install Matplotlib alongside RDKit and run `python3 analysis/functional_groups.py --view pie --figure Figure_2a.svg`. This uses the same computed sector sizes, colors, order and parent-prevalence labels as the manuscript. The CSV-only commands require no plotting package.

The script tests all 17 predefined queries from `02_dataset/functional_groups.csv`. The default output reproduces the 15 detected groups in Table S4 in decreasing order of parent prevalence. Use `--include-zero` to also report the two unmatched queries (aldehyde and nitro). Each row gives its SMARTS, the number and percentage of the 441 distinct parents, the percentage of the 1,091 compound–group memberships, and the number of accepted peak records belonging to those parents. The code reads `canonical_parent_SMILES` from `02_dataset/measured_parent_register.csv`, parses each structure with `Chem.MolFromSmiles`, compiles each query with `Chem.MolFromSmarts`, and calls `HasSubstructMatch` once per parent and group. Any positive number of occurrences contributes one membership for that group. Different groups can coexist. The 6,659 accepted peak records are linked to their parent in `01_acquisition/accepted_peaks.csv`. The script verifies the reconstructed per-parent flags, group totals and pie denominators against the deposited data before printing the selected view. It was tested with RDKit 2024.03.5 and 2026.03.5.

The pie view shows the ten most frequent groups separately and pools seven classes as **Other groups**. For that sector, 41 memberships determine its area (3.76% of 1,091), and 41 distinct parents determine its printed label (9.3% of 441). The multiplicity view counts how many different groups match each parent. Pass `--data /path/to/Data_S1.zip` or `--data /path/to/extracted/data` to use another copy of the supplement.

## Regression on held-out parent compounds

```sh
python3 analysis/benchmark.py regression
```

The command scores the ten-member prediction ensemble separately for every combination of model, endpoint and partition. It joins each prediction to the observed peak and parent identity, verifies membership of the corresponding partition, and checks the results against the archived full-pool metrics. The evaluation population comprises 44 validation parents with 652 peak records and 44 other test parents with 662 peak records. Each record counts equally. The reported MAE is in seconds, MAPE is in percent, and R² uses the measured mean within the relevant partition. The five model names describe implementations evaluated on this data release.

| Endpoint | Partition | Records | Parents | ColGeoGNN R² | MAE (s) | MAPE (%) |
|---|---|---:|---:|---:|---:|---:|
| RT | Validation | 652 | 44 | 0.8950 | 57.20 | 7.90 |
| RT | Test | 662 | 44 | 0.9049 | 59.57 | 7.19 |
| FWHM | Validation | 652 | 44 | 0.4312 | 0.452 | 10.72 |
| FWHM | Test | 662 | 44 | 0.4584 | 0.457 | 11.13 |

The program averages the ten fit predictions per peak before computing errors and reads the measured labels in minutes. Primary inputs are `01_acquisition/accepted_peaks.csv` and `04_unseen_compounds/full_pool_predictions.csv.gz`. The comparison table is `04_unseen_compounds/full_pool_validation_and_test.csv`.

## Reproduce complete-condition recommendations

```sh
python3 analysis/benchmark.py recommendation-summary
```

This command re-ranks 58 archived runs from 13 different ten-component mixtures using the scores in `SI_condition_recommendation/ten_target_candidates.csv`. A different, independently fitted zero-calibration whole-well ensemble generated these scores using a 59-point gradient input and three training seeds. Each candidate represents a known column, temperature, flow rate and gradient combination. Each mixture has 2–13 eligible candidates, with ten distinct assigned target peaks in each candidate. Within each method, predicted RTs determine elution order. For each adjacent pair the resolution is 1.18 times the absolute difference between apex times divided by the sum of their full widths at half maximum, with times and widths in the same units. The candidate score is the smallest of the nine predicted resolutions. The measured reference score independently uses measured order, RT and FWHM.

The highest predicted score wins. Equal predicted scores are resolved alphabetically by method identifier. Only after selection does the script read the selected condition's measured score. The result is **11 of 13** selections with measured minimum resolution ≥1.5 and **five of 13** with the greatest measured minimum in the eligible set. The expected pass rate of a uniformly chosen candidate is 69.23%, calculated separately per mixture and then averaged. The program checks its selections and reference outcomes against `ten_target_rankings.csv`.

## Inspect a candidate method and the limiting peak pair

```sh
python3 analysis/benchmark.py rank-mixture D2 --gradient G3 --temperature 25 --flow 1.0
```

This query exposes the column comparison at matched flow, temperature and gradient. In well D2, the C18 column (method C03) was ranked above T3 (method C13-2). The measured minimum resolutions were 2.873 and 1.038, respectively. The observed and predicted critical pairs are listed separately; they can contain different compounds. Use `--top 1` to return only the best eligible method under the requested constraints. Leaving the filters empty ranks all complete candidates for that mixture.

The ranking command replays the archived ten-target test experiment. The six-descriptor parent-holdout benchmark above, the separate 33-point calibrated ten-target example, and the four illustrative two-target screens are distinct published analyses. Predictions for arbitrary new structures require an appropriate trained model and preprocessing pipeline.

## Molecular inputs used in each analysis

Figures 3–6 use six whole-analyte descriptors: molecular weight, cLogP, topological polar surface area (TPSA), rotatable-bond count, and hydrogen-bond donor and acceptor counts. The [model directory](../model/) contains the published parent-holdout implementation and weights. Figure 7 uses a separate whole-well reconstruction with five whole-analyte descriptors (exact molecular weight, cLogP, rotatable-bond count, and hydrogen-bond donor and acceptor counts), MACCS fingerprints, and six solvent descriptors at each of 33 gradient time points. Five calibration measurements were supplied per analyte.

The whole-mixture rankings in Tables S31 and S32 use separate uncalibrated, 59-point models. The RT model combines molecular graph features with chromatographic inputs. The FWHM model also uses 210 RDKit descriptors and a 2,048-bit Morgan fingerprint. The recommendation command above scores the deposited predictions from that experiment. The matched 33- and 59-point comparison in Tables S27 and S28 uses the Figure 7 molecular and solvent input scheme.
