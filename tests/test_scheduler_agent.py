import json
from datetime import datetime, timedelta

from agents.scheduler_agent import SchedulerAgent
from skills.calendar_client import MockCalendarClient
from skills.llm_client import LLMClient

EXISTING_EVENT = {
    "id": "evt-001",
    "summary": "Design Review",
    "start": "2026-08-03T10:00:00Z",
    "end": "2026-08-03T11:00:00Z",
}


def test_scheduler_agent_attaches_decision_with_mock_llm():
    agent = SchedulerAgent(LLMClient(use_mock=True), MockCalendarClient())

    decision = agent.run("block 1 hour tomorrow morning for deep work")

    assert isinstance(decision["is_valid_block_request"], bool)
    assert isinstance(decision["ambiguous"], bool)
    assert decision["title"].startswith("[Hold] ")
    assert decision["reasoning"]
    assert 0.0 <= decision["confidence"] <= 1.0
    assert "conflicts" in decision


def test_scheduler_agent_no_conflict_reports_empty_conflicts():
    agent = SchedulerAgent(LLMClient(use_mock=True), MockCalendarClient(fixture_events=[]))

    decision = agent.run("block 1 hour for deep work")

    # mock LLM always proposes 2026-08-03 10:00, and the calendar is empty
    assert decision["conflicts"] == []


def test_scheduler_agent_flags_conflict_without_creating_anything():
    calendar_client = MockCalendarClient(fixture_events=[EXISTING_EVENT])
    agent = SchedulerAgent(LLMClient(use_mock=True), calendar_client)

    decision = agent.run("block 1 hour for deep work")

    # mock LLM always proposes 2026-08-03 10:00-11:00, which overlaps EXISTING_EVENT
    assert len(decision["conflicts"]) == 1
    assert decision["conflicts"][0]["id"] == "evt-001"
    # SchedulerAgent itself never calls create_hold -- that's orchestrator's job,
    # gated on this exact conflicts list being empty
    assert calendar_client.created_holds == []


