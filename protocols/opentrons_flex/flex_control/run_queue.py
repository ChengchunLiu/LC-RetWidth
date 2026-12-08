from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
import sqlite3
import threading
import time
import webbrowser
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests


API_VERSION = "4"
DEFAULT_HOST = os.environ.get("FLEX_ROBOT_HOST", "127.0.0.1:1")
DEFAULT_SERIAL = os.environ.get("FLEX_EXPECTED_SERIAL", "UNCONFIGURED")
TERMINAL_STATUSES = {"succeeded", "failed", "stopped"}
ACTIVE_STATUSES = {
    "idle", "running", "paused", "blocked-by-open-door", "finishing", "stop-requested"
}


def analyze_action_progress(
    expected_action_ids: list[str], commands: list[dict[str, Any]]
) -> dict[str, Any]:
    """Convert Protocol Engine commands into auditable strip-level progress."""
    progress = {
        action_id: {
            "action_id": action_id,
            "state": "NOT_STARTED",
            "tip_picked_up": False,
            "aspirated": False,
            "source_aspirate_done": False,
            "dispensed": False,
            "target_a_done": False,
            "target_b_done": False,
            "blow_out_completed": False,
            "tip_discarded": False,
            "action_done": False,
            "failed_command": None,
        }
        for action_id in expected_action_ids
    }
    current_action: str | None = None
    stage_by_command = {
        "pickUpTip": ("TIP_PICKED_UP", "tip_picked_up"),
        "aspirate": ("ASPIRATED", "aspirated"),
        "dispense": ("DISPENSED", "dispensed"),
        "blowout": ("BLOW_OUT_COMPLETED", "blow_out_completed"),
        "dropTipInPlace": ("TIP_DISCARDED", "tip_discarded"),
        "unsafe/dropTipInPlace": ("TIP_DISCARDED", "tip_discarded"),
    }
    for command in commands:
        command_type = str(command.get("commandType", ""))
        status = str(command.get("status", ""))
        message = str(command.get("params", {}).get("message", ""))
        if command_type == "comment" and status == "succeeded":
            if message.startswith("ACTION_START:"):
                candidate = message.split(":", 1)[1]
                if candidate in progress:
                    current_action = candidate
                    progress[candidate]["state"] = "STARTED"
                continue
            if message.startswith("ACTION_DONE:"):
                candidate = message.split(":", 1)[1]
                if candidate in progress:
                    progress[candidate]["action_done"] = True
                    progress[candidate]["state"] = "ACTION_DONE"
                if current_action == candidate:
                    current_action = None
                continue
            comment_stages = {
                "ASPIRATE_DONE:": ("SOURCE_ASPIRATE_DONE", "source_aspirate_done"),
                "TARGET_A_DONE:": ("TARGET_A_DONE", "target_a_done"),
                "TARGET_B_DONE:": ("TARGET_B_DONE", "target_b_done"),
            }
            matched_comment = next(
                (
                    (prefix, state, flag)
                    for prefix, (state, flag) in comment_stages.items()
                    if message.startswith(prefix)
                ),
                None,
            )
            if matched_comment is not None:
                prefix, state, flag = matched_comment
                candidate = message.split(":", 1)[1]
                if candidate in progress:
                    progress[candidate][flag] = True
                    progress[candidate]["state"] = state
                continue
        if current_action is None:
            continue
        item = progress[current_action]
        if status == "succeeded" and command_type in stage_by_command:
            state, flag = stage_by_command[command_type]
            item[flag] = True
            item["state"] = state
        elif status == "failed":
            item["failed_command"] = {
                "command_id": command.get("id"),
                "command_type": command_type,
                "error": command.get("error"),
            }

    actions = [progress[action_id] for action_id in expected_action_ids]
    return {
        "expected_action_count": len(actions),
        "not_started_count": sum(item["state"] == "NOT_STARTED" for item in actions),
        "liquid_transfer_completed_count": sum(
            item["blow_out_completed"] for item in actions
        ),
        "action_done_count": sum(item["action_done"] for item in actions),
        "actions": actions,
    }


class QueueSafetyError(RuntimeError):
    pass


class FlexApiError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _base_url(host: str) -> str:
    return host.rstrip("/") if "://" in host else f"http://{host.rstrip('/')}"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


