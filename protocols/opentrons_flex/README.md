# Opentrons Flex preparation of the 49 LC-RetWidth pools

The 49 ten-component pools analyzed by LC–MS contained 490 standards on one stock plate (DIRECTPOOL 0001). The two jobs that prepared these pools were J01 and J02. The 490-row source-to-pool map identifies each standard, stock well, destination well and LC well. Of these standards, 441 contributed the 6,659 accepted paired retention-time and peak-width measurements.

## Executed protocols

| Job | Physical source plates | Archived completed protocol | Contributions to the 49 LC pools |
| --- | --- | --- | ---: |
| J01 | 0051–0055 | `execution/generated_protocols/job_01_resume_T002.py` | 266 aliquots, including the first confirmed transfer from the interrupted attempt |
| J02 | 0056–0060 | `execution/generated_protocols/job_02.py` | 224 aliquots |

J01-T001 dispensed and completed blowout before a tip-disposal interruption. J01 resumed at T002. The initial attempt is preserved separately in `historical/j01_initial_interrupted.py.txt`. The two completed protocol files and their job specifications retain the executed eight-channel commands, including simultaneous transfers to neighboring rows. The accompanying well-level maps contain only the 49 wells selected for LC–MS. Together, 70 eight-channel actions contributed one or more aliquots to these wells.

The right-mounted Flex eight-channel P1000 transferred 50 µL per channel from a Greiner 96-well 1,000 µL plate to the corresponding row of a NEST 1,300 µL plate, with ten stock aliquots per pool. The destination plate was seated on a latched, inactive Heater-Shaker adapter in A1. Each source column used a fresh column of 1,000 µL tips. Both jobs used Protocol API 2.27.

## Study maps and checks

- `data/lc_acquisition_crosswalk.csv` lists the 490 study members and their accepted LC peak counts.
- `data/actual_strip_actions.csv` records the 70 physical column actions that contributed to the analyzed pools. `Source_Plate` is the plate actually loaded. `Protocol_Source_Label` records the label in the executed file. Three original labels in J01 differed from the physical plates. Use the corrected source plate, source column and row for identity.
- `data/final/compound_final_mapping.csv` records the physical source and destination of each study member, its transfer round and the ion used for planning. `data/final/pool_qc.csv` reports planner ion spacings for the 49 pools. The planner used supplier molecular weights and salt information.
- `data/assay_parent_ions.csv` gives supplier SMILES, neutral parent formulas and calculated monoisotopic [M+H]⁺ for the 490 standards. We selected the RDKit fragment parent, neutralized it, and added the proton mass (1.007276466621 Da) to its exact mass. Across the 2,205 within-well pairs, 11 pairs in ten wells had a gap below 1.000 Da, with a minimum of 0.022 Da. These are the mass spacings reported in the supplemental procedures.
- `execution/run_index.json`, `execution/completion/` and `execution/run_queue_archive.csv` identify the completed jobs. `compound_rearray/` contains planning, recovery, generation and validation code. `labware/` contains the corresponding labware definitions. `flex_control/` contains the queue client and offline tests.

Run the following command from this directory using Python 3.10 or later. The verifier uses the standard library. It regenerates both completed protocols in a temporary directory and checks them byte for byte, verifies the confirmed first transfer, follows each study aliquot to its LC well, and recalculates the within-well mass spacings. Within the repository it also checks each accepted compound against the LC-RetWidth data register.

```sh
python3 verify_archive.py
```

`PROVENANCE.csv` lists the source entry or inputs and the handling of each released file. `SHA256SUMS.txt` lists checksums for the entire package except itself. The original instrument-bundle SHA-256 is `35fe9ce206147ea43bc99ac9a73b275ec15659eadd2ef53acb3af300b1aa908d`. The run records document the instrument configuration and sequence used in this study. Photographs and Video S1 in the repository illustrate the workstation and sample preparation.
