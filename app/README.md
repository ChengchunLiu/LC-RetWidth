# LC-RetWidth Workbench

[简体中文](README.zh-CN.md)

The Streamlit workbench estimates retention time (RT, minutes) and full width at half maximum (FWHM, seconds) for reversed-phase LC. Use it to inspect simulated chromatograms, compare adjacent-peak resolution, rank recorded methods, or replay archived experiments.

## Runtime libraries

| Library | Role in the workbench |
| --- | --- |
| Streamlit (`streamlit`) | Runs the local web app and supplies input controls, session state, result tables, and CSV downloads. |
| Altair (`altair`) | Builds the interactive chromatograms, including line styles, peak tooltips, and time-axis controls. |
| NumPy (`numpy`) | Handles model inputs and outputs and averages predictions across the selected model weights. |
| pandas (`pandas`) | Reads input tables, assembles prediction batches, and prepares data for charts and result tables. |
| PyArrow (`pyarrow`) | Serializes tabular data for Streamlit. |
| RDKit (`rdkit`) | Parses and canonicalizes SMILES, calculates molecular descriptors and conformers, and draws molecular structure previews. |
| Pillow (`pillow`) | Creates and encodes PNG structure previews for display in Streamlit. |
| PyTorch (`torch`) | Loads model weights and runs retention-time and peak-width inference. |
| PyTorch Geometric (`torch-geometric`) | Represents and batches molecular graphs and provides the graph-network components used by the models. |

Streamlit supplies the browser-side Vega, Vega-Lite, and Vega-Embed libraries that display the charts and handle pan and zoom interactions.

## Install and run

With the repository checked out in full, create a Python virtual environment from the repository root. Activate it with `.\.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate` on macOS or Linux. The workbench runs inference on the CPU.

```sh
python -m venv .venv
```

Install the workbench requirements from the repository root. They include the model’s RDKit 2024.03.5, so the six descriptors for new SMILES use the same definitions as in training. They also pin the interface libraries, including a PyArrow version compatible with NumPy 1.26.4. Start the server from `app/` to load its Streamlit configuration. [Workbench requirements](requirements.txt) · [Streamlit configuration](.streamlit/config.toml)

```sh
python -m pip install -r app/requirements.txt
cd app
python -m streamlit run app.py --server.address 127.0.0.1 --server.port 8515
```

On Windows you can run the launcher from the repository root with the active environment. [PowerShell launcher](start.ps1)

```powershell
.\app\start.ps1 -Python (Get-Command python -ErrorAction Stop).Source
```

