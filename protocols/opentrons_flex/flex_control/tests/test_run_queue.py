from __future__ import annotations

import csv
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


MODULE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MODULE_DIR))
import run_queue  # noqa: E402


class ActionProgressTests(unittest.TestCase):
    def test_dual_aliquot_substeps_are_reported(self):
        action_id = "ALIQUOT-J01-P0001-C02"
        commands = [
            {"commandType": "comment", "status": "succeeded", "params": {"message": f"ACTION_START:{action_id}"}},
            {"commandType": "pickUpTip", "status": "succeeded", "params": {}},
            {"commandType": "comment", "status": "succeeded", "params": {"message": f"ASPIRATE_DONE:{action_id}"}},
            {"commandType": "comment", "status": "succeeded", "params": {"message": f"TARGET_A_DONE:{action_id}"}},
        ]
        result = run_queue.analyze_action_progress([action_id], commands)
        item = result["actions"][0]
        self.assertTrue(item["source_aspirate_done"])
        self.assertTrue(item["target_a_done"])
        self.assertFalse(item["target_b_done"])
        self.assertEqual(item["state"], "TARGET_A_DONE")


class SuccessfulQueueFlexHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    run_create_count = 0

    def log_message(self, format: str, *args: object) -> None:
        pass

    def _send(self, status: int, value: dict[str, object]) -> None:
        payload = json.dumps(value).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _body(self) -> bytes:
        return self.rfile.read(int(self.headers.get("Content-Length", "0")))

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/health":
            self._send(200, {"robot_model": "OT-3 Standard", "robot_serial": "TEST-FLEX"})
        elif path == "/instruments":
            self._send(200, {"data": [{"mount": "right", "instrumentName": "p1000_multi_flex", "serialNumber": "P1000-TEST", "ok": True}]})
        elif path == "/modules":
            self._send(200, {"data": [{"moduleType": "heaterShakerModuleType", "serialNumber": "HS-TEST", "compatibleWithRobot": True, "moduleOffset": {"slot": "A1"}, "data": {"status": "idle", "labwareLatchStatus": "idle_open"}}]})
        elif path == "/deck_configuration":
            self._send(200, {"data": {"cutoutFixtures": [{"cutoutFixtureId": "wasteChuteRightAdapterNoCover", "cutoutId": "cutoutD3"}]}})
        elif path == "/robot/door/status":
            self._send(200, {"data": {"status": "closed", "doorRequiredClosedForProtocol": True}})
        elif path == "/robot/lights":
            self._send(200, {"on": True})
        elif path == "/runs":
            self._send(200, {"data": []})
        elif path == "/protocols/protocol-1/analyses/analysis-1":
            self._send(200, {"data": {"id": "analysis-1", "status": "completed", "result": "ok", "errors": []}})
        elif path == "/runs/run-1":
            self._send(200, {"data": {"id": "run-1", "status": "succeeded", "completedAt": "2026-08-26T12:00:00Z", "errors": []}})
        elif path == "/runs/run-1/commands":
            commands = [
                {"commandType": "comment", "status": "succeeded", "params": {"message": "ACTION_DONE:J01-T001"}},
                *[
                    {"commandType": "setRailLights", "status": "succeeded", "params": {"on": on}}
                    for on in [False, True, False, True, False, True]
                ],
            ]
            self._send(200, {"data": commands, "meta": {"totalLength": len(commands)}})
        else:
            self._send(404, {"detail": self.path})

    def do_POST(self) -> None:
        self._body()
        if self.path == "/protocols":
            self._send(201, {"data": {"id": "protocol-1", "analysisSummaries": [{"id": "analysis-1", "status": "pending"}]}})
        elif self.path == "/runs":
            type(self).run_create_count += 1
            self._send(201, {"data": {"id": "run-1", "status": "idle"}})
        elif self.path == "/runs/run-1/labware_offsets":
            self._send(201, {"data": [{"id": "offset-1"}, {"id": "offset-2"}, {"id": "offset-3"}]})
        elif self.path == "/runs/run-1/actions":
            self._send(201, {"data": {"id": "play-1", "actionType": "play"}})
        else:
            self._send(404, {"detail": self.path})


class AnalysisFailureHandler(SuccessfulQueueFlexHandler):
    run_create_count = 0

    def do_GET(self) -> None:
        if self.path.split("?", 1)[0] == "/protocols/protocol-1/analyses/analysis-1":
            self._send(200, {"data": {"id": "analysis-1", "status": "completed", "result": "not-ok", "errors": [{"detail": "bad protocol"}]}})
        else:
            super().do_GET()


