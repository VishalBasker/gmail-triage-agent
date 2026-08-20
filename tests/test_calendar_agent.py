from datetime import datetime, timedelta

from agents.calendar_agent import CalendarAgent
from skills.calendar_client import MockCalendarClient
from skills.llm_client import LLMClient

MEETING_EMAIL = {
    "id": "msg-006",
    "thread_id": "thread-006",
    "sender": "sibi@vendorco.com",
    "to": ["me@example.com"],
    "cc": [],
    "subject": "Quick sync?",
    "body": "Can we meet Monday July 20th at 3pm to go over the QA plan?",
    "received_at": "2026-07-14T10:00:00Z",
    "labels": ["INBOX"],
}

CONFLICTING_EVENT = {
    "id": "evt-001",
    "summary": "Design Review",
    "start": "2026-07-20T15:00:00Z",
    "end": "2026-07-20T15:30:00Z",
}


def test_calendar_agent_attaches_decision_with_mock_llm():
    agent = CalendarAgent(LLMClient(use_mock=True), MockCalendarClient())

    result = agent.run([MEETING_EMAIL])

    assert len(result) == 1
    meeting = result[0]["meeting"]
    assert isinstance(meeting["is_meeting_request"], bool)
    assert isinstance(meeting["ambiguous"], bool)
    assert meeting["reasoning"]
    assert 0.0 <= meeting["confidence"] <= 1.0
    assert "conflicts" in meeting
    assert "proposed_alternative" in meeting
    assert "resolution" in meeting


def test_calendar_agent_resolution_none_needed_when_slot_is_free():
    agent = CalendarAgent(LLMClient(use_mock=True), MockCalendarClient(fixture_events=[]))

    result = agent.run([MEETING_EMAIL])

    meeting = result[0]["meeting"]
    assert meeting["conflicts"] == []
    assert meeting["proposed_alternative"] is None
    assert meeting["resolution"] == "none_needed"


def test_calendar_agent_flags_conflicts_and_proposes_alternative_same_day():
    calendar_client = MockCalendarClient(fixture_events=[CONFLICTING_EVENT])
    agent = CalendarAgent(LLMClient(use_mock=True), calendar_client)

    result = agent.run([MEETING_EMAIL])

    meeting = result[0]["meeting"]
    # mock LLM always proposes 2026-07-20 15:00, which overlaps CONFLICTING_EVENT
    assert len(meeting["conflicts"]) == 1
    assert meeting["conflicts"][0]["id"] == "evt-001"
    # the fixture itself is untouched -- nothing was created/modified
    assert calendar_client.fixture_events == [CONFLICTING_EVENT]
    # rest of the day is free, so the alternative should land same-day, first candidate slot
    assert meeting["resolution"] == "alternative_found"
    assert meeting["proposed_alternative"] == {"date": "2026-07-20", "time": "09:00"}
    assert "conflicts with" in meeting["resolution_note"]
    assert "proposing 2026-07-20 09:00" in meeting["resolution_note"]


def test_calendar_agent_rolls_over_to_next_day_when_day0_fully_booked():
    full_day_event = {
        "id": "evt-full-day0",
        "summary": "All hands",
        "start": "2026-07-20T09:00:00",
        "end": "2026-07-20T20:00:00",
    }
    calendar_client = MockCalendarClient(fixture_events=[full_day_event])
    agent = CalendarAgent(LLMClient(use_mock=True), calendar_client)

    result = agent.run([MEETING_EMAIL])

    meeting = result[0]["meeting"]
    assert meeting["conflicts"][0]["id"] == "evt-full-day0"
    assert meeting["resolution"] == "alternative_found"
    # day0 (2026-07-20) is fully booked 09:00-20:00, so it must roll to day0+1
    assert meeting["proposed_alternative"] == {"date": "2026-07-21", "time": "09:00"}


def test_calendar_agent_reports_no_alternative_when_all_search_days_full():
    full_events = [
        {"id": f"evt-full-{day}", "summary": "Busy", "start": f"2026-07-{day}T09:00:00", "end": f"2026-07-{day}T20:00:00"}
        for day in (20, 21, 22)
    ]
    calendar_client = MockCalendarClient(fixture_events=full_events)
    agent = CalendarAgent(LLMClient(use_mock=True), calendar_client)

    result = agent.run([MEETING_EMAIL])

    meeting = result[0]["meeting"]
    assert meeting["resolution"] == "no_alternative_found"
    assert meeting["proposed_alternative"] is None
    assert "no free alternative found" in meeting["resolution_note"]


