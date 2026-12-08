from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path

import protocol_generator


def build_resume_job(
    original: dict,
    completed_action_ids: list[str],
    *,
    job_json_file: str,
    protocol_file: str,
) -> dict:
    action_ids = [str(action["action_id"]) for action in original["actions"]]
    if completed_action_ids != action_ids[: len(completed_action_ids)]:
        raise ValueError("Completed actions must be an exact contiguous prefix")
    if not completed_action_ids or len(completed_action_ids) == len(action_ids):
        raise ValueError("Resume job must skip some, but not all, actions")
    resumed = copy.deepcopy(original)
    resumed["job_json_file"] = job_json_file
    resumed["protocol_file"] = protocol_file
    resumed["target_change"] = "KEEP_LOADED"
    resumed["resume_context"] = {
        "original_job_id": original["job_id"],
        "completed_action_ids": completed_action_ids,
        "first_action_to_execute": action_ids[len(completed_action_ids)],
        "reason": "Prior run stopped after confirmed liquid transfer completion",
        "do_not_repeat_completed_actions": True,
    }
    resumed["actions"] = resumed["actions"][len(completed_action_ids) :]
    protocol_generator.validate_job(resumed)
    return resumed


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a safe suffix-only resume job")
    parser.add_argument("original_job")
    parser.add_argument("output_job")
    parser.add_argument("output_protocol")
    parser.add_argument("--completed-action", action="append", required=True)
    parser.add_argument("--source-labware-json")
    parser.add_argument("--target-labware-json")
    args = parser.parse_args()

    original_path = Path(args.original_job)
    output_job = Path(args.output_job)
    output_protocol = Path(args.output_protocol)
    original = json.loads(original_path.read_text(encoding="utf-8-sig"))
    root = output_job.parent.parent
    resumed = build_resume_job(
        original,
        args.completed_action,
        job_json_file=output_job.relative_to(root).as_posix(),
        protocol_file=output_protocol.relative_to(root).as_posix(),
    )
    output_job.parent.mkdir(parents=True, exist_ok=True)
    output_job.write_text(
        json.dumps(resumed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    default_source, default_target = protocol_generator._default_labware_paths()
    result = protocol_generator.generate_protocol(
        resumed,
        output_protocol,
        source_definition_path=Path(args.source_labware_json or default_source),
        target_definition_path=Path(args.target_labware_json or default_target),
    )
    result["resume_job_sha256"] = hashlib.sha256(output_job.read_bytes()).hexdigest()
    result["skipped_action_ids"] = args.completed_action
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
