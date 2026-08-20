"""Orchestrator: three modes.

  1. Fixed pipeline (run_pipeline): Fetch -> Triage -> {Draft, Calendar}.
     Draft and Calendar both run off the triaged email list independently
     of each other (Draft gates on triage["needs_reply"], Calendar gates on
     its own meeting["is_meeting_request"] judgment) — one is not
     downstream of the other. This is the existing, unchanged mode.

  2. Instruction mode (run_instruction_mode): Fetch -> ThreadMatch -> Draft
     (instruction-based, bypassing triage). For a specific, freeform
     instruction like "reply to the KT email saying I need to push it to
     next week" instead of the fixed prompt. See README's "Instruction
     mode" section for how to invoke this live via `claude -p`.

  3. Block mode (run_block_mode): Schedule -> (conflict check) -> create
     hold. For a freeform instruction to hold time on the user's OWN
     calendar, e.g. "block 2 hours tomorrow afternoon for deep work." Never
     adds attendees, never touches any calendar but the user's own, and
     refuses (rather than double-books) on any detected conflict. See
     README's "Block mode" section for the live invocation procedure and
     the non-negotiable checklist covering what Python code cannot itself
     enforce.

Run modes:
  - Offline/mock (`python orchestrator.py --mock`): uses MockGmailClient
    loaded from tests/fixtures/sample_emails.json and MockCalendarClient
    loaded from tests/fixtures/sample_calendar_events.json, plus whatever
    LLM mode config.py resolves to (mock unless a real key + USE_MOCK_LLM=
    false). Fully self-contained, no network access, no MCP, no browser.
    Add --instruction "..." to exercise instruction mode against the same
    fixtures instead of the fixed pipeline.
  - Live: Gmail and Calendar I/O are driven by the enclosing Claude Code
    session, which calls the respective MCP tools directly, feeds results
    into MCPFedGmailClient / MCPFedCalendarClient, runs run_pipeline() or
    run_instruction_mode(), then calls the MCP create-draft tool for each
    pending draft. Calendar proposals and instruction-mode matches are
    never acted on automatically — see agents/calendar_agent.py,
    agents/thread_match_agent.py, and the README for why. See README.
"""
import argparse
import json
from datetime import datetime, timedelta

from agents.calendar_agent import CalendarAgent
from agents.draft_agent import DraftAgent
from agents.fetch_agent import FetchAgent
from agents.scheduler_agent import SchedulerAgent
from agents.thread_match_agent import ThreadMatchAgent
from agents.triage_agent import TriageAgent
from config import USER_EMAIL
from skills.calendar_client import MockCalendarClient
from skills.gmail_client import MockGmailClient
from skills.llm_client import LLMClient
from skills.logger import start_run


def run_pipeline(gmail_client, llm_client, calendar_client, user_email=USER_EMAIL, hours=24):
    log_path = start_run()
    print(f"Logging this run to: {log_path}")

    fetch_agent = FetchAgent(gmail_client)
    triage_agent = TriageAgent(llm_client)
    calendar_agent = CalendarAgent(llm_client, calendar_client)
    draft_agent = DraftAgent(llm_client, gmail_client, user_email)

    emails = fetch_agent.run(hours=hours)
    print(f"Fetched {len(emails)} emails from the last {hours}h")

    triaged = triage_agent.run(emails)
    needs_reply = [e for e in triaged if e["triage"]["needs_reply"]]
    print(f"Triage: {len(needs_reply)}/{len(triaged)} flagged as needing a reply")

    calendared = calendar_agent.run(triaged)
    meeting_proposals = [e for e in calendared if e["meeting"]["is_meeting_request"]]
    print(f"Calendar: {len(meeting_proposals)}/{len(calendared)} detected as meeting requests")

    drafts = draft_agent.run(calendared)
    print(f"Created {len(drafts)} draft(s)")

    return {
        "emails": calendared,
        "drafts": drafts,
        "meeting_proposals": meeting_proposals,
        "log_path": log_path,
    }


