from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import json
import zlib
from pathlib import Path
from typing import Any


PAYLOAD_NAME = "EMBEDDED_PAYLOAD_B64"
SOURCE_LOAD_NAME = "greiner_96_wellplate_1000ul"
TARGET_LOAD_NAME = "nest_96_wellplate_1300ul"
TIPRACK_LOAD_NAME = "opentrons_flex_96_tiprack_1000ul"
PIPETTE_LOAD_NAME = "flex_8channel_1000"
P1000_T1000_DEFAULT_FLOW_UL_S = 716.0
SOURCE_SLOTS = ("D1", "C1", "B1", "D2", "C2")
TIPRACK_SLOTS = ("A2", "A3", "B2", "B3", "C3")
VALID_COLUMNS = tuple(f"{number:02d}" for number in range(2, 12))
HEATER_SHAKER_ADAPTER_LOAD_NAME = "opentrons_96_flat_bottom_adapter"
HEATER_SHAKER_ADAPTER_STACK_Z_MM = 6.7


def _read_definition(path: Path, expected_load_name: str) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    actual = value.get("parameters", {}).get("loadName")
    if actual != expected_load_name:
        raise ValueError(
            f"Labware definition {path} has loadName {actual!r}; "
            f"expected {expected_load_name!r}"
        )
    if len(value.get("wells", {})) != 96:
        raise ValueError(f"Labware definition {path} does not contain 96 wells")
    return value


def _prepare_target_definition(path: Path) -> dict[str, Any]:
    """Make the custom NEST plate explicitly stackable on the HS adapter.

    Opentrons' custom labware creator omits ``stackingOffsetWithLabware``.
    Protocol Engine consequently rejects an otherwise SBS-compatible plate when
    it is loaded on the 96-well flat-bottom Heater-Shaker adapter.  The adapter
    seat height is the same 6.7 mm used by Opentrons' bundled NEST 96-well
    plate definition.  Add it only to the copy embedded in the generated
    protocol; do not mutate the user's installed custom definition.
    """
    value = _read_definition(path, TARGET_LOAD_NAME)
    offsets = value.setdefault("stackingOffsetWithLabware", {})
    offsets.setdefault(
        HEATER_SHAKER_ADAPTER_LOAD_NAME,
        {"x": 0.0, "y": 0.0, "z": HEATER_SHAKER_ADAPTER_STACK_Z_MM},
    )
    return value


def validate_job(job: dict[str, Any]) -> None:
    required = {"schema_version", "job_id", "plan_sha256", "target_plate", "parameters", "actions"}
    missing = sorted(required - set(job))
    if missing:
        raise ValueError(f"Job is missing required fields: {missing}")
    if job["schema_version"] != 1:
        raise ValueError("Only job schema_version 1 is supported")
    actions = job["actions"]
    if not isinstance(actions, list) or not actions:
        raise ValueError("Job actions must be a non-empty list")
    multiplier = job["parameters"].get("flow_rate_multiplier")
    if multiplier is not None and not 0 < float(multiplier) <= 3:
        raise ValueError("flow_rate_multiplier must be greater than 0 and at most 3")
    action_ids: set[str] = set()
    source_strips: set[tuple[str, str]] = set()
    tips: set[tuple[str, str]] = set()
    source_layout: dict[str, tuple[str, str]] = {}
    for action in actions:
        if action.get("type") != "transfer_strip":
            raise ValueError(f"Unsupported action type: {action.get('type')!r}")
        action_id = str(action.get("action_id", ""))
        if not action_id or action_id in action_ids:
            raise ValueError(f"Action IDs must be present and unique: {action_id!r}")
        action_ids.add(action_id)
        source_column = str(action.get("source_column", "")).zfill(2)
        target_column = str(action.get("target_column", "")).zfill(2)
        tip_column = str(action.get("tip_column", "")).zfill(2)
        if source_column not in VALID_COLUMNS or target_column not in VALID_COLUMNS:
            raise ValueError(f"Invalid source/target column in action {action_id}")
        if tip_column not in tuple(f"{number:02d}" for number in range(1, 13)):
            raise ValueError(f"Invalid tip column in action {action_id}")
        source_slot = action.get("source_slot")
        tiprack_slot = action.get("tiprack_slot")
        if source_slot not in SOURCE_SLOTS or tiprack_slot not in TIPRACK_SLOTS:
            raise ValueError(f"Invalid deck slot in action {action_id}")
        if action.get("target_plate") != job["target_plate"]:
            raise ValueError(f"Action {action_id} targets the wrong child plate")
        volume = float(action.get("volume_ul", job["parameters"].get("volume_ul", 0)))
        if not 5 <= volume <= 1000:
            raise ValueError(f"Action {action_id} volume is outside P1000 range")
        source_key = (str(action["source_plate"]), source_column)
        tip_key = (str(tiprack_slot), tip_column)
        if source_key in source_strips:
            raise ValueError(f"Source strip appears twice: {source_key}")
        if tip_key in tips:
            raise ValueError(f"Tip column appears twice: {tip_key}")
        source_strips.add(source_key)
        tips.add(tip_key)
        layout = (str(source_slot), str(tiprack_slot))
        previous = source_layout.setdefault(str(action["source_plate"]), layout)
        if previous != layout:
            raise ValueError(f"Source plate uses inconsistent slots: {action['source_plate']}")


