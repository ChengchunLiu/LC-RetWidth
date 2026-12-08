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
