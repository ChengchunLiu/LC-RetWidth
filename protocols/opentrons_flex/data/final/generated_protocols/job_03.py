from __future__ import annotations

import base64
import json
import zlib

from opentrons import protocol_api


requirements = {"robotType": "Flex", "apiLevel": "2.27"}
metadata = {
    "protocolName": "Direct strip pooling MAXGAP-0051-0069-J03",
    "author": "OpenAI Codex",
    "description": "Atomic A-H strip pooling job MAXGAP-0051-0069-J03; plan 35b00c12dc65c11a8def794571ed0a3a57b7ed7ab78d2eb6556f63798629ab61",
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