def _encode_payload(payload: dict[str, Any]) -> str:
    raw = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return base64.b64encode(zlib.compress(raw, level=9)).decode("ascii")


def _decode_payload(encoded: str) -> dict[str, Any]:
    return json.loads(zlib.decompress(base64.b64decode(encoded)).decode("utf-8"))


def read_embedded_payload(protocol_path: Path) -> dict[str, Any]:
    tree = ast.parse(protocol_path.read_text(encoding="utf-8"), filename=str(protocol_path))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == PAYLOAD_NAME
            for target in node.targets
        ):
            value = ast.literal_eval(node.value)
            if not isinstance(value, str):
                break
            return _decode_payload(value)
    raise ValueError(f"Generated protocol does not contain {PAYLOAD_NAME}")


def _render_protocol(encoded_payload: str, job: dict[str, Any]) -> str:
    job_id = str(job["job_id"])
    description = f"Atomic A-H strip pooling job {job_id}; plan {job['plan_sha256']}"
    return f'''from __future__ import annotations

import base64
import json
import zlib

from opentrons import protocol_api


requirements = {{"robotType": "Flex", "apiLevel": "2.27"}}
metadata = {{
    "protocolName": {json.dumps("Direct strip pooling " + job_id)},
    "author": "OpenAI Codex",
    "description": {json.dumps(description)},
}}

{PAYLOAD_NAME} = {encoded_payload!r}


def _embedded_payload():
    return json.loads(
        zlib.decompress(base64.b64decode({PAYLOAD_NAME})).decode("utf-8")
    )


def _a_well(column):
    return f"A{{int(column)}}"


def run(protocol: protocol_api.ProtocolContext) -> None:
    payload = _embedded_payload()
    plan = payload["run_plan"]
    params = plan["parameters"]

    heater_shaker = protocol.load_module("heaterShakerModuleV1", "A1")
    adapter = heater_shaker.load_adapter({HEATER_SHAKER_ADAPTER_LOAD_NAME!r})
    target = adapter.load_labware_from_definition(
        payload["target_labware"], label=plan["target_plate"]
    )
    protocol.load_waste_chute()

    source_specs = {{}}
    tiprack_specs = {{}}
    for action in plan["actions"]:
        source_specs[action["source_plate"]] = action["source_slot"]
        tiprack_specs[action["tiprack_slot"]] = action["tiprack_slot"]
    sources = {{
        plate: protocol.load_labware_from_definition(
            payload["source_labware"], slot, label=plate
        )
        for plate, slot in source_specs.items()
    }}
    tipracks = {{
        slot: protocol.load_labware(
            {TIPRACK_LOAD_NAME!r}, slot, label=f"1000 uL tips {{slot}}"
        )
        for slot in tiprack_specs
    }}
    pipette = protocol.load_instrument(
        {PIPETTE_LOAD_NAME!r}, "right", tip_racks=list(tipracks.values())
    )
    pipette.configure_for_volume(
        float(params.get("configure_for_volume_ul", params["volume_ul"]))
    )
    flow_rate_multiplier = params.get("flow_rate_multiplier")
    if flow_rate_multiplier is not None:
        multiplier = float(flow_rate_multiplier)
        pipette.flow_rate.aspirate *= multiplier
        pipette.flow_rate.dispense *= multiplier
        pipette.flow_rate.blow_out *= multiplier
    else:
        pipette.flow_rate.aspirate = float(params["aspirate_flow_ul_s"])
        pipette.flow_rate.dispense = float(params["dispense_flow_ul_s"])
        pipette.flow_rate.blow_out = float(params["blow_out_flow_ul_s"])

    heater_shaker.close_labware_latch()
    for action in plan["actions"]:
        action_id = action["action_id"]
        protocol.comment(f"ACTION_START:{{action_id}}")
        pipette.pick_up_tip(
            tipracks[action["tiprack_slot"]][_a_well(action["tip_column"])]
        )
        volume = float(action.get("volume_ul", params["volume_ul"]))
        source = sources[action["source_plate"]][_a_well(action["source_column"])]
        destination = target[_a_well(action["target_column"])]
        pipette.aspirate(
            volume, source.bottom(z=float(params["aspirate_bottom_z_mm"]))
        )
        pipette.dispense(
            volume, destination.top(z=float(params["dispense_top_z_mm"]))
        )
        pipette.blow_out(
            destination.top(z=float(params["blow_out_top_z_mm"]))
        )
        pipette.drop_tip()
        protocol.comment(f"ACTION_DONE:{{action_id}}")
    heater_shaker.open_labware_latch()

    for _ in range(3):
        protocol.set_rail_lights(False)
        protocol.delay(seconds=0.5)
        protocol.set_rail_lights(True)
        protocol.delay(seconds=0.5)
'''


