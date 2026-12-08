from __future__ import annotations

import base64
import json
import zlib

from opentrons import protocol_api


requirements = {"robotType": "Flex", "apiLevel": "2.27"}
metadata = {
    "protocolName": "Direct strip pooling POOL-0051-0069-J01",
    "author": "OpenAI Codex",
    "description": "Atomic A-H strip pooling job POOL-0051-0069-J01; plan 1f07068835c792918612682d32969f95b8678e25ca7bd8a9abcaf82f7e5c9bf6",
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
