"""Verify the stock-pooling code and experimental crosswalk entirely offline."""
from __future__ import annotations

import csv
import hashlib
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "compound_rearray"))
import protocol_generator


def rows(relative):
    with (ROOT / relative).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def read_json(relative):
    return json.loads((ROOT / relative).read_bytes())


def verify():
    for line in (ROOT / "SHA256SUMS.txt").read_text().splitlines():
        digest, name = line.split("  ", 1)
        if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"Checksum mismatch: {name}")

    events = rows("data/actual_strip_actions.csv")
    transfer = {r["Action_ID"]: r for r in events}
    assert len(events) == len(transfer) == 190
    assert [sum(r["Load_Round"] == str(i) for r in events) for i in range(1, 5)] == [50, 50, 50, 40]
    assert len({(r["Source_Plate"], r["Source_Column"]) for r in events}) == 190
    assert len({r["Source_Plate"] for r in events}) == 19
    assert all(float(r["Volume_Per_Channel_uL"]) == 50 for r in events)
    assert transfer["J01-T001"]["Completion_Evidence"] == "DISPENSE_AND_BLOWOUT_CONFIRMED_BEFORE_DROP_TIP_FAILURE"
    assert sum(r["Completion_Evidence"] == "ACTION_DONE" for r in events) == 189

    mapping = rows("data/final/compound_final_mapping.csv")
    by_source = {(r["Source_Plate"], r["Source_Well"]): r for r in mapping}
    assert len(mapping) == len(by_source) == len({r["Compound_ID"] for r in mapping}) == 1520
    for row in events:
        for letter in "ABCDEFGH":
            m = by_source[(row["Source_Plate"], letter + row["Source_Column"])]
            assert m["Target_Plate"] == row["Target_Plate"]
            assert m["Target_Well"] == letter + row["Target_Column"]
            assert float(m["Transfer_Volume_uL"]) == 50
    pool_sizes = Counter((r["Target_Plate"], r["Target_Well"]) for r in mapping)
    assert len(pool_sizes) == 152 and set(pool_sizes.values()) == {10}
    qc = rows("data/final/pool_qc.csv")
    assert len(qc) == 152
    for num, expected_n, expected_min, affected in [(1, 80, 0.022, 11), (2, 72, 2.990, 0)]:
        group = [r for r in qc if r["Target_Plate"] == f"DIRECTPOOL {num:04d}"]
        assert len(group) == expected_n and min(float(r["Minimum_Gap_Da"]) for r in group) == expected_min
        assert sum(int(r["Conflict_Pair_Count"]) != 0 for r in group) == affected

    idx = read_json("execution/run_index.json")
    ids_seen = {"J01-T001"}
    with tempfile.TemporaryDirectory() as tmp:
        for ri in idx["runs"]:
            path = ROOT / "execution" / ri["protocol"]
            assert hashlib.sha256(path.read_bytes()).hexdigest() == ri["protocol_sha256"]
            job = read_json("execution/jobs/" + path.stem + ".json")
            assert job == protocol_generator.read_embedded_payload(path)["run_plan"]
            assert int(ri["physical_strip_count"]) == sum(r["Load_Round"] == str(ri["load_round"]) for r in events)
            completion = read_json("execution/" + ri["completion_evidence"])
            assert completion["status"] == ri["status"] == "SUCCEEDED"
            assert completion["run_id"] == ri["run_id"]
            for action in job["actions"]:
                aid = action["action_id"]
                assert aid not in ids_seen
                ids_seen.add(aid)
                row = transfer[aid]
                assert row["Source_Slot"] == action["source_slot"]
                assert row["Protocol_Source_Label"] == action["source_plate"]
                for left, right in (("Source_Column", "source_column"), ("Target_Column", "target_column"),
                                    ("Tip_Column", "tip_column"), ("Tiprack_Slot", "tiprack_slot"),
                                    ("Target_Plate", "target_plate")):
                    assert row[left] == str(action[right])
            output = Path(tmp) / path.name
            source, target = protocol_generator._default_labware_paths()
            protocol_generator.generate_protocol(job, output, source_definition_path=source, target_definition_path=target)
            assert output.read_bytes() == path.read_bytes()
    assert ids_seen == set(transfer)
    historical_plan = protocol_generator.read_embedded_payload(ROOT / "historical/j01_initial_interrupted.py.txt")["run_plan"]
    assert historical_plan == read_json("data/j01_preinterruption_plan.json")
    assert historical_plan["actions"][0]["action_id"] == "J01-T001"

    linked = rows("data/lc_acquisition_crosswalk.csv")
    assert len(linked) == len({r["compound_id"] for r in linked}) == 490
    assert len({r["lc_well"] for r in linked}) == 49
    assert sum(int(r["accepted_paired_peaks"]) > 0 for r in linked) == 441
    assert sum(int(r["accepted_paired_peaks"]) for r in linked) == 6659
    for row in linked:
        m = by_source[(row["source_plate"], row["source_well"])]
        assert row["destination_stock_plate"] == m["Target_Plate"] == "DIRECTPOOL 0001"
        assert row["destination_stock_well"] == m["Target_Well"]
        assert row["lc_well"] == m["Target_Well"][0] + str(int(m["Target_Well"][1:]))
        assert row["compound_id"] == m["Compound_ID"]

    # The standalone supplement carries the crosswalk. The full repository additionally
    # allows an independent join to the assay's accepted compounds and actual well labels.
    register = ROOT.parent.parent / "data/02_dataset/measured_parent_register.csv"
    if register.is_file():
        with register.open(encoding="utf-8-sig", newline="") as handle:
            measured = {r["compound"]: (r["well"], int(r["C18_records"]) + int(r["T3_records"]))
                        for r in csv.DictReader(handle)}
        assert measured == {r["compound_id"]: (r["lc_well"], int(r["accepted_paired_peaks"]))
                            for r in linked if int(r["accepted_paired_peaks"])}
    print("PASS: 4 repeatedly regenerated protocols; 190 column transfers; 1,520 source wells;"
          " 152 ten-component stock wells; 49 assay wells; 441 accepted analytes; 6,659 peaks.")


if __name__ == "__main__":
    verify()
