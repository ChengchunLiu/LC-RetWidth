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
