import json
import os

from orchestrator import run_block_mode, run_instruction_mode, run_pipeline
from skills.calendar_client import MockCalendarClient
from skills.gmail_client import MockGmailClient
from skills.llm_client import LLMClient

FIXTURE_PATH = os.path.join(os.path.dirname(__file__), "fixtures", "sample_emails.json")
CALENDAR_FIXTURE_PATH = os.path.join(os.path.dirname(__file__), "fixtures", "sample_calendar_events.json")


class ScriptedLLMClient:
    """Returns a fixed thread_match_json payload for matching calls, and a
    plain drafted-text string for anything else (i.e. DraftAgent's
    draft_text calls) -- lets tests script ThreadMatchAgent's verdict
    precisely without depending on the generic mock's canned id.
    """

    def __init__(self, match_payload):
        self.match_payload = match_payload

    def call_claude_api(self, **kwargs):
        if kwargs.get("response_format") == "thread_match_json":
            return json.dumps(self.match_payload)
        return "Drafted reply text based on the given instruction."


def test_full_pipeline_runs_end_to_end_with_mocks():
    with open(FIXTURE_PATH, encoding="utf-8") as f:
        fixture_messages = json.load(f)
    with open(CALENDAR_FIXTURE_PATH, encoding="utf-8") as f:
        fixture_events = json.load(f)

    gmail_client = MockGmailClient(fixture_messages=fixture_messages)
    calendar_client = MockCalendarClient(fixture_events=fixture_events)
    llm_client = LLMClient(use_mock=True)

    result = run_pipeline(gmail_client, llm_client, calendar_client, user_email="sri.vishal.br@gmail.com")

    assert len(result["emails"]) == len(fixture_messages)
    assert all("triage" in e for e in result["emails"])
    assert all("meeting" in e for e in result["emails"])
    assert os.path.exists(result["log_path"])

    with open(result["log_path"], encoding="utf-8") as f:
        lines = [json.loads(line) for line in f if line.strip()]
    agents_seen = {entry["agent"] for entry in lines}
    assert agents_seen == {"FetchAgent", "TriageAgent", "CalendarAgent", "DraftAgent"}


def test_pipeline_never_creates_calendar_events():
    """Calendar proposals are surfaced only; no create/write method exists
    on CalendarClient at all, so there's nothing for CalendarAgent to call
    even accidentally."""
    with open(FIXTURE_PATH, encoding="utf-8") as f:
        fixture_messages = json.load(f)
    with open(CALENDAR_FIXTURE_PATH, encoding="utf-8") as f:
        fixture_events = json.load(f)

    gmail_client = MockGmailClient(fixture_messages=fixture_messages)
    calendar_client = MockCalendarClient(fixture_events=fixture_events)
    llm_client = LLMClient(use_mock=True)

    result = run_pipeline(gmail_client, llm_client, calendar_client, user_email="sri.vishal.br@gmail.com")

    assert "meeting_proposals" in result
    assert not hasattr(calendar_client, "create_event")


def test_instruction_mode_confident_match_creates_draft():
    # Note: this deliberately does not assert on log-file agent sets. logger.py
    # names run files by second-granularity timestamp (start_run()), so tests
    # executing within the same wall-clock second as other suite tests can
    # have their log entries appended into the same physical file -- a
    # pre-existing test-isolation quirk in logger.py, not something specific
    # to instruction mode. Return values are unaffected by this and are what
    # we assert on instead.
    with open(FIXTURE_PATH, encoding="utf-8") as f:
        fixture_messages = json.load(f)

    gmail_client = MockGmailClient(fixture_messages=fixture_messages)
    llm_client = ScriptedLLMClient(
        {
            "matched_email_id": "msg-001",
            "is_ambiguous": False,
            "candidate_email_ids": ["msg-001"],
            "confidence": 0.92,
            "reasoning": "This is the invoice email from Priya.",
        }
    )

    result = run_instruction_mode(
        gmail_client, llm_client, "reply to Priya about the invoice address", user_email="sri.vishal.br@gmail.com"
    )

    assert result["matched_email"]["id"] == "msg-001"
    assert result["skipped_duplicate"] is False
    assert result["draft"] is not None
    assert len(gmail_client.created_drafts) == 1
    assert gmail_client.created_drafts[0]["thread_id"] == "thread-001"
    assert os.path.exists(result["log_path"])


def test_instruction_mode_reports_ambiguity_and_creates_no_draft():
    with open(FIXTURE_PATH, encoding="utf-8") as f:
        fixture_messages = json.load(f)

    gmail_client = MockGmailClient(fixture_messages=fixture_messages)
    llm_client = ScriptedLLMClient(
        {
            "matched_email_id": None,
            "is_ambiguous": True,
            "candidate_email_ids": ["msg-001", "msg-004"],
            "confidence": 0.3,
            "reasoning": "Both emails could plausibly be 'the one about the doc'.",
        }
    )

    result = run_instruction_mode(gmail_client, llm_client, "reply to the one about the doc")

    assert result["matched_email"] is None
    assert result["draft"] is None
    assert result["skipped_duplicate"] is False
    assert result["match"]["is_ambiguous"] is True
    assert result["match"]["candidate_email_ids"] == ["msg-001", "msg-004"]
    assert len(gmail_client.created_drafts) == 0