class FlexClient:
    def __init__(self, host: str, *, expected_serial: str = DEFAULT_SERIAL) -> None:
        self.base_url = _base_url(host)
        self.expected_serial = expected_serial
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers.update({"Opentrons-Version": API_VERSION})

    @staticmethod
    def _json(response: requests.Response) -> dict[str, Any]:
        response.raise_for_status()
        value = response.json()
        if not isinstance(value, dict):
            raise FlexApiError(f"Expected JSON object from {response.url}")
        return value

    @staticmethod
    def _data(body: dict[str, Any]) -> Any:
        if "data" not in body:
            raise FlexApiError("Robot response is missing 'data'")
        return body["data"]

    def get(self, path: str, **kwargs: Any) -> dict[str, Any]:
        return self._json(
            self.session.get(self.base_url + path, timeout=(3, 15), **kwargs)
        )

    def post(self, path: str, **kwargs: Any) -> dict[str, Any]:
        response = self.session.post(
            self.base_url + path, timeout=(3, 30), **kwargs
        )
        if response.status_code == 409:
            raise QueueSafetyError(
                "Robot rejected the request because another run is active: "
                + json.dumps(response.json(), ensure_ascii=False)
            )
        return self._json(response)

    def preflight(self) -> dict[str, Any]:
        health = self.get("/health")
        if health.get("robot_model") != "OT-3 Standard":
            raise QueueSafetyError("Configured endpoint is not an Opentrons Flex")
        if health.get("robot_serial") != self.expected_serial:
            raise QueueSafetyError(
                f"Unexpected robot serial {health.get('robot_serial')!r}"
            )
        instruments = self.get("/instruments")
        installed = self._data(instruments)
        if not any(
            item.get("mount") == "right"
            and item.get("instrumentName") == "p1000_multi_flex"
            and item.get("ok") is True
            for item in installed
        ):
            raise QueueSafetyError("Right-mount Flex P1000 8-channel is not ready")
        modules = self.get("/modules")
        connected_modules = self._data(modules)
        ready_modules = [
            item
            for item in connected_modules
            if (
            item.get("moduleType") == "heaterShakerModuleType"
            and item.get("compatibleWithRobot") is True
            and item.get("moduleOffset", {}).get("slot") == "A1"
            )
        ]
        if not ready_modules:
            raise QueueSafetyError("Calibrated Heater-Shaker is not present in A1")
        if ready_modules[0].get("data", {}).get("status") not in ("idle", "holding at target"):
            raise QueueSafetyError("Heater-Shaker reports an abnormal state")
        door = self.get("/robot/door/status")
        if self._data(door).get("status") != "closed":
            raise QueueSafetyError("Flex door must be closed before starting")
        runs = self.get("/runs")
        active = [
            item
            for item in self._data(runs)
            if isinstance(item, dict) and item.get("status") in ACTIVE_STATUSES
        ]
        if active:
            raise QueueSafetyError(
                "Another active run exists; it will not be stopped or deleted"
            )
        deck_configuration = self.get("/deck_configuration")
        d3_fixtures = [
            item
            for item in self._data(deck_configuration).get("cutoutFixtures", [])
            if item.get("cutoutId") == "cutoutD3"
        ]
        if len(d3_fixtures) != 1 or d3_fixtures[0].get("cutoutFixtureId") not in {
            "wasteChuteRightAdapterCovered",
            "wasteChuteRightAdapterNoCover",
        }:
            raise QueueSafetyError("D3 is not configured as the external waste chute")
        return {
            "health": health,
            "instruments": instruments,
            "modules": modules,
            "door": door,
            "runs": runs,
            "deck_configuration": deck_configuration,
        }

    def upload(self, protocol_path: Path) -> tuple[str, str, dict[str, Any]]:
        protocol_bytes = protocol_path.read_bytes()
        upload = self.post(
            "/protocols",
            files={
                "files": (
                    protocol_path.name,
                    protocol_bytes,
                    "text/x-python",
                )
            },
            data={"key": "sha256:" + hashlib.sha256(protocol_bytes).hexdigest()},
        )
        data = self._data(upload)
        summaries = data.get("analysisSummaries")
        if not isinstance(summaries, list) or not summaries:
            raise FlexApiError("Upload response contains no protocol analysis")
        return str(data["id"]), str(summaries[-1]["id"]), upload

    def wait_for_analysis(
        self, protocol_id: str, analysis_id: str, deadline: float, poll_interval: float
    ) -> dict[str, Any]:
        while True:
            body = self.get(f"/protocols/{protocol_id}/analyses/{analysis_id}")
            data = self._data(body)
            if data.get("status") == "completed":
                if data.get("result") != "ok":
                    raise FlexApiError(
                        "Protocol analysis failed: "
                        + json.dumps(data.get("errors", []), ensure_ascii=False)
                    )
                return body
            if time.monotonic() >= deadline:
                raise TimeoutError("Timed out waiting for protocol analysis")
            time.sleep(poll_interval)

    def create_run(self, protocol_id: str) -> tuple[str, dict[str, Any]]:
        created = self.post("/runs", json={"data": {"protocolId": protocol_id}})
        run_id = str(self._data(created)["id"])
        return run_id, created

    def add_labware_offsets(
        self, run_id: str, offsets: list[dict[str, Any]]
    ) -> dict[str, Any]:
        return self.post(
            f"/runs/{run_id}/labware_offsets", json={"data": offsets}
        )

    def play(self, run_id: str) -> dict[str, Any]:
        return self.post(
            f"/runs/{run_id}/actions", json={"data": {"actionType": "play"}}
        )

    def create_and_play(self, protocol_id: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
        run_id, created = self.create_run(protocol_id)
        played = self.play(run_id)
        return run_id, created, played

    def wait_for_run(
        self, run_id: str, deadline: float, poll_interval: float
    ) -> dict[str, Any]:
        while True:
            body = self.get(f"/runs/{run_id}")
            status = self._data(body).get("status")
            if status in TERMINAL_STATUSES:
                return body
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Timed out waiting for run; last status={status!r}")
            time.sleep(poll_interval)

    def commands(self, run_id: str) -> dict[str, Any]:
        return self.get(
            f"/runs/{run_id}/commands", params={"cursor": 0, "pageLength": 10000}
        )


class QueueManager:
    def __init__(
        self,
        queue_csv: Path,
        *,
        database_path: Path,
        archive_root: Path,
        calibration_registry_path: Path | None = None,
        host: str = DEFAULT_HOST,
        expected_serial: str = DEFAULT_SERIAL,
        poll_interval: float = 0.5,
        timeout_seconds: float = 21600,
    ) -> None:
        self.queue_csv = queue_csv.resolve()
        self.root = self.queue_csv.parent
        self.database_path = database_path.resolve()
        self.archive_root = archive_root.resolve()
        self.calibration_registry_path = (
            calibration_registry_path.resolve()
            if calibration_registry_path is not None
            else self.root / "calibration_registry.json"
        )
        self.poll_interval = poll_interval
        self.timeout_seconds = timeout_seconds
        self.client = FlexClient(host, expected_serial=expected_serial)
        self._lock = threading.RLock()
        self._busy = False
        self._reserved_job: str | None = None
        with self.queue_csv.open("r", encoding="utf-8-sig", newline="") as handle:
            self.queue = sorted(
                list(csv.DictReader(handle)), key=lambda row: int(row["Queue_Order"])
            )
        if not self.queue:
            raise ValueError("Queue CSV is empty")
        self._initialize_database()
        self.reconcile()

    def _connect(self) -> sqlite3.Connection:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def _db(self):
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize_database(self) -> None:
        with self._db() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    queue_order INTEGER NOT NULL,
                    plan_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL,
                    protocol_id TEXT,
                    analysis_id TEXT,
                    run_id TEXT,
                    last_completed_action_id TEXT,
                    first_uncertain_action_id TEXT,
                    last_progress_json TEXT,
                    error TEXT,
                    updated_at TEXT NOT NULL
                )
                """
            )
            columns = {
                str(row[1]) for row in connection.execute("PRAGMA table_info(jobs)")
            }
            if "last_progress_json" not in columns:
                connection.execute("ALTER TABLE jobs ADD COLUMN last_progress_json TEXT")
            for row in self.queue:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO jobs
                    (job_id, queue_order, plan_sha256, status, updated_at)
                    VALUES (?, ?, ?, 'PLANNED', ?)
                    """,
                    (
                        row["Job_ID"],
                        int(row["Queue_Order"]),
                        row["Plan_SHA256"],
                        _now(),
                    ),
                )
                stored = connection.execute(
                    "SELECT plan_sha256, queue_order FROM jobs WHERE job_id = ?",
                    (row["Job_ID"],),
                ).fetchone()
                if (
                    stored["plan_sha256"] != row["Plan_SHA256"]
                    or int(stored["queue_order"]) != int(row["Queue_Order"])
                ):
                    raise QueueSafetyError(
                        f"Persisted state does not match queue CSV for {row['Job_ID']}"
                    )

    def _job_state(self, job_id: str) -> sqlite3.Row:
        with self._db() as connection:
            row = connection.execute(
                "SELECT * FROM jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
        if row is None:
            raise QueueSafetyError(f"Unknown job {job_id}")
        return row

    def _update(self, job_id: str, **values: Any) -> None:
        values["updated_at"] = _now()
        assignments = ", ".join(f"{key} = ?" for key in values)
        with self._db() as connection:
            connection.execute(
                f"UPDATE jobs SET {assignments} WHERE job_id = ?",
                [*values.values(), job_id],
            )

    def _queue_row(self, job_id: str) -> dict[str, str]:
        for row in self.queue:
            if row["Job_ID"] == job_id:
                return row
        raise QueueSafetyError(f"Unknown job {job_id}")

    def _next_incomplete(self) -> dict[str, str] | None:
        with self._db() as connection:
            states = {
                row["job_id"]: row["status"]
                for row in connection.execute("SELECT job_id, status FROM jobs")
            }
        return next(
            (row for row in self.queue if states[row["Job_ID"]] != "SUCCEEDED"), None
        )

    def reconcile(self) -> None:
        with self._db() as connection:
            active = list(
                connection.execute(
                    "SELECT * FROM jobs WHERE status IN ('RUNNING', 'MONITORING_LOST') AND run_id IS NOT NULL"
                )
            )
        for state in active:
            try:
                run_body = self.client.get(f"/runs/{state['run_id']}")
            except requests.RequestException:
                continue
            status = FlexClient._data(run_body).get("status")
            if status in TERMINAL_STATUSES:
                self._finalize_terminal(state["job_id"], run_body)

    def snapshot(self) -> dict[str, Any]:
        with self._db() as connection:
            states = [dict(row) for row in connection.execute("SELECT * FROM jobs ORDER BY queue_order")]
        for state in states:
            value = state.get("last_progress_json")
            state["last_progress"] = json.loads(value) if value else None
        next_row = next((row for row in states if row["status"] != "SUCCEEDED"), None)
        busy = bool(self._busy or self._reserved_job)
        if next_row is None:
            return {"status": "ALL_COMPLETED", "jobs": states, "current_job": None, "busy": busy}
        queue_row = self._queue_row(next_row["job_id"])
        if busy:
            overall_status = "BUSY"
        elif next_row["status"] == "FAILED":
            overall_status = "FAILED_REQUIRES_REVIEW"
        elif next_row["status"] == "MONITORING_LOST":
            overall_status = "MONITORING_LOST"
        elif next_row["status"] in ("RUNNING", "ANALYZING", "PREFLIGHT"):
            overall_status = next_row["status"]
        elif queue_row.get("Execution_Gate", "AUTHORIZED") != "AUTHORIZED":
            overall_status = "AWAITING_AUTHORIZATION"
        else:
            overall_status = "AWAITING_CONFIRMATION"
        live_progress = None
        if next_row.get("run_id") and next_row["status"] in (
            "RUNNING",
            "MONITORING_LOST",
        ):
            try:
                commands = FlexClient._data(self.client.commands(next_row["run_id"]))
                live_progress = analyze_action_progress(
                    self._job_action_ids(queue_row), commands
                )
            except (requests.RequestException, FlexApiError) as error:
                live_progress = {"monitoring_error": str(error)}
        return {
            "status": overall_status,
            "jobs": states,
            "current_job": {**queue_row, **next_row},
            "busy": busy,
            "live_progress": live_progress,
        }

    def _job_action_ids(self, queue_row: dict[str, str]) -> list[str]:
        path = self.root / queue_row["Job_JSON"]
        if not path.is_file():
            return []
        job = json.loads(path.read_text(encoding="utf-8-sig"))
        return [action["action_id"] for action in job.get("actions", [])]

    def _calibration_offsets_for_job(
        self, queue_row: dict[str, str], preflight: dict[str, Any]
    ) -> list[dict[str, Any]]:
        if not self.calibration_registry_path.is_file():
            raise QueueSafetyError("Calibration registry is missing")
        registry = json.loads(
            self.calibration_registry_path.read_text(encoding="utf-8-sig")
        )
        offsets = registry.get("labware_offsets")
        if registry.get("status") != "VALID" or not isinstance(offsets, list):
            raise QueueSafetyError("Calibration registry is not VALID")
        if registry.get("robot", {}).get("serial_number") != preflight["health"].get(
            "robot_serial"
        ):
            raise QueueSafetyError("Calibration registry robot serial does not match")
        right_pipettes = [
            item
            for item in FlexClient._data(preflight["instruments"])
            if item.get("mount") == "right"
        ]
        if len(right_pipettes) != 1 or registry.get("pipette", {}).get(
            "serial_number"
        ) != right_pipettes[0].get("serialNumber"):
            raise QueueSafetyError("Calibration registry P1000 serial does not match")
        heater_shakers = [
            item
            for item in FlexClient._data(preflight["modules"])
            if item.get("moduleType") == "heaterShakerModuleType"
            and item.get("moduleOffset", {}).get("slot") == "A1"
        ]
        if len(heater_shakers) != 1 or registry.get("module", {}).get(
            "serial_number"
        ) != heater_shakers[0].get("serialNumber"):
            raise QueueSafetyError("Calibration registry Heater-Shaker serial does not match")

        job_path = self.root / queue_row["Job_JSON"]
        job = json.loads(job_path.read_text(encoding="utf-8-sig"))
        required_labware = job.get("deck", {}).get("required_labware")
        if required_labware is not None:
            if not isinstance(required_labware, list) or not required_labware:
                raise QueueSafetyError("Job required_labware must be a non-empty list")
            selected: list[dict[str, Any]] = []
            for requirement in required_labware:
                expected_uri = requirement.get("definition_uri")
                expected_sequence = requirement.get("location_sequence")
                matches = [
                    offset
                    for offset in offsets
                    if offset.get("definitionUri") == expected_uri
                    and offset.get("locationSequence") == expected_sequence
                ]
                if len(matches) != 1:
                    role = requirement.get("role", "labware")
                    raise QueueSafetyError(
                        "Expected exactly one saved labware offset for "
                        f"{role}: {expected_uri} at {expected_sequence}"
                    )
                match = matches[0]
                selected.append(
                    {
                        "definitionUri": match["definitionUri"],
                        "locationSequence": match["locationSequence"],
                        "vector": match["vector"],
                    }
                )
            return selected

        # Compatibility path for the original direct-pooling schema.
        required_areas = {"heaterShakerV1A1"}
        required_areas.update(
            str(action["source_slot"]) for action in job.get("actions", [])
        )
        required_areas.update(
            str(action["tiprack_slot"]) for action in job.get("actions", [])
        )
        selected: list[dict[str, Any]] = []
        for area in sorted(required_areas):
            matches = [
                offset
                for offset in offsets
                if offset.get("locationSequence")
                and offset["locationSequence"][-1].get("addressableAreaName") == area
            ]
            if len(matches) != 1:
                raise QueueSafetyError(
                    f"Expected exactly one saved labware offset for {area}"
                )
            match = matches[0]
            selected.append(
                {
                    "definitionUri": match["definitionUri"],
                    "locationSequence": match["locationSequence"],
                    "vector": match["vector"],
                }
            )
        return selected

    def _command_progress(
        self, queue_row: dict[str, str], commands_body: dict[str, Any]
    ) -> tuple[str | None, str | None, int]:
        commands = FlexClient._data(commands_body)
        completed = [
            str(command.get("params", {}).get("message", "")).split(":", 1)[1]
            for command in commands
            if command.get("commandType") == "comment"
            and command.get("status") == "succeeded"
            and str(command.get("params", {}).get("message", "")).startswith("ACTION_DONE:")
        ]
        expected = self._job_action_ids(queue_row)
        first_uncertain = next((item for item in expected if item not in completed), None)
        lights = [
            command
            for command in commands
            if command.get("commandType") == "setRailLights"
            and command.get("status") == "succeeded"
        ]
        return (completed[-1] if completed else None, first_uncertain, len(lights))

    def _finalize_terminal(
        self, job_id: str, run_body: dict[str, Any], commands_body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        state = self._job_state(job_id)
        queue_row = self._queue_row(job_id)
        run_id = str(state["run_id"])
        if commands_body is None:
            commands_body = self.client.commands(run_id)
        archive = self.archive_root / run_id
        _write_json(archive / "run.json", run_body)
        _write_json(archive / "commands.json", commands_body)
        lights_body = self.client.get("/robot/lights")
        _write_json(archive / "lights.json", lights_body)
        last_completed, first_uncertain, light_count = self._command_progress(
            queue_row, commands_body
        )
        action_progress = analyze_action_progress(
            self._job_action_ids(queue_row), FlexClient._data(commands_body)
        )
        first_uncertain_progress = next(
            (
                item
                for item in action_progress["actions"]
                if item["action_id"] == first_uncertain
            ),
            None,
        )
        run_data = FlexClient._data(run_body)
        status = run_data.get("status")
        expected_actions_value = queue_row.get("Expected_Actions") or queue_row.get(
            "Expected_Strip_Actions"
        )
        if expected_actions_value is None:
            raise QueueSafetyError("Queue row does not declare Expected_Actions")
        expected_actions = int(expected_actions_value)
        command_data = FlexClient._data(commands_body)
        completed_count = sum(
            command.get("commandType") == "comment"
            and command.get("status") == "succeeded"
            and str(command.get("params", {}).get("message", "")).startswith("ACTION_DONE:")
            for command in command_data
        )
        final_light_on = lights_body.get("on") is True
        if (
            status == "succeeded"
            and completed_count == expected_actions
            and light_count == 6
            and final_light_on
        ):
            final_status = "SUCCEEDED"
            error = None
        else:
            final_status = "FAILED"
            error = json.dumps(
                {
                    "run_status": status,
                    "completed_actions": completed_count,
                    "expected_actions": expected_actions,
                    "successful_light_commands": light_count,
                    "final_light_on": final_light_on,
                    "first_uncertain_progress": first_uncertain_progress,
                    "errors": run_data.get("errors", []),
                },
                ensure_ascii=False,
            )
        self._update(
            job_id,
            status=final_status,
            last_completed_action_id=last_completed,
            first_uncertain_action_id=first_uncertain,
            last_progress_json=json.dumps(action_progress, ensure_ascii=False),
            error=error,
        )
        completion = {
            "job_id": job_id,
            "run_id": run_id,
            "status": final_status,
            "last_completed_action_id": last_completed,
            "first_uncertain_action_id": first_uncertain,
            "first_uncertain_progress": first_uncertain_progress,
            "action_progress": action_progress,
            "final_light_on": final_light_on,
            "completed_at": run_data.get("completedAt") or _now(),
        }
        _write_json(archive / "completion.json", completion)
        self._notify()
        return completion

    @staticmethod
    def _notify() -> None:
        try:
            import winsound

            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        except Exception:
            pass

    def confirm_and_run(self, job_id: str, plan_sha256: str) -> dict[str, Any]:
        with self._lock:
            if self._busy:
                raise QueueSafetyError("Queue controller is already busy")
            if self._reserved_job not in (None, job_id):
                raise QueueSafetyError("Another queue job is already reserved")
            if self._reserved_job == job_id:
                self._reserved_job = None
            state = self._job_state(job_id)
            if state["status"] == "SUCCEEDED":
                raise QueueSafetyError(f"Job {job_id} is already completed")
            if state["status"] != "PLANNED":
                raise QueueSafetyError(
                    f"Job {job_id} cannot start from state {state['status']}"
                )
            next_row = self._next_incomplete()
            if next_row is None or next_row["Job_ID"] != job_id:
                raise QueueSafetyError("Only the next incomplete queue job may start")
            queue_row = self._queue_row(job_id)
            execution_gate = queue_row.get("Execution_Gate", "AUTHORIZED")
            if execution_gate != "AUTHORIZED":
                raise QueueSafetyError(
                    "Queue plan is not authorized for robot execution; "
                    "explicit user approval must be recorded first"
                )
            if plan_sha256 != queue_row["Plan_SHA256"]:
                raise QueueSafetyError("Confirmation uses a stale or incorrect plan hash")
            protocol_path = (self.root / queue_row["Protocol_File"]).resolve()
            if _sha256(protocol_path) != queue_row["Protocol_SHA256"]:
                raise QueueSafetyError("Generated protocol hash differs from run_queue.csv")
            self._busy = True

        try:
            self._update(job_id, status="PREFLIGHT", error=None)
            preflight = self.client.preflight()
            deadline = time.monotonic() + self.timeout_seconds
            protocol_id, analysis_id, upload = self.client.upload(protocol_path)
            self._update(
                job_id,
                status="ANALYZING",
                protocol_id=protocol_id,
                analysis_id=analysis_id,
            )
            analysis = self.client.wait_for_analysis(
                protocol_id, analysis_id, deadline, self.poll_interval
            )
            offsets = self._calibration_offsets_for_job(queue_row, preflight)
            run_id, created = self.client.create_run(protocol_id)
            self._update(job_id, status="APPLYING_OFFSETS", run_id=run_id)
            applied_offsets = self.client.add_labware_offsets(run_id, offsets)
            applied_data = FlexClient._data(applied_offsets)
            if not isinstance(applied_data, list) or len(applied_data) != len(offsets):
                raise QueueSafetyError("Robot did not accept every saved labware offset")
            played = self.client.play(run_id)
            self._update(job_id, status="RUNNING")
            archive = self.archive_root / run_id
            archive.mkdir(parents=True, exist_ok=True)
            shutil.copy2(protocol_path, archive / "protocol.py")
            job_json_path = self.root / queue_row["Job_JSON"]
            if job_json_path.is_file():
                shutil.copy2(job_json_path, archive / "job.json")
            _write_json(archive / "queue_row.json", queue_row)
            for name, value in {
                "health.json": preflight["health"],
                "instruments.json": preflight["instruments"],
                "modules.json": preflight["modules"],
                "door.json": preflight["door"],
                "protocol_upload.json": upload,
                "analysis.json": analysis,
                "run_create.json": created,
                "labware_offsets.json": applied_offsets,
                "play_action.json": played,
            }.items():
                _write_json(archive / name, value)
            run_body = self.client.wait_for_run(
                run_id, deadline, self.poll_interval
            )
            return self._finalize_terminal(job_id, run_body)
        except requests.RequestException as error:
            current = self._job_state(job_id)
            status = "MONITORING_LOST" if current["run_id"] else "FAILED"
            self._update(job_id, status=status, error=str(error))
            raise
        except Exception as error:
            current = self._job_state(job_id)
            if current["status"] != "SUCCEEDED":
                self._update(job_id, status="FAILED", error=str(error))
            raise
        finally:
            with self._lock:
                self._busy = False

    def start_in_background(self, job_id: str, plan_sha256: str) -> None:
        with self._lock:
            if self._busy or self._reserved_job is not None:
                raise QueueSafetyError("Queue controller is already busy")
            self._reserved_job = job_id

        def worker() -> None:
            try:
                self.confirm_and_run(job_id, plan_sha256)
            except Exception:
                with self._lock:
                    if self._reserved_job == job_id:
                        self._reserved_job = None
                self._notify()

        threading.Thread(target=worker, daemon=True, name=f"queue-{job_id}").start()


HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>Flex 液体处理任务队列</title>
<style>body{font-family:system-ui;margin:2rem;max-width:900px}button{font-size:1.1rem;padding:.8rem 1.2rem}pre{background:#f4f4f4;padding:1rem;white-space:pre-wrap}.ok{color:#087f23}.warn{color:#a04b00}label{display:block;margin:.5rem 0}</style></head>
<body><h1>Flex 液体处理任务队列</h1><div id="status"></div><div id="checks"></div><button id="start" disabled>已换板并核对，开始下一任务</button><pre id="detail"></pre>
<script>
let lastStatus=''; const defaultChecks=['板号和位置正确','枪头状态正确','外置垃圾槽状态正确'];
function beep(){const a=new AudioContext(),o=a.createOscillator();o.connect(a.destination);o.start();o.stop(a.currentTime+.35)}
async function refresh(){const s=await (await fetch('/api/state')).json(); document.getElementById('detail').textContent=JSON.stringify(s,null,2); document.getElementById('status').innerHTML='<h2>'+s.status+'</h2>'; const box=document.getElementById('checks'),btn=document.getElementById('start'); box.innerHTML=''; if(s.current_job&&s.status==='AWAITING_CONFIRMATION'){const checks=s.current_job.Operator_Checks?s.current_job.Operator_Checks.split('|'):defaultChecks;checks.forEach(t=>box.insertAdjacentHTML('beforeend',`<label><input type="checkbox" class="c"> ${t}</label>`)); document.querySelectorAll('.c').forEach(x=>x.onchange=()=>btn.disabled=[...document.querySelectorAll('.c')].some(y=>!y.checked)); btn.onclick=async()=>{btn.disabled=true;await fetch('/api/confirm-and-start',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({job_id:s.current_job.Job_ID,plan_sha256:s.current_job.Plan_SHA256})});beep();refresh()};}else btn.disabled=true; if(lastStatus&&lastStatus!==s.status&&(s.status==='AWAITING_CONFIRMATION'||s.status==='ALL_COMPLETED'||s.status==='FAILED_REQUIRES_REVIEW'))beep(); lastStatus=s.status; setTimeout(refresh,1500)} refresh();
</script></body></html>"""


def make_handler(manager: QueueManager) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def _json(self, status: int, value: Any) -> None:
            payload = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:
            if urlparse(self.path).path == "/api/state":
                self._json(200, manager.snapshot())
            elif urlparse(self.path).path == "/":
                payload = HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self) -> None:
            if urlparse(self.path).path != "/api/confirm-and-start":
                self._json(404, {"error": "not found"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                manager.start_in_background(body["job_id"], body["plan_sha256"])
                self._json(202, {"status": "STARTING"})
            except Exception as error:
                self._json(409, {"error": str(error)})

    return Handler


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the local Flex liquid-handling queue dashboard")
    parser.add_argument("--queue", required=True)
    parser.add_argument("--database")
    parser.add_argument("--archive-root")
    parser.add_argument("--calibration-registry")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--expected-serial", default=DEFAULT_SERIAL)
    parser.add_argument("--listen", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--poll-interval", type=float, default=0.5)
    parser.add_argument("--timeout-seconds", type=float, default=21600)
    parser.add_argument("--open-browser", action="store_true")
    args = parser.parse_args()
    queue = Path(args.queue).resolve()
    manager = QueueManager(
        queue,
        database_path=Path(args.database).resolve() if args.database else queue.parent / "queue_state.sqlite3",
        archive_root=Path(args.archive_root).resolve() if args.archive_root else queue.parent / "run_archives",
        calibration_registry_path=(
            Path(args.calibration_registry).resolve()
            if args.calibration_registry
            else queue.parent / "calibration_registry.json"
        ),
        host=args.host,
        expected_serial=args.expected_serial,
        poll_interval=args.poll_interval,
        timeout_seconds=args.timeout_seconds,
    )
    stop_reconciler = threading.Event()

    def reconcile_loop() -> None:
        while not stop_reconciler.wait(max(args.poll_interval, 0.5)):
            try:
                manager.reconcile()
            except Exception:
                # A transient read failure must not mutate state or resubmit a run.
                continue

    reconciler = threading.Thread(
        target=reconcile_loop,
        daemon=True,
        name="queue-event-reconciler",
    )
    reconciler.start()
    server = ThreadingHTTPServer((args.listen, args.port), make_handler(manager))
    print(f"Queue dashboard: http://{args.listen}:{args.port}")
    if args.open_browser:
        webbrowser.open(f"http://{args.listen}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_reconciler.set()
        reconciler.join(timeout=2)
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
