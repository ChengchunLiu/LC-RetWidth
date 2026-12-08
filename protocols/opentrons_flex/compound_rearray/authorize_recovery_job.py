from __future__ import annotations

import argparse
import csv
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import protocol_generator


def write_csv(path: Path, headers: list[str], rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def authorize(output_dir: Path, job_id: str, evidence: str) -> dict[str, str]:
    manifest = json.loads((output_dir / "run_manifest.json").read_text(encoding="utf-8"))
    plan_sha256 = manifest["plan_sha256"]
    queue_path = output_dir / "run_queue.csv"
    with queue_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        headers = list(reader.fieldnames or [])
        rows = list(reader)
    selected = next((row for row in rows if row["Job_ID"] == job_id), None)
    if selected is None:
        raise ValueError(f"Job is absent from queue: {job_id}")
    if selected["Plan_SHA256"] != plan_sha256:
        raise ValueError("Queue and manifest plan hashes differ")
    other_authorized = [
        row
        for row in rows
        if row["Execution_Gate"] == "AUTHORIZED" and row["Job_ID"] != job_id
    ]
    if other_authorized:
        database_path = output_dir / "queue_state.sqlite3"
        if not database_path.is_file():
            raise ValueError("Another job is already authorized and queue state is missing")
        connection = sqlite3.connect(database_path)
        connection.row_factory = sqlite3.Row
        try:
            states = {
                row["job_id"]: row["status"]
                for row in connection.execute("SELECT job_id, status FROM jobs")
            }
        finally:
            connection.close()
        for row in other_authorized:
            if states.get(row["Job_ID"]) != "SUCCEEDED":
                raise ValueError("Another unfinished job is already authorized")
            row["Execution_Gate"] = "CONSUMED"

    job_path = output_dir / selected["Job_JSON"]
    job = json.loads(job_path.read_text(encoding="utf-8"))
    if job["job_id"] != job_id or job["plan_sha256"] != plan_sha256:
        raise ValueError("Job JSON identity or plan hash differs")
    authorized_at = datetime.now(timezone.utc).isoformat()
    job["execution_authorized"] = True
    job["execution_gate"] = "AUTHORIZED"
    job["authorized_at"] = authorized_at
    job["authorization_evidence"] = evidence
    job_path.write_text(
        json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    jobs_path = output_dir / "protocol_jobs.json"
    jobs_doc = json.loads(jobs_path.read_text(encoding="utf-8"))
    for index, queued_job in enumerate(jobs_doc["jobs"]):
        if queued_job["job_id"] == job_id:
            jobs_doc["jobs"][index] = job
            break
    else:
        raise ValueError("Job is absent from protocol_jobs.json")
    jobs_path.write_text(
        json.dumps(jobs_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    source_definition, target_definition = protocol_generator._default_labware_paths()
    protocol_result = protocol_generator.generate_protocol(
        job,
        output_dir / selected["Protocol_File"],
        source_definition_path=source_definition,
        target_definition_path=target_definition,
    )
    selected["Protocol_SHA256"] = protocol_result["protocol_sha256"]
    selected["Execution_Gate"] = "AUTHORIZED"
    write_csv(queue_path, headers, rows)

    authorization = {
        "job_id": job_id,
        "plan_sha256": plan_sha256,
        "protocol_sha256": protocol_result["protocol_sha256"],
        "authorized_at": authorized_at,
        "authorization_evidence": evidence,
        "scope": "THIS_JOB_ONLY",
    }
    authorization_path = output_dir / f"authorization_{job_id}.json"
    authorization_path.write_text(
        json.dumps(authorization, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return authorization


def main() -> None:
    parser = argparse.ArgumentParser(description="Authorize exactly one recovery queue job")
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--evidence", required=True)
    args = parser.parse_args()
    result = authorize(Path(args.output_dir).resolve(), args.job_id, args.evidence)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