Open the workbench in your browser. Use the language control beside the title to switch between English and Chinese. Press Ctrl+C in the terminal to stop the server. To use another port, set `--server.port` or `-Port` and open the matching address. [Local workbench](http://127.0.0.1:8515/)

## Custom Mixture Prediction

1. Enter one SMILES per line, with 1–10 compounds. Add an optional name after a space or tab. **Load Example** includes names for acetanilide and toluene. The third line contains benzophenone's SMILES alone.
2. Choose an **LC Method** and expand **Gradient Program** to see its time and solvent B percentage at each step. The selected method applies to every compound in the submission.
3. Under **Model Weight Selection**, choose weights separately for RT and FWHM. Each model has ten published checkpoints and starts with all selected. Use **Select all** or **Clear** to change a group. The app averages the selected checkpoints within each group and requires at least one in both groups.
4. Click **Predict Peaks**. Expand **Result Source** or export a CSV to see the method and checkpoints used for the result. Editing the SMILES, method, or weights clears the previous single-method result. A submission that fails before producing a result also clears the earlier chart, table, and download.

Use **Refresh Structures** below the input to preview RDKit structure drawings in input order. The preview runs independently of the prediction and reports invalid SMILES by line.

The method catalog contains 40 recorded combinations of C18 or T3 column, temperature, flow rate, and gradient. Mobile phase A is water and B is acetonitrile, both with 0.05% formic acid by volume. The app displays the recorded gradient steps and uses the corresponding numerical method vectors for inference. [Method vectors](../data/03_model_inputs/zero_shot_method_vectors.csv) · [Gradient steps](../data/02_dataset/gradient_nodes.csv)

## Method Recommendation

**Method Recommendation** opens **LC Live** by default. The tabs appear as **LC Live**, **Library**, and **Cases**, from left to right.

| Mode | Inputs and results |
| --- | --- |
| **LC Live** | Enter 2–10 SMILES and filter the recorded methods by column, temperature, flow rate, and gradient. Select both sets of weights, then click **Rank Candidate Methods**. The app computes molecular features once per compound and uses the same selected checkpoints across up to 400 compound–method combinations. |
| **Library** | Select 2–10 distinct compound IDs and click **Rank Library Conditions**. The catalog contains full-data-fit predictions for 441 compounds under 40 recorded conditions. |
| **Cases** | Select one of three recorded condition comparisons drawn from two ten-compound mixtures, then click **Replay Recorded Candidates**. Each comparison shows the held-out predictions and the minimum Rs from measured peaks for the same candidate methods. |

**LC Live** ranks candidates by the minimum predicted adjacent-peak resolution. Ties are ordered by method ID. Candidates with missing peaks remain available in the method details and CSV with an empty rank. Display the top 20, the full ranking, or passing methods when available. The highest-ranked method stays visible when all complete candidates fall below the threshold. After changing the input structures, candidate methods or model weights, run the ranking again. A failed submission clears the previous ranking and downloads.

Choose a method to inspect the gradient, peak chart, and individual peaks. Export the full candidate list or the selected method's peak table. **Library** and **Cases** show a peak table, adjacent pairs, and structures for the selected method. [Library predictions and archived cases](assets/library_screening.json)

## Paper Case Replay

**Paper Case Replay** loads the ten compounds measured together in well B3 under method C03-2, with a C18 column at 40 °C, a flow rate of 1.0 mL/min, and gradient G3. The predictions used for Figure 7 came from three model members and five measured calibration records per compound. The replay loads retention times, widths, and measured UV heights from the archived tables. [Peak records](../data/07_ten_target_case/case_peaks.csv) · [Calibration records](../data/07_ten_target_case/case_five_supports.csv)

Choose **Predicted**, **Measured Parameters**, or **Overlay** under **Peak Source**. Predicted and measured peaks are ordered by their own retention times. The **Critical Peak Pair** view follows the predicted pair in the overlay and the measured pair when only measured parameters are shown.

## Read the peak chart and results

- Each trace is a Gaussian reconstruction with its apex at the retention time and its half-height width equal to the FWHM. Predicted peaks have equal height. Reconstructed measured peaks use relative heights derived from the archived UV signal.
- Use the color-matched compound controls to show or hide peaks. In **Full Range** or **Critical Peak Pair**, drag the **Time Axis Span (min)** slider to zoom around the current center, or drag the plot to pan. Switching **Predicted Line** between dashed and solid preserves the time window. Reconstructed measured peaks use the opposite line style.
- Adjacent-peak resolution is `Rs = 1.18 × 60 × (RT₂ − RT₁) / (FWHM₁ + FWHM₂)`, using RT in minutes and FWHM in seconds. The pair with the lowest Rs is the critical pair. A complete mixture passes when that minimum meets the configured threshold, which defaults to 1.5.
- A single compound has no adjacent-pair resolution. If a mixture includes an invalid structure, a duplicate, or a missing prediction, the workbench identifies the affected row and leaves the mixture minimum blank. Successful rows remain available in the chart, table, and CSV.
- Peak CSVs include input and canonical SMILES, peak parameters, resolution, method and gradient settings, and result provenance. Live exports record the actual RT and FWHM checkpoint filenames. Figure 7 replay exports also include measured RT, FWHM, and UV heights. [CSV implementation](peak_data.py)

## Verify the workbench

Run the tests with Python's standard `unittest` module from the repository root.

```sh
python -m unittest discover -s app/tests -v
```

| Check | Expected result |
| --- | --- |
| Figure 7, B3 / C03-2 | Ten peaks. The critical pair is F6448-2090 / F6443-9747, with minimum predicted Rs 2.726793 and minimum measured Rs 3.037677. [Adjacent-pair reference](../data/07_ten_target_case/case_adjacent_pairs.csv) |
| Acetanilide, `CC(=O)Nc1ccccc1`, C03-2, all checkpoints | RT about 7.495 min and FWHM about 3.604 s. |
| Archived D2 comparison at 25 °C, 1.0 mL/min, G3 | C03 ranks above C13-2, with predicted minimum Rs of about 1.104 and 0.189 respectively. [Archived candidate data](../data/SI_condition_recommendation/ten_target_candidates.csv) |

```sh
python model/predict.py --smiles "CC(=O)Nc1ccccc1" --method C03-2
python analysis/benchmark.py rank-mixture D2 --gradient G3 --temperature 25 --flow 1.0
```
