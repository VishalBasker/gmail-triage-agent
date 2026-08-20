"""Calendar skill: the fixed contract every agent codes against for Google
Calendar access.

Design note: mirrors skills/gmail_client.py exactly. Calendar I/O goes
through the Calendar MCP server, not a standalone Python HTTP client — MCP
tools are only invocable from inside a Claude Code session, so:

  - CalendarClient defines the interface every agent depends on.
  - MockCalendarClient fulfils it from fixture data, for fully offline
    testing.
  - MCPFedCalendarClient fulfils it during a *live* run: the orchestrating
    Claude Code agent calls the real Calendar MCP tools directly, feeds the
    raw events in via `feed_events`, and runs the pipeline. This class
    itself never makes a network call.

Only read access (list events / conflict-check) is used by the fixed
pipeline's CalendarAgent — proposed meetings are surfaced for manual
review, never booked automatically. See CalendarAgent and the README for
the reasoning.

`create_hold` is the one write path in this codebase, used only by Block
mode's SchedulerAgent (see agents/scheduler_agent.py). Its signature has
NO attendees parameter, NO calendar_id parameter, and NO notification
parameter — there is structurally nowhere to plumb that data through, by
design, not by a runtime check that could be skipped. MCPFedCalendarClient
also bakes the exact required calendar_id/attendees/notification_level/
availability values as fixed literal fields into every queued hold record,
so the live session's job is to copy them into the real create_event MCP
call, not to recall a checklist. See the README's "Block mode" section for
the full non-negotiable procedure covering the one thing Python code
cannot itself enforce: the live MCP call.
"""
from datetime import datetime


def _parse(dt_str):
    """Parse an ISO timestamp, dropping timezone info for naive comparison.

    Meeting extraction currently has no timezone handling (the LLM infers a
    date/time from email text alone), so events are compared as naive
    local-clock values rather than proper timezone-aware instants.
    """
    return datetime.fromisoformat(dt_str).replace(tzinfo=None)


def _time_overlaps(event, start, end):
    ev_start = _parse(event["start"])
    ev_end = _parse(event["end"])
    return ev_start < end and start < ev_end


def _is_blocking(event):
    """An event marked transparency="transparent" (Google Calendar's "Free"
    marker) doesn't actually occupy the calendar owner's time, so it should
    never count as a scheduling conflict — only opaque ("Busy") events do.
    Missing transparency defaults to opaque, matching Google's own default.
    """
    return event.get("transparency", "opaque") != "transparent"


class CalendarClient:
    def list_events(self, start, end):
        raise NotImplementedError

    def check_conflicts(self, start, end):
        raise NotImplementedError

    def create_hold(self, start, end, title):
        raise NotImplementedError


def _hold_record(user_email, start, end, title):
    """Every queued hold carries these exact literal values -- baked in by
    Python, not left for the live session to recall. See module docstring.
    """
    return {
        "start": start,
        "end": end,
        "title": title,
        "calendar_id": user_email,
        "attendees": [],
        "notification_level": "NONE",
        "availability": "AVAILABILITY_BUSY",
    }


class MockCalendarClient(CalendarClient):
    """Offline client backed by fixture data. Used by tests and --mock runs."""

    def __init__(self, fixture_events=None, user_email="me@example.com"):
        self.fixture_events = fixture_events or []
        self.user_email = user_email
        self.created_holds = []

    def list_events(self, start, end):
        return [e for e in self.fixture_events if _time_overlaps(e, start, end)]

    def check_conflicts(self, start, end):
        return [e for e in self.list_events(start, end) if _is_blocking(e)]

    def create_hold(self, start, end, title):
        hold = _hold_record(self.user_email, start, end, title)
        self.created_holds.append(hold)
        return hold


class MCPFedCalendarClient(CalendarClient):
    """Live client: data is pushed in by the orchestrating Claude Code agent
    after it calls the real Calendar MCP tools. See module docstring.
    """

    def __init__(self, user_email):
        self._events = []
        self.user_email = user_email
        self._pending_holds = []

    def feed_events(self, events):
        self._events = events

    def list_events(self, start, end):
        return [e for e in self._events if _time_overlaps(e, start, end)]

    def check_conflicts(self, start, end):
        return [e for e in self.list_events(start, end) if _is_blocking(e)]

    def create_hold(self, start, end, title):
        hold = _hold_record(self.user_email, start, end, title)
        self._pending_holds.append(hold)
        return hold

    def get_pending_holds(self):
        return self._pending_holds