class ActiveRunHandler(SuccessfulQueueFlexHandler):
    protocol_upload_count = 0

    def do_GET(self) -> None:
        if self.path.split("?", 1)[0] == "/runs":
            self._send(200, {"data": [{"id": "other-run", "status": "running"}]})
        else:
            super().do_GET()

    def do_POST(self) -> None:
        if self.path == "/protocols":
            type(self).protocol_upload_count += 1
        super().do_POST()


class FailedRunHandler(SuccessfulQueueFlexHandler):
    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/runs/run-1":
            self._send(200, {"data": {"id": "run-1", "status": "failed", "completedAt": "2026-08-26T12:00:00Z", "errors": [{"detail": "pipette fault"}]}})
        elif path == "/runs/run-1/commands":
            self._send(200, {"data": [{"commandType": "comment", "status": "succeeded", "params": {"message": "ACTION_START:J01-T001"}}], "meta": {"totalLength": 1}})
        else:
            super().do_GET()

@contextmanager
def server_for(handler):
    handler.run_create_count = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        yield f"{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def successful_server():
    return server_for(SuccessfulQueueFlexHandler)


def make_queue(root: Path) -> Path:
    import hashlib

    protocol = root / "job_01.py"
    protocol.write_text("print('protocol')\n", encoding="utf-8")
    (root / "job_01.json").write_text(
        json.dumps(
            {
                "actions": [
                    {
                        "action_id": "J01-T001",
                        "source_slot": "D1",
                        "tiprack_slot": "A2",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    queue_path = root / "run_queue.csv"
    with queue_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "Queue_Order", "Job_ID", "Job_JSON", "Protocol_File",
                "Protocol_SHA256", "Plan_SHA256", "Batch_No", "Load_Round",
                "Target_Plate", "Target_Change", "Source_Plates", "Source_Slots",
                "Tiprack_Slots", "Expected_Strip_Actions",
            ],
        )
        writer.writeheader()
        writer.writerow({
            "Queue_Order": 1,
            "Job_ID": "JOB-1",
            "Job_JSON": "job_01.json",
            "Protocol_File": "job_01.py",
            "Protocol_SHA256": hashlib.sha256(protocol.read_bytes()).hexdigest(),
            "Plan_SHA256": "plan-hash",
            "Batch_No": 1,
            "Load_Round": 1,
            "Target_Plate": "DIRECTPOOL 0001",
            "Target_Change": "LOAD_NEW",
            "Source_Plates": "PLATE 0051",
            "Source_Slots": "D1",
            "Tiprack_Slots": "A2",
            "Expected_Strip_Actions": 1,
        })
    registry = {
        "status": "VALID",
        "robot": {"serial_number": "TEST-FLEX"},
        "pipette": {"serial_number": "P1000-TEST"},
        "module": {"serial_number": "HS-TEST"},
        "labware_offsets": [
            {
                "definitionUri": "custom_beta/nest_96_wellplate_1300ul/1",
                "locationSequence": [{"kind": "onAddressableArea", "addressableAreaName": "heaterShakerV1A1"}],
                "vector": {"x": 0, "y": 0, "z": 0},
            },
            {
                "definitionUri": "custom_beta/greiner_96_wellplate_1000ul/1",
                "locationSequence": [{"kind": "onAddressableArea", "addressableAreaName": "D1"}],
                "vector": {"x": 0, "y": 0, "z": 0},
            },
            {
                "definitionUri": "opentrons/opentrons_flex_96_tiprack_1000ul/1",
                "locationSequence": [{"kind": "onAddressableArea", "addressableAreaName": "A2"}],
                "vector": {"x": 0, "y": 0, "z": 0},
            },
        ],
    }
    (root / "calibration_registry.json").write_text(
        json.dumps(registry), encoding="utf-8"
    )
    return queue_path


class QueueManagerTests(unittest.TestCase):
    def test_schema_v2_selects_offsets_by_uri_and_full_location_sequence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            queue_path = make_queue(root)
            job_path = root / "job_01.json"
            job = json.loads(job_path.read_text(encoding="utf-8"))
            required_sequence = [
                {"kind": "onAddressableArea", "addressableAreaName": "D1"}
            ]
            job["deck"] = {
                "required_labware": [
                    {
                        "role": "target_plate",
                        "definition_uri": "custom_beta/nest_96_wellplate_1300ul/1",
                        "location_sequence": required_sequence,
                    }
                ]
            }
            job_path.write_text(json.dumps(job), encoding="utf-8")
            registry_path = root / "calibration_registry.json"
            registry = json.loads(registry_path.read_text(encoding="utf-8"))
            registry["labware_offsets"].extend(
                [
                    {
                        "definitionUri": "custom_beta/nest_96_wellplate_1300ul/1",
                        "locationSequence": required_sequence,
                        "vector": {"x": 1, "y": 2, "z": 3},
                    },
                    {
                        "definitionUri": "custom_beta/greiner_96_wellplate_1000ul/1",
                        "locationSequence": required_sequence,
                        "vector": {"x": 9, "y": 9, "z": 9},
                    },
                ]
            )
            registry_path.write_text(json.dumps(registry), encoding="utf-8")
            manager = run_queue.QueueManager(
                queue_path,
                database_path=root / "queue.sqlite3",
                archive_root=root / "archives",
            )
            preflight = {
                "health": {"robot_serial": "TEST-FLEX"},
                "instruments": {
                    "data": [{"mount": "right", "serialNumber": "P1000-TEST"}]
                },
                "modules": {
                    "data": [
                        {
                            "moduleType": "heaterShakerModuleType",
                            "serialNumber": "HS-TEST",
                            "moduleOffset": {"slot": "A1"},
                        }
                    ]
                },
            }

            selected = manager._calibration_offsets_for_job(
                manager._queue_row("JOB-1"), preflight
            )

            self.assertEqual(len(selected), 1)
            self.assertEqual(selected[0]["definitionUri"], "custom_beta/nest_96_wellplate_1300ul/1")
            self.assertEqual(selected[0]["vector"], {"x": 1, "y": 2, "z": 3})

    def test_explicit_execution_gate_blocks_before_robot_preflight(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            queue_path = make_queue(root)
            with queue_path.open("r", encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
                headers = list(rows[0]) + ["Execution_Gate"]
            rows[0]["Execution_Gate"] = "REQUIRES_EXPLICIT_USER_APPROVAL"
            with queue_path.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=headers)
                writer.writeheader()
                writer.writerows(rows)
            manager = run_queue.QueueManager(
                queue_path,
                database_path=root / "queue.sqlite3",
                archive_root=root / "archives",
                host="127.0.0.1:1",
            )

            with self.assertRaisesRegex(run_queue.QueueSafetyError, "not authorized"):
                manager.confirm_and_run("JOB-1", "plan-hash")

    def test_action_progress_distinguishes_completed_liquid_transfer_from_done_marker(self):
        commands = [
            {"commandType": "comment", "status": "succeeded", "params": {"message": "ACTION_START:J01-T001"}},
            {"commandType": "pickUpTip", "status": "succeeded"},
            {"commandType": "aspirate", "status": "succeeded"},
            {"commandType": "dispense", "status": "succeeded"},
            {"commandType": "blowout", "status": "succeeded"},
            {
                "id": "failed-drop-move",
                "commandType": "moveToAddressableAreaForDropTip",
                "status": "failed",
                "error": {"errorCode": "2003"},
            },
        ]

        result = run_queue.analyze_action_progress(
            ["J01-T001", "J01-T002"], commands
        )

        self.assertEqual(result["liquid_transfer_completed_count"], 1)
        self.assertEqual(result["action_done_count"], 0)
        self.assertEqual(result["not_started_count"], 1)
        first = result["actions"][0]
        self.assertEqual(first["state"], "BLOW_OUT_COMPLETED")
        self.assertTrue(first["blow_out_completed"])
        self.assertFalse(first["tip_discarded"])
        self.assertFalse(first["action_done"])
        self.assertEqual(first["failed_command"]["command_id"], "failed-drop-move")

    def test_completed_job_is_archived_and_cannot_be_submitted_again_after_restart(self):
        with tempfile.TemporaryDirectory() as directory, successful_server() as host:
            root = Path(directory)
            queue_path = make_queue(root)

            manager = run_queue.QueueManager(
                queue_path,
                database_path=root / "queue.sqlite3",
                archive_root=root / "archives",
                host=host, expected_serial="TEST-FLEX",
                poll_interval=0.01,
                timeout_seconds=5,
            )
            result = manager.confirm_and_run("JOB-1", "plan-hash")

            self.assertEqual(result["status"], "SUCCEEDED")
            self.assertTrue((root / "archives" / "run-1" / "commands.json").is_file())
            self.assertEqual(result["last_completed_action_id"], "J01-T001")
            self.assertEqual(SuccessfulQueueFlexHandler.run_create_count, 1)

            restarted = run_queue.QueueManager(
                queue_path,
                database_path=root / "queue.sqlite3",
                archive_root=root / "archives",
                host=host, expected_serial="TEST-FLEX",
                poll_interval=0.01,
                timeout_seconds=5,
            )
            self.assertEqual(restarted.snapshot()["status"], "ALL_COMPLETED")
            with self.assertRaisesRegex(run_queue.QueueSafetyError, "already completed"):
                restarted.confirm_and_run("JOB-1", "plan-hash")
            self.assertEqual(SuccessfulQueueFlexHandler.run_create_count, 1)

    def test_analysis_failure_never_creates_a_run_and_cannot_be_retried_directly(self):
        with tempfile.TemporaryDirectory() as directory, server_for(AnalysisFailureHandler) as host:
            root = Path(directory)
            manager = run_queue.QueueManager(
                make_queue(root),
                database_path=root / "queue.sqlite3",
                archive_root=root / "archives",
                host=host, expected_serial="TEST-FLEX",
                poll_interval=0.01,
                timeout_seconds=5,
            )
            with self.assertRaisesRegex(run_queue.FlexApiError, "analysis failed"):
                manager.confirm_and_run("JOB-1", "plan-hash")
            self.assertEqual(AnalysisFailureHandler.run_create_count, 0)
            self.assertEqual(manager.snapshot()["status"], "FAILED_REQUIRES_REVIEW")
            with self.assertRaisesRegex(run_queue.QueueSafetyError, "cannot start"):
                manager.confirm_and_run("JOB-1", "plan-hash")

    def test_active_external_run_blocks_upload_without_stopping_it(self):
        ActiveRunHandler.protocol_upload_count = 0
        with tempfile.TemporaryDirectory() as directory, server_for(ActiveRunHandler) as host:
            root = Path(directory)
            manager = run_queue.QueueManager(
                make_queue(root),
                database_path=root / "queue.sqlite3",
                archive_root=root / "archives",
                host=host, expected_serial="TEST-FLEX",
            )
            with self.assertRaisesRegex(run_queue.QueueSafetyError, "Another active run"):
                manager.confirm_and_run("JOB-1", "plan-hash")
            self.assertEqual(ActiveRunHandler.protocol_upload_count, 0)

    def test_failed_run_reports_first_uncertain_action_and_is_not_restarted(self):
        with tempfile.TemporaryDirectory() as directory, server_for(FailedRunHandler) as host:
            root = Path(directory)
            job = {"actions": [{"action_id": "J01-T001"}]}
            (root / "job_01.json").write_text(json.dumps(job), encoding="utf-8")
            manager = run_queue.QueueManager(
                make_queue(root),
                database_path=root / "queue.sqlite3",
                archive_root=root / "archives",
                host=host, expected_serial="TEST-FLEX",
                poll_interval=0.01,
                timeout_seconds=5,
            )
            result = manager.confirm_and_run("JOB-1", "plan-hash")
            self.assertEqual(result["status"], "FAILED")
            self.assertIsNone(result["last_completed_action_id"])
            self.assertEqual(result["first_uncertain_action_id"], "J01-T001")
            self.assertEqual(manager.snapshot()["status"], "FAILED_REQUIRES_REVIEW")
            with self.assertRaisesRegex(run_queue.QueueSafetyError, "cannot start"):
                manager.confirm_and_run("JOB-1", "plan-hash")

    def test_restart_reconciles_a_running_job_without_creating_another_run(self):
        with tempfile.TemporaryDirectory() as directory, successful_server() as host:
            root = Path(directory)
            queue_path = make_queue(root)
            first = run_queue.QueueManager(
                queue_path,
                database_path=root / "queue.sqlite3",
                archive_root=root / "archives",
                host=host, expected_serial="TEST-FLEX",
            )
            del first
            connection = sqlite3.connect(root / "queue.sqlite3")
            try:
                connection.execute(
                    "UPDATE jobs SET status = 'RUNNING', run_id = 'run-1' WHERE job_id = 'JOB-1'"
                )
                connection.commit()
            finally:
                connection.close()

            restarted = run_queue.QueueManager(
                queue_path,
                database_path=root / "queue.sqlite3",
                archive_root=root / "archives",
                host=host, expected_serial="TEST-FLEX",
                poll_interval=0.01,
                timeout_seconds=5,
            )

            self.assertEqual(restarted.snapshot()["status"], "ALL_COMPLETED")
            self.assertEqual(SuccessfulQueueFlexHandler.run_create_count, 0)
            self.assertTrue((root / "archives" / "run-1" / "commands.json").is_file())


if __name__ == "__main__":
    unittest.main()
