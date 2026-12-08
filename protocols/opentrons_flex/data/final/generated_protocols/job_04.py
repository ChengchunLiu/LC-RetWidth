from __future__ import annotations

import base64
import json
import zlib

from opentrons import protocol_api


requirements = {"robotType": "Flex", "apiLevel": "2.27"}
metadata = {
    "protocolName": "Direct strip pooling MAXGAP-0051-0069-J04",
    "author": "OpenAI Codex",
    "description": "Atomic A-H strip pooling job MAXGAP-0051-0069-J04; plan 35b00c12dc65c11a8def794571ed0a3a57b7ed7ab78d2eb6556f63798629ab61",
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
