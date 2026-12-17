# LC-RetWidth

Code and numerical source data for **Combining automation and machine learning for separating complex mixtures by reversed-phase liquid chromatography**.

Boxuan Zhao<sup>†</sup>, Chengchun Liu<sup>†</sup>, Mingbo Yang<sup>†</sup>, Jipeng Li, Zhiyuan Yan, Jie Shi, Minrui Tsai, Wendi Cai and Fanyang Mo<sup>*</sup>

<sup>†</sup> These authors contributed equally and share first authorship.

<sup>*</sup> Corresponding author. Fanyang Mo ([fmo@pku.edu.cn](mailto:fmo@pku.edu.cn)).

LC-RetWidth contains 6,659 curated reversed-phase LC peak records from 441 compounds across 40 combinations of column, temperature, flow and gradient. Each record pairs an assigned retention time (RT) and full width at half maximum (FWHM) from the same UV peak. Mass detection supported peak assignment. The data package contains curated measurements, not the raw continuous detector acquisitions.

## Online tools for chemists

- [Predict a mixture with PurifyX](https://purifyx.cn/prediction/rplc). Paste your compounds’ SMILES or select compounds from the library. Choose one of the 40 LC methods to see predicted retention times, peak widths and the least-resolved adjacent pair. To compare conditions, repeat the prediction with another method or export the results as CSV.
- [Replay Figure 7 in the LC-RetWidth workbench](https://lc-retwidth-workbench.daring-olive-0898.chatgpt.site). Explore the ten-compound example from the paper. Overlay peak profiles reconstructed from the archived predicted and measured values, then zoom in on peaks 6 and 7 to compare the critical pair.

## Reproduce the reported results

Run these commands from the repository root with Python 3.8 or newer. They require only the standard library.

```sh
python3 analysis/benchmark.py regression
python3 analysis/benchmark.py recommendation-summary
python3 analysis/benchmark.py rank-mixture D2 --gradient G3 --temperature 25 --flow 1.0
```

The regression command recalculates R², MAE and MAPE for five model families on validation (44 distinct parent structures, 652 peaks) and test (44 other parents, 662 peaks). The recommendation command checks the selected condition for each of 13 held-out ten-component mixtures against the measured candidates. A candidate specifies all four method variables. Its score is the minimum of the nine adjacent-pair resolutions after sorting the ten peaks by elution time. Eleven selections met the reference threshold of 1.5 and five attained the best measured score in their respective sets.

With RDKit installed, reproduce the Figure 2a functional-group assignments and the 15 detected groups in Table S4 from the parent SMILES:

```sh
python3 analysis/functional_groups.py
```

The [analysis guide](analysis/README.md) describes the parent counts, pie-sector denominators and how to reproduce the figure's grouped view.

## Repository contents

- [Opentrons Flex stock pooling (Code S1)](protocols/opentrons_flex/) contains the two completed eight-channel protocols used to prepare the analyzed pools, the J01 interruption record, planning and verification code, labware definitions and the source-to-pool map for 490 standards in 49 wells on one plate.
- [Photograph S1](media/opentrons_flex_workstation.jpg) shows the Opentrons Flex workstation used to prepare the pooled samples in Figure 1. [Video S1](media/Video_S1.mp4) shows the workstation moving the pipetting head between deck positions during sample preparation (27.7 s). Code S1 provides the transfer protocols and well assignments.
- `data/` contains the numerical contents of Data S1. Start with `data/README.txt` for study cohorts, units and identifiers and `data/FILE_INDEX.csv` for the file inventory. The files in `data/` can be checked against `data/SHA256SUMS.txt`.
- `analysis/` contains the scoring, ranking and functional-group classification commands. The analysis README explains their inputs and outputs.
- `tools/condition_recommender.html` is a standalone browser interface (Chinese) for screening the archived compound library or replaying three recorded mixture examples. Open the file locally to inspect candidate conditions, the limiting adjacent targets and the predicted peaks. Library screening uses fitted predictions; the independent scores above come from the held-out evaluation.
- `model/` contains the six-descriptor ColGeoGNN implementation and trained endpoint-specific ensemble. Its README describes the runtime and the model inputs.

The parent-level benchmark, condition calibration and whole-well recommendation studies used distinct held-out populations. The 10-compound worked example uses a separately fitted, five-measurement calibration. Use the corresponding source tables when comparing results across these studies.

## License

The LC-RetWidth contributors release all materials in this repository that they have the right to license under the [MIT License](LICENSE). This includes source code and the workbench, experimental measurements and dataset compilations, model weights and molecular feature caches, Opentrons protocols, documentation, photographs, and video. For this grant, “Software” in the license includes all of these materials, in standalone files or embedded in other files.

You may use, modify, redistribute, and sell copies of these materials. Include the copyright and permission notices from `LICENSE` in all copies or substantial portions.

Third-party code, supplier-provided compound records, and third-party labware definitions retain their applicable terms wherever they appear, including within project files.

Parts of `model/atom_features.py` and `model/conformer.py` are adapted from PaddleHelix and retain the [Apache License 2.0](LICENSES/PaddleHelix-Apache-2.0.txt). The upstream file also credits the MIT-licensed pretrain-gnns project. See the [upstream source](https://github.com/PaddlePaddle/PaddleHelix/blob/c059a28aad7bb017885cf8e38cc33fa24e04016f/pahelix/utils/compound_tools.py) and the [pretrain-gnns license](LICENSES/pretrain-gnns-MIT.txt).