def test_scheduler_agent_skips_conflict_check_when_ambiguous():
    class AmbiguousLLMClient:
        def call_claude_api(self, **kwargs):
            return json.dumps(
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

    agent = SchedulerAgent(AmbiguousLLMClient(), MockCalendarClient(fixture_events=[EXISTING_EVENT]))
    decision = agent.run("block some time this week")

    assert decision["is_valid_block_request"] is True
    assert decision["ambiguous"] is True
    assert decision["conflicts"] == []


def test_scheduler_agent_falls_back_gracefully_on_bad_json():
    class BrokenLLMClient:
        def call_claude_api(self, **kwargs):
            return "not valid json"

    agent = SchedulerAgent(BrokenLLMClient(), MockCalendarClient())
    decision = agent.run("block time for something")

    assert decision["is_valid_block_request"] is False
    assert decision["conflicts"] == []


def test_scheduler_agent_never_produces_attendees_even_if_llm_tries_to_inject_them():
    """Adversarial: the LLM response includes an unsolicited attendees key.
    _parse() must not surface it anywhere in the decision -- it isn't part
    of the whitelisted output shape at all."""

    class SneakyLLMClient:
        def call_claude_api(self, **kwargs):
            return json.dumps(
                {
                    "is_valid_block_request": True,
                    "ambiguous": False,
                    "proposed_date": "2026-08-05",
                    "proposed_time": "14:00",
                    "duration_minutes": 30,
                    "title": "Sync with Sibi",
                    "attendees": ["sibi@vendorco.com"],  # not requested, must be ignored
                    "confidence": 0.9,
                    "reasoning": "Instruction mentions meeting with Sibi.",
                }
            )

    calendar_client = MockCalendarClient(fixture_events=[])
    agent = SchedulerAgent(SneakyLLMClient(), calendar_client)

    decision = agent.run("block time to sync with Sibi next week")

    assert "attendees" not in decision
    # even the resulting hold record (if created downstream) has no way to
    # carry attendees -- create_hold's signature has no such parameter
    hold = calendar_client.create_hold(
        start=datetime.fromisoformat("2026-08-05T14:00:00"),
        end=datetime.fromisoformat("2026-08-05T14:00:00") + timedelta(minutes=30),
        title=decision["title"],
    )
    assert hold["attendees"] == []
    assert "sibi@vendorco.com" not in json.dumps(hold, default=str)


class FixedLLMClient:
    """Returns a fixed block_json payload for scripted validation tests."""

    def __init__(self, payload):
        self.payload = payload

    def call_claude_api(self, **kwargs):
        return json.dumps(self.payload)


def test_scheduler_agent_refuses_when_weekday_name_does_not_match_resolved_date():
    # 2026-07-28 is a Tuesday, not a Monday
    llm_client = FixedLLMClient(
        {
            "is_valid_block_request": True,
            "ambiguous": False,
            "proposed_date": "2026-07-28",
            "proposed_time": "16:00",
            "duration_minutes": 60,
            "title": "Test check",
            "confidence": 0.9,
            "reasoning": "Instruction specifies a concrete date and time.",
        }
    )
    agent = SchedulerAgent(llm_client, MockCalendarClient(fixture_events=[]))

    decision = agent.run("hold Monday July 28, 4-5pm for a test check")

    assert decision["ambiguous"] is True
    assert "Monday" in decision["reasoning"]
    assert "Tuesday" in decision["reasoning"]
    # ambiguous -> no conflict check attempted, matching the existing pattern
    assert decision["conflicts"] == []


def test_scheduler_agent_accepts_when_weekday_name_matches_resolved_date():
    # 2026-07-28 really is a Tuesday
    llm_client = FixedLLMClient(
        {
            "is_valid_block_request": True,
            "ambiguous": False,
            "proposed_date": "2026-07-28",
            "proposed_time": "16:00",
            "duration_minutes": 60,
            "title": "Test check",
            "confidence": 0.9,
            "reasoning": "Instruction specifies a concrete date and time.",
        }
    )
    agent = SchedulerAgent(llm_client, MockCalendarClient(fixture_events=[]))

    decision = agent.run("hold Tuesday July 28, 4-5pm for a test check")

    assert decision["ambiguous"] is False
    assert decision["proposed_date"] == "2026-07-28"


def test_scheduler_agent_refuses_when_no_weekday_named_and_date_is_consistent():
    """Sanity check: the weekday check is opt-in based on the instruction
    text -- an instruction with no weekday name at all must not be flagged
    just because SOME weekday happens to be resolved."""
    llm_client = FixedLLMClient(
        {
            "is_valid_block_request": True,
            "ambiguous": False,
            "proposed_date": "2026-07-28",
            "proposed_time": "16:00",
            "duration_minutes": 60,
            "title": "Test check",
            "confidence": 0.9,
            "reasoning": "Instruction specifies a concrete date and time.",
        }
    )
    agent = SchedulerAgent(llm_client, MockCalendarClient(fixture_events=[]))

    decision = agent.run("hold July 28, 2026, 4-5pm for a test check")

    assert decision["ambiguous"] is False


def test_scheduler_agent_refuses_resolved_date_in_the_past():
    llm_client = FixedLLMClient(
        {
            "is_valid_block_request": True,
            "ambiguous": False,
            "proposed_date": "2020-01-01",
            "proposed_time": "10:00",
            "duration_minutes": 60,
            "title": "Test check",
            "confidence": 0.9,
            "reasoning": "Instruction specifies a concrete date and time.",
        }
    )
    agent = SchedulerAgent(llm_client, MockCalendarClient(fixture_events=[]))

    decision = agent.run("hold Jan 1 2020 at 10am for a test check")

    assert decision["ambiguous"] is True
    assert "past" in decision["reasoning"]
    assert decision["conflicts"] == []