def generate_protocol(
    job: dict[str, Any],
    output_path: Path,
    *,
    source_definition_path: Path,
    target_definition_path: Path,
) -> dict[str, Any]:
    validate_job(job)
    payload = {
        "run_plan": job,
        "source_labware": _read_definition(source_definition_path, SOURCE_LOAD_NAME),
        "target_labware": _prepare_target_definition(target_definition_path),
    }
    source = _render_protocol(_encode_payload(payload), job)
    compile(source, str(output_path), "exec")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(source, encoding="utf-8", newline="\n")
    protocol_sha256 = hashlib.sha256(output_path.read_bytes()).hexdigest()
    return {
        "job_id": job["job_id"],
        "protocol_path": str(output_path.resolve()),
        "protocol_sha256": protocol_sha256,
    }


def _default_labware_paths() -> tuple[Path, Path]:
    root = Path(__file__).resolve().parents[1] / "labware"
    return (
        root / "greiner_96_wellplate_1000ul.json",
        root / "nest_96_wellplate_1300ul.json",
    )


def main() -> int:
    default_source, default_target = _default_labware_paths()
    parser = argparse.ArgumentParser(description="Generate a self-contained Flex protocol")
    parser.add_argument("job_json")
    parser.add_argument("output_python")
    parser.add_argument("--source-labware-json", default=str(default_source))
    parser.add_argument("--target-labware-json", default=str(default_target))
    args = parser.parse_args()
    job = json.loads(Path(args.job_json).read_text(encoding="utf-8-sig"))
    result = generate_protocol(
        job,
        Path(args.output_python),
        source_definition_path=Path(args.source_labware_json),
        target_definition_path=Path(args.target_labware_json),
    )
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