def test_calendar_agent_alternative_search_ignores_transparent_events():
    """A transparent all-day event on the alternative-search days must not
    block candidate slots -- reuses the same transparency-aware conflict
    check as the primary slot, so no false positives creep back in here."""
    real_conflict = {**CONFLICTING_EVENT}
    transparent_placeholder = {
        "id": "evt-free-placeholder",
        "summary": "Ojousama day",
        "start": "2026-07-20T00:00:00",
        "end": "2026-07-21T00:00:00",
        "transparency": "transparent",
    }
    calendar_client = MockCalendarClient(fixture_events=[real_conflict, transparent_placeholder])
    agent = CalendarAgent(LLMClient(use_mock=True), calendar_client)

    result = agent.run([MEETING_EMAIL])

    meeting = result[0]["meeting"]
    assert meeting["resolution"] == "alternative_found"
    # would incorrectly roll over to day0+1 if the transparent event were
    # treated as blocking; instead the 09:00 same-day slot is free
    assert meeting["proposed_alternative"] == {"date": "2026-07-20", "time": "09:00"}


def test_calendar_agent_skips_conflict_check_when_ambiguous():
    class AmbiguousLLMClient:
        def call_claude_api(self, **kwargs):
            import json

            return json.dumps(
                {
                    "is_meeting_request": True,
                    "ambiguous": True,
                    "proposed_date": None,
                    "proposed_time": None,
                    "duration_minutes": None,
                    "attendees": [],
                    "confidence": 0.4,
                    "reasoning": "Only 'sometime next week' was mentioned.",
                }
            )

    agent = CalendarAgent(AmbiguousLLMClient(), MockCalendarClient(fixture_events=[CONFLICTING_EVENT]))
    result = agent.run([MEETING_EMAIL])

    meeting = result[0]["meeting"]
    assert meeting["is_meeting_request"] is True
    assert meeting["ambiguous"] is True
    assert meeting["conflicts"] == []
    # no concrete requested time to search "near" -- unchanged from before
    assert meeting["proposed_alternative"] is None
    assert meeting["resolution"] == "not_applicable"


def test_calendar_agent_falls_back_gracefully_on_bad_json():
    class BrokenLLMClient:
        def call_claude_api(self, **kwargs):
            return "not valid json"

    agent = CalendarAgent(BrokenLLMClient(), MockCalendarClient())
    result = agent.run([MEETING_EMAIL])

    meeting = result[0]["meeting"]
    assert meeting["is_meeting_request"] is False
    assert meeting["conflicts"] == []
    assert meeting["proposed_alternative"] is None
    assert meeting["resolution"] == "not_applicable"


def test_find_alternative_slot_respects_business_hours_boundary():
    agent = CalendarAgent(LLMClient(use_mock=True), MockCalendarClient(fixture_events=[]))
    requested_start = datetime.fromisoformat("2026-07-20T15:00:00")

    # fully open calendar -- first candidate is 09:00 same day, not the
    # original requested time and not anything outside business hours
    slot = agent._find_alternative_slot(requested_start, duration_minutes=90)
    assert slot == datetime.fromisoformat("2026-07-20T09:00:00")


def test_find_alternative_slot_returns_none_when_duration_never_fits():
    agent = CalendarAgent(LLMClient(use_mock=True), MockCalendarClient(fixture_events=[]))
    requested_start = datetime.fromisoformat("2026-07-20T15:00:00")

    # a 12-hour meeting can never fit inside the 09:00-20:00 (11h) window
    # on any of the search days
    slot = agent._find_alternative_slot(requested_start, duration_minutes=12 * 60)
    assert slot is None


def test_calendar_client_detects_overlap_but_not_adjacent_events():
    client = MockCalendarClient(fixture_events=[CONFLICTING_EVENT])
    start = datetime.fromisoformat("2026-07-20T15:15:00")
    end = start + timedelta(minutes=30)

    assert len(client.check_conflicts(start, end)) == 1

    non_overlapping_start = datetime.fromisoformat("2026-07-20T15:30:00")
    non_overlapping_end = non_overlapping_start + timedelta(minutes=30)
    assert client.check_conflicts(non_overlapping_start, non_overlapping_end) == []


def test_calendar_client_ignores_transparent_events_as_conflicts():
    """A transparency="transparent" event (Google's "Free" marker, e.g. an
    all-day placeholder) overlaps in time but must not be reported as a
    genuine scheduling conflict."""
    free_event = {**CONFLICTING_EVENT, "id": "evt-free", "transparency": "transparent"}
    client = MockCalendarClient(fixture_events=[free_event])
    start = datetime.fromisoformat("2026-07-20T15:00:00")
    end = start + timedelta(minutes=30)

    assert client.check_conflicts(start, end) == []
    # list_events still surfaces it -- only check_conflicts filters transparency
    assert len(client.list_events(start, end)) == 1


def test_calendar_client_still_flags_opaque_events_explicitly_marked_busy():
    busy_event = {**CONFLICTING_EVENT, "id": "evt-busy", "transparency": "opaque"}
    client = MockCalendarClient(fixture_events=[busy_event])
    start = datetime.fromisoformat("2026-07-20T15:00:00")
    end = start + timedelta(minutes=30)

    conflicts = client.check_conflicts(start, end)
    assert len(conflicts) == 1
    assert conflicts[0]["id"] == "evt-busy"
