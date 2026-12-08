import sys
import tempfile
import unittest
from pathlib import Path


MODULE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MODULE_DIR))
import protocol_generator  # noqa: E402


class ProtocolGeneratorTests(unittest.TestCase):
    def test_generated_python_round_trips_the_job_and_custom_labware(self):
        job = {
            "schema_version": 1,
            "job_id": "TEST-J01",
            "plan_sha256": "abc123",
            "target_plate": "DIRECTPOOL 0001",
            "parameters": {
                "volume_ul": 50.0,
                "configure_for_volume_ul": 50.0,
                "flow_rate_multiplier": 0.8,
                "aspirate_bottom_z_mm": 1.0,
                "dispense_top_z_mm": -3.0,
                "blow_out_top_z_mm": -2.0,
                "aspirate_flow_ul_s": 10.0,
                "dispense_flow_ul_s": 15.0,
                "blow_out_flow_ul_s": 20.0,
            },
            "actions": [
                {
                    "action_id": "J01-T001",
                    "type": "transfer_strip",
                    "source_plate": "PLATE 0051",
                    "source_slot": "D1",
                    "source_column": "02",
                    "tiprack_slot": "A2",
                    "tip_column": "02",
                    "target_plate": "DIRECTPOOL 0001",
                    "target_column": "07",
                    "volume_ul": 50.0,
                }
            ],
        }
        app_labware = MODULE_DIR.parent / "labware"
        source_definition = app_labware / "greiner_96_wellplate_1000ul.json"
        target_definition = app_labware / "nest_96_wellplate_1300ul.json"

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "job_TEST-J01.py"
            result = protocol_generator.generate_protocol(
                job,
                output,
                source_definition_path=source_definition,
                target_definition_path=target_definition,
            )

            compile(output.read_text(encoding="utf-8"), str(output), "exec")
            generated_source = output.read_text(encoding="utf-8")
            embedded = protocol_generator.read_embedded_payload(output)

        self.assertEqual(embedded["run_plan"], job)
        self.assertEqual(
            embedded["source_labware"]["parameters"]["loadName"],
            "greiner_96_wellplate_1000ul",
        )
        self.assertEqual(
            embedded["target_labware"]["parameters"]["loadName"],
            "nest_96_wellplate_1300ul",
        )
        self.assertEqual(
            embedded["target_labware"]["stackingOffsetWithLabware"][
                "opentrons_96_flat_bottom_adapter"
            ],
            {"x": 0.0, "y": 0.0, "z": 6.7},
        )
        self.assertEqual(result["job_id"], "TEST-J01")
        self.assertEqual(len(result["protocol_sha256"]), 64)
        self.assertIn('def _a_well(column):', generated_source)
        self.assertNotIn('f"A{action[', generated_source)
        self.assertIn("pipette.configure_for_volume(", generated_source)
        self.assertIn("pipette.flow_rate.aspirate *= multiplier", generated_source)
        self.assertIn("protocol.load_waste_chute()", generated_source)
        self.assertNotIn("protocol.load_trash_bin", generated_source)


if __name__ == "__main__":
    unittest.main()