def run_instruction_mode(gmail_client, llm_client, instruction, user_email=USER_EMAIL, hours=24 * 7):
    log_path = start_run()
    print(f"Logging this run to: {log_path}")

    fetch_agent = FetchAgent(gmail_client)
    match_agent = ThreadMatchAgent(llm_client)
    draft_agent = DraftAgent(llm_client, gmail_client, user_email)

    candidates = fetch_agent.run(hours=hours)
    print(f"Fetched {len(candidates)} candidate emails from the last {hours}h")

    match = match_agent.run(instruction, candidates)
    print(
        f"Thread match: matched_email_id={match['matched_email_id']} "
        f"is_ambiguous={match['is_ambiguous']} candidates={match['candidate_email_ids']}"
    )

    if match["is_ambiguous"] or not match["matched_email_id"]:
        print("No single confident match — no draft created.")
        return {
            "matched_email": None,
            "draft": None,
            "skipped_duplicate": False,
            "match": match,
            "log_path": log_path,
        }

    matched_email = next(e for e in candidates if e["id"] == match["matched_email_id"])
    draft = draft_agent.draft_with_instruction(matched_email, instruction)

    if draft is None:
        print(f"Skipped: a draft already exists on thread_id={matched_email['thread_id']}")
    else:
        print(f"Draft created for thread_id={matched_email['thread_id']}")

    return {
        "matched_email": matched_email,
        "draft": draft,
        "skipped_duplicate": draft is None,
        "match": match,
        "log_path": log_path,
    }


def run_block_mode(calendar_client, llm_client, instruction):
    log_path = start_run()
    print(f"Logging this run to: {log_path}")

    scheduler_agent = SchedulerAgent(llm_client, calendar_client)
    decision = scheduler_agent.run(instruction)

    print(
        f"Block request: is_valid={decision['is_valid_block_request']} "
        f"ambiguous={decision['ambiguous']} conflicts={len(decision['conflicts'])}"
    )

    has_concrete_slot = (
        decision["is_valid_block_request"]
        and not decision["ambiguous"]
        and decision["proposed_date"]
        and decision["proposed_time"]
    )
    if not has_concrete_slot:
        print("No concrete block request identified — nothing created.")
        return {"hold": None, "decision": decision, "log_path": log_path}

    if decision["conflicts"]:
        print("Requested slot conflicts with an existing event — refusing to create. No hold created.")
        return {"hold": None, "decision": decision, "log_path": log_path}

    start = datetime.fromisoformat(f"{decision['proposed_date']}T{decision['proposed_time']}:00")
    duration_minutes = decision.get("duration_minutes") or 30
    end = start + timedelta(minutes=duration_minutes)
    hold = calendar_client.create_hold(start=start, end=end, title=decision["title"])
    print(f"Hold created: {decision['title']!r} {start} - {end}")

    return {"hold": hold, "decision": decision, "log_path": log_path}


def main():
    parser = argparse.ArgumentParser(description="Gmail multi-agent draft-response workflow")
    parser.add_argument("--mock", action="store_true", help="Run fully offline using fixture emails")
    parser.add_argument(
        "--instruction",
        type=str,
        default=None,
        help="Run instruction mode instead of the fixed pipeline (requires --mock for CLI testing)",
    )
    parser.add_argument(
        "--block",
        type=str,
        default=None,
        help="Run block mode instead of the fixed pipeline (requires --mock for CLI testing)",
    )
    parser.add_argument("--hours", type=int, default=None)
    args = parser.parse_args()

    llm_client = LLMClient()
    hours_kwargs = {} if args.hours is None else {"hours": args.hours}

    if args.mock:
        with open("tests/fixtures/sample_calendar_events.json", encoding="utf-8") as f:
            fixture_events = json.load(f)

        if args.block:
            calendar_client = MockCalendarClient(fixture_events=fixture_events, user_email=USER_EMAIL)
            result = run_block_mode(calendar_client, llm_client, args.block)
        else:
            with open("tests/fixtures/sample_emails.json", encoding="utf-8") as f:
                fixture_messages = json.load(f)
            gmail_client = MockGmailClient(fixture_messages=fixture_messages)

            if args.instruction:
                result = run_instruction_mode(gmail_client, llm_client, args.instruction, **hours_kwargs)
            else:
                calendar_client = MockCalendarClient(fixture_events=fixture_events)
                result = run_pipeline(gmail_client, llm_client, calendar_client, **hours_kwargs)

        print(json.dumps(result, indent=2, default=str))
    else:
        print(
            "Live mode is orchestrated by the Claude Code session (Gmail and "
            "Calendar MCP tools), not by running this script directly. See "
            "README.md for the fixed pipeline, instruction mode, and block "
            "mode invocation procedures."
        )


if __name__ == "__main__":
    main()
