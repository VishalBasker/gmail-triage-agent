"""Structured JSON-lines logging shared by all agents.

Every log line records which component made a decision, on what input, and
why. This is what makes the multi-agent handoff (Fetch -> Triage -> Draft)
inspectable after the fact instead of a black box.
"""
import json
import os
from datetime import datetime, timezone

LOG_DIR = os.path.join(os.path.dirname(__file__), "..", "logs")

_run_log_path = None


def start_run(run_id=None):
    """Begin a new run log file. Call once per pipeline run."""
    global _run_log_path
    os.makedirs(LOG_DIR, exist_ok=True)
    run_id = run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    _run_log_path = os.path.join(LOG_DIR, f"run_{run_id}.jsonl")
    return _run_log_path


def log_event(agent, stage, input_summary="", output_summary="", reasoning=None):
    global _run_log_path
    if _run_log_path is None:
        start_run()

    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "agent": agent,
        "stage": stage,
        "input_summary": input_summary,
        "output_summary": output_summary,
    }
    if reasoning is not None:
        entry["reasoning"] = reasoning

    with open(_run_log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    return entry


def current_log_path():
    return _run_log_path