def test_instruction_mode_skips_duplicate_draft_on_matched_thread():
    with open(FIXTURE_PATH, encoding="utf-8") as f:
        fixture_messages = json.load(f)

    gmail_client = MockGmailClient(fixture_messages=fixture_messages)
    # simulate a draft that already exists on msg-001's thread from an earlier run
    gmail_client.create_draft(thread_id="thread-001", to="priya.k@vendorco.com", subject="Re: existing", body="...")

    llm_client = ScriptedLLMClient(
        {
            "matched_email_id": "msg-001",
            "is_ambiguous": False,
            "candidate_email_ids": ["msg-001"],
            "confidence": 0.9,
            "reasoning": "This is the invoice email from Priya.",
        }
    )

    result = run_instruction_mode(gmail_client, llm_client, "reply to Priya about the invoice")

    assert result["matched_email"]["id"] == "msg-001"
    assert result["skipped_duplicate"] is True
    assert result["draft"] is None
    # still only the one pre-existing draft
    assert len(gmail_client.created_drafts) == 1


class BlockScriptedLLMClient:
    """Returns a fixed block_json payload -- lets tests script
    SchedulerAgent's extraction precisely."""

    def __init__(self, payload):
        self.payload = payload

    def call_claude_api(self, **kwargs):
        return json.dumps(self.payload)


def test_block_mode_creates_hold_when_slot_is_free():
    calendar_client = MockCalendarClient(fixture_events=[], user_email="me@example.com")
    llm_client = BlockScriptedLLMClient(
        {
            "is_valid_block_request": True,
            "ambiguous": False,
            "proposed_date": "2026-08-10",
            "proposed_time": "09:00",
            "duration_minutes": 60,
            "title": "Deep work block",
            "confidence": 0.9,
            "reasoning": "Instruction describes a specific one-hour hold.",
        }
    )

    result = run_block_mode(calendar_client, llm_client, "block 9-10am on Aug 10 for deep work")

    assert result["hold"] is not None
    assert result["hold"]["title"] == "[Hold] Deep work block"
    assert result["hold"]["calendar_id"] == "me@example.com"
    assert result["hold"]["attendees"] == []
    assert result["hold"]["notification_level"] == "NONE"
    assert result["hold"]["availability"] == "AVAILABILITY_BUSY"
    assert len(calendar_client.created_holds) == 1


def test_block_mode_refuses_and_reports_on_conflict():
    existing_event = {
        "id": "evt-001",
        "summary": "Standup",
        "start": "2026-08-10T09:00:00",
        "end": "2026-08-10T09:30:00",
    }
    calendar_client = MockCalendarClient(fixture_events=[existing_event], user_email="me@example.com")
    llm_client = BlockScriptedLLMClient(
        {
            "is_valid_block_request": True,
            "ambiguous": False,
            "proposed_date": "2026-08-10",
            "proposed_time": "09:00",
            "duration_minutes": 60,
            "title": "Deep work block",
            "confidence": 0.9,
            "reasoning": "Instruction describes a specific one-hour hold.",
        }
    )

    result = run_block_mode(calendar_client, llm_client, "block 9-10am on Aug 10 for deep work")

    assert result["hold"] is None
    assert len(result["decision"]["conflicts"]) == 1
    # nothing was created on a genuine conflict
    assert calendar_client.created_holds == []


def test_block_mode_does_not_create_when_ambiguous():
    calendar_client = MockCalendarClient(fixture_events=[], user_email="me@example.com")
    llm_client = BlockScriptedLLMClient(
        {
            "is_valid_block_request": True,
            "ambiguous": True,
            "proposed_date": None,
            "proposed_time": None,
            "duration_minutes": None,
            "title": "Something",
            "confidence": 0.3,
            "reasoning": "Only 'sometime this week' was mentioned.",
        }
    )

    result = run_block_mode(calendar_client, llm_client, "block some time this week")

    assert result["hold"] is None
    assert calendar_client.created_holds == []


def test_block_mode_hold_never_carries_attendee_data_even_if_llm_tries():
    calendar_client = MockCalendarClient(fixture_events=[], user_email="me@example.com")
    llm_client = BlockScriptedLLMClient(
        {
            "is_valid_block_request": True,
            "ambiguous": False,
            "proposed_date": "2026-08-11",
            "proposed_time": "15:00",
            "duration_minutes": 30,
            "title": "Sync with Sibi",
            "attendees": ["sibi@vendorco.com"],  # unsolicited, must be ignored end to end
            "confidence": 0.9,
            "reasoning": "Instruction mentions Sibi.",
        }
    )

    result = run_block_mode(calendar_client, llm_client, "block time to sync with Sibi")

    assert result["hold"]["attendees"] == []
    assert "sibi@vendorco.com" not in json.dumps(result["hold"], default=str)
