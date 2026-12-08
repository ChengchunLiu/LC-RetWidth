from __future__ import annotations

import base64
import json
import zlib

from opentrons import protocol_api


requirements = {"robotType": "Flex", "apiLevel": "2.27"}
metadata = {
    "protocolName": "Direct strip pooling RECOVERY-0051-0069-J02",
    "author": "OpenAI Codex",
    "description": "Atomic A-H strip pooling job RECOVERY-0051-0069-J02; plan 8986312f55bff66a17af619957af512cb34462f57f53dbc9051d228e8234942b",
}

EMBEDDED_PAYLOAD_B64 = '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'


def _embedded_payload():
    return json.loads(
        zlib.decompress(base64.b64decode(EMBEDDED_PAYLOAD_B64)).decode("utf-8")
    )


def _a_well(column):
    return f"A{int(column)}"


def run(protocol: protocol_api.ProtocolContext) -> None:
    payload = _embedded_payload()
    plan = payload["run_plan"]
    params = plan["parameters"]

    heater_shaker = protocol.load_module("heaterShakerModuleV1", "A1")
    adapter = heater_shaker.load_adapter('opentrons_96_flat_bottom_adapter')
    target = adapter.load_labware_from_definition(
        payload["target_labware"], label=plan["target_plate"]
    )
    protocol.load_waste_chute()

    source_specs = {}
    tiprack_specs = {}
    for action in plan["actions"]:
        source_specs[action["source_plate"]] = action["source_slot"]
        tiprack_specs[action["tiprack_slot"]] = action["tiprack_slot"]
    sources = {
        plate: protocol.load_labware_from_definition(
            payload["source_labware"], slot, label=plate
        )
        for plate, slot in source_specs.items()
    }
    tipracks = {
        slot: protocol.load_labware(
            'opentrons_flex_96_tiprack_1000ul', slot, label=f"1000 uL tips {slot}"
        )
        for slot in tiprack_specs
    }
    pipette = protocol.load_instrument(
        'flex_8channel_1000', "right", tip_racks=list(tipracks.values())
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
        protocol.comment(f"ACTION_START:{action_id}")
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
        protocol.comment(f"ACTION_DONE:{action_id}")
    heater_shaker.open_labware_latch()

    for _ in range(3):
        protocol.set_rail_lights(False)
        protocol.delay(seconds=0.5)
        protocol.set_rail_lights(True)
        protocol.delay(seconds=0.5)
