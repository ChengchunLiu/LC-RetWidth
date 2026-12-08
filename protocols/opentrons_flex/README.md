# Opentrons Flex ten-component stock-pooling protocols

These files document transfers from PLATE 0051–0069 for the automated sample preparation in Figure 1, Video S1 and the supplemental experimental procedures. The Flex moved an entire source column at a time, preserving row identity (A–H). Each channel transferred 50 µL of DMSO stock. Ten source aliquots formed each nominal 500 µL destination stock. The repository includes four single-file protocols associated with completed runs, an archived interrupted version, labware, job specifications, planning and verification code, and the source-to-destination mapping.

## Connection to LC-RetWidth

The full campaign used 190 source columns on 19 plates, representing 1,520 source wells. They formed 152 ten-component stock wells on two destination plates. DIRECTPOOL 0001 occupied columns 02–11 (80 wells) and DIRECTPOOL 0002 occupied columns 02–10 (72 wells).

The LC acquisition design selected 49 wells on DIRECTPOOL 0001, corresponding to 490 stock members. All 441 analytes in the curated LC-RetWidth parent register match a supplied catalogue ID and destination well on that plate, accounting for all 6,659 accepted paired RT/FWHM measurements. The remaining 49 stock members in the selected wells contributed zero accepted records. See `data/lc_acquisition_crosswalk.csv` for all 490 rows; it includes the stock ID and well, assay well and number of accepted peaks. The stock campaign also prepared other wells. Stock pooling precedes the documented dilution into LC injection vials and the independent Waters LC–PDA–MS acquisition.

## Round history and concentrations

| Round | Source plates | Destination stock plate | Physical transfers | Completed protocol |
|---|---|---|---:|---|
| J01 | 0051–0055 | DIRECTPOOL 0001 | 50 | `execution/generated_protocols/job_01_resume_T002.py` covers transfers 2–50 |
| J02 | 0056–0060 | DIRECTPOOL 0001 | 50 | `execution/generated_protocols/job_02.py` |
| J03 | 0061–0065 | DIRECTPOOL 0002 | 50 | `execution/generated_protocols/job_03.py` |
| J04 | 0066–0069 | DIRECTPOOL 0002 | 40 | `execution/generated_protocols/job_04.py` |

Transfers used an Opentrons Flex right-mounted 1,000 µL eight-channel pipette, 1,000 µL tips, Greiner 96-well 1,000 µL source plates, and NEST 1,300 µL destination plates on a latched Heater-Shaker adapter in slot A1. Heating and shaking were inactive. Each source column used a fresh column of tips. The Protocol API version was 2.27. The job sets the liquid handling profile for 50 µL, aspirates 1 mm above the well bottom, dispenses 3 mm below the top, blows out 2 mm below the top, and applies a 0.8 flow multiplier with no air gap. All volumes given here are nominal programmed transfers.

The initial J01 attempt delivered the first physical transfer, including dispense and blowout, before a tip-disposal collision. Its sole delivered transfer is `J01-T001`. J01 resumed at `J01-T002` with the external waste chute. The four completed protocols collectively contain 189 transfer records; counting the initial confirmed transfer gives 190. In J01 three source-plate identifiers in the original plan did not match the plates physically loaded in B1, D2 and C2. Reconstruct J01 compound identity from physical source slot/column in `data/actual_strip_actions.csv` and `data/final/compound_final_mapping.csv`. `historical/j01_initial_interrupted.py.txt` preserves the interrupted source for provenance only. Do not use it as a fresh run or execute a completed action twice.

The mass-spacing QC used predicted target ions during planning. At a 1.000 Da criterion the first destination plate retained 11 wells with a conflict; its smallest planned ion gap was 0.022 Da. The second destination plate contained no conflict at its 2.990 Da optimized gap. The mass-spacing quantities describe the stock plan and differ from the assay's chromatographic resolution and analytical [M+H]⁺ field.

## Offline verification and reproduction

From this directory, run `python3 verify_archive.py` with Python 3.10 or later. The verifier needs only the Python standard library. It verifies file integrity, inspects the embedded protocols without importing Opentrons, joins the observed transfer actions to the physical maps, checks the assay crosswalk, and regenerates all four archived completed protocols in a temporary directory. The regenerated files must match the originals byte for byte. When this directory is inside the full LC-RetWidth repository, the verifier also checks the crosswalk against `../../data/02_dataset/measured_parent_register.csv`. This verification does not contact or operate a robot.

To regenerate one protocol explicitly:

~~~sh
python3 compound_rearray/protocol_generator.py execution/jobs/job_03.json /tmp/lc_retwidth_job_03.py
~~~

For the optional planning, independent QC and queue tests, install the archived dependency versions in an isolated Python environment. The scripts and tests were checked with Python 3.12.

~~~sh
python -m pip install -r compound_rearray/requirements.txt -r flex_control/requirements.txt
python -m unittest discover -s compound_rearray/tests -p 'test_*.py'
python -m unittest discover -s flex_control/tests -p 'test_*.py'
~~~

`compound_rearray/validate_child2_maxgap.py` revalidates the independent planning output. It writes `independent_validation.json` into its argument directory; pass a scratch copy of `data/final/` to retain the archived bytes. The queue tests use local mock services. The included power-shell workbook converter optionally calls Node.js and `@oai/artifact-tool`; `data/normalized_0051_0069.json` is the supplied input for direct use by the Python planner, without the workbook converter.

## Files and provenance

- `execution/generated_protocols/` and `execution/jobs/`: bytes of the historical completed protocols and job specifications. `execution/run_queue_archive.csv`, `execution/run_index.json` and `execution/completion/` document the four completed runs. Original status flags and timestamps refer exclusively to that campaign.
- `compound_rearray/`: original planning, recovery, protocol generation, independent checks, and tests. Portability edits make the full campaign input and archived labware usable without reproducing an old Windows directory. The optimizer accepts the original 70-plate input or the complete 19-plate subset in this package, checking for all eight rows and the ten loaded columns per source plate.
- `labware/`: source and destination definitions, including the heater-shaker stacking variant embedded in the completed protocols. The third-party names and definitions are preserved.
- `data/final/`: stock register, strip assignment, QC, and the pre-authorization snapshot for J03/J04. The snapshot's two protocol files differ from the later authorized copies under `execution/`. The map labels J03/J04 as planned; `execution/completion/` records their subsequent historical completion.
- `data/actual_strip_actions.csv`, `history/job02_recovery/actual_job01_transfer_ledger.csv`, and `data/j01_preinterruption_plan.json`: actual physical strip actions, the J01 label reconciliation and the reconstructed original planning input used by the recovery tests.
- `flex_control/`: queue/client source and tests. Local instrument addresses and serial numbers were removed from defaults and fixtures. Explicit instrument configuration and serial matching are retained for the optional controller. A deployment needs its own instrument configuration and calibration.
- `PROVENANCE.csv`: path-level crosswalk to the author-supplied archive, the original entry SHA-256 where applicable, release SHA-256, and the nature of translations or portability edits. The supplied ZIP (`Opentrons_Flex_10in1_Plate0051-0069.zip`) has SHA-256 `35fe9ce206147ea43bc99ac9a73b275ec15659eadd2ef53acb3af300b1aa908d`. `SHA256SUMS.txt` covers every release file except the checksum file itself.

The standalone package retains original executable files and relevant scientific records. Raw machine telemetry, serial numbers, offsets, internal queue database, redundant copies of identical runs, and office-format copies of tabulated data were excluded. Any historical approval text within an original job applies to that recorded run.
