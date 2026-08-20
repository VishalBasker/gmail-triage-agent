"""Calendar Agent: decides, per email, whether it's proposing/requesting a
meeting at a specific date and time, and if so extracts the details, checks
for calendar conflicts, and — if the requested slot conflicts — searches for
a nearby free alternative to propose instead.

Like TriageAgent, this is a judgment call that can legitimately differ per
email, which is why it's modeled as an agent rather than a skill.

This agent only ever reads calendar data (via CalendarClient.check_conflicts)
to flag conflicts and search for alternatives. It never creates, confirms,
or modifies a calendar event — the resolved slot is still just a proposal,
logged and returned for manual review, the same "propose, don't act"
discipline DraftAgent applies to replies (except calendar proposals don't
even create anything by default, since a calendar event with attendees can
trigger real invite emails, unlike an unsent Gmail draft).
"""
import json
from datetime import datetime, time, timedelta

from skills.logger import log_event

MEETING_SYSTEM_PROMPT = """You are a meeting-detection assistant. Given one email, decide:

1. is_meeting_request: true only if the email is proposing or requesting a
   meeting at a specific date and time (not just mentioning meetings or
   scheduling in general).
2. ambiguous: true if a meeting is being requested but the date/time is not
   specific enough to propose a concrete calendar slot (e.g. "sometime next
   week", "let's find a time soon"). If ambiguous is true, proposed_date and
   proposed_time must both be null — do not guess a specific slot.
3. proposed_date: the meeting date in YYYY-MM-DD format, or null if not
   applicable or ambiguous. If only a weekday is given, infer the date from
   context; if you cannot confidently resolve a specific date, set ambiguous
   to true instead of guessing.
4. proposed_time: the meeting start time in 24-hour HH:MM format, or null.
5. duration_minutes: a best-guess meeting length in minutes if not stated
   (e.g. 30 for a quick sync, 60 for a general meeting), or null if not
   applicable.
6. attendees: a list of attendee names or email addresses mentioned or
   clearly implied by context (may be empty).
7. confidence: a float between 0 and 1.
8. reasoning: one or two sentences explaining the decision.

Respond with strict JSON only, no other text, in the shape:
{"is_meeting_request": bool, "ambiguous": bool, "proposed_date": str|null, "proposed_time": str|null, "duration_minutes": int|null, "attendees": [str], "confidence": float, "reasoning": str}
"""

# Alternative-slot search: same day, then the following 2 days (3 days
# total). Ambiguous/ no-concrete-slot cases never reach this search — there
# is nothing to search "near" without a requested time to anchor on.
SEARCH_DAY_OFFSETS = (0, 1, 2)
BUSINESS_HOURS_START = time(hour=9)
BUSINESS_HOURS_END = time(hour=20)
SLOT_STEP_MINUTES = 30


class CalendarAgent:
    def __init__(self, llm_client, calendar_client):
        self.llm_client = llm_client
        self.calendar_client = calendar_client

    def run(self, emails):
        return [{**email, "meeting": self._detect_one(email)} for email in emails]

    def _detect_one(self, email):
        user_prompt = self._build_prompt(email)
        raw = self.llm_client.call_claude_api(
            system_prompt=MEETING_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_format="meeting_json",
        )
        decision = self._parse(raw)
        decision.update(self._evaluate_slot(decision))

        log_event(
            agent="CalendarAgent",
            stage="calendar",
            input_summary=f"id={email['id']} subject={email['subject'][:60]!r}",
            output_summary=(
                f"is_meeting_request={decision['is_meeting_request']} "
                f"ambiguous={decision['ambiguous']} "
                f"conflicts={len(decision['conflicts'])} "
                f"resolution={decision['resolution']}"
            ),
            reasoning=decision.get("resolution_note") or decision.get("reasoning"),
        )
        return decision

    def _build_prompt(self, email):
        return (
            f"From: {email['sender']}\n"
            f"To: {email['to']}\n"
            f"Subject: {email['subject']}\n\n"
            f"{email['body']}"
        )

    def _evaluate_slot(self, decision):
        """Checks the requested slot for conflicts and, if one exists,
        searches for a free alternative. Never writes anywhere — every call
        here is a read (CalendarClient.check_conflicts).
        """
        has_concrete_slot = (
            decision["is_meeting_request"]
            and not decision["ambiguous"]
            and decision["proposed_date"]
            and decision["proposed_time"]
        )
        if not has_concrete_slot:
            return {
                "conflicts": [],
                "proposed_alternative": None,
                "resolution": "not_applicable",
                "resolution_note": None,
            }

        start = datetime.fromisoformat(f"{decision['proposed_date']}T{decision['proposed_time']}:00")
        duration_minutes = decision.get("duration_minutes") or 30
        end = start + timedelta(minutes=duration_minutes)
        conflicts = self.calendar_client.check_conflicts(start, end)

        if not conflicts:
            return {
                "conflicts": [],
                "proposed_alternative": None,
                "resolution": "none_needed",
                "resolution_note": None,
            }

        alternative = self._find_alternative_slot(start, duration_minutes)
        conflict_names = ", ".join(c.get("summary") or c.get("id", "an existing event") for c in conflicts)
        requested_label = f"{start.date()} {start.strftime('%H:%M')}"

        if alternative is None:
            return {
                "conflicts": conflicts,
                "proposed_alternative": None,
                "resolution": "no_alternative_found",
                "resolution_note": (
                    f"Requested slot ({requested_label}) conflicts with {conflict_names}; "
                    f"no free alternative found within the search window."
                ),
            }

        alternative_label = f"{alternative.date()} {alternative.strftime('%H:%M')}"
        return {
            "conflicts": conflicts,
            "proposed_alternative": {
                "date": alternative.strftime("%Y-%m-%d"),
                "time": alternative.strftime("%H:%M"),
            },
            "resolution": "alternative_found",
            "resolution_note": (
                f"Requested slot ({requested_label}) conflicts with {conflict_names}; "
                f"proposing {alternative_label} instead."
            ),
        }

    def _find_alternative_slot(self, requested_start, duration_minutes):
        """Searches SEARCH_DAY_OFFSETS days (same day first) in
        SLOT_STEP_MINUTES steps within [BUSINESS_HOURS_START,
        BUSINESS_HOURS_END) for the first slot with no conflicts. Returns
        the first free slot found, in day-then-time order, or None if the
        whole window is exhausted. Read-only: only calls
        CalendarClient.check_conflicts, never writes.
        """
        duration = timedelta(minutes=duration_minutes)

        for day_offset in SEARCH_DAY_OFFSETS:
            day = requested_start.date() + timedelta(days=day_offset)
            candidate = datetime.combine(day, BUSINESS_HOURS_START)
            day_cutoff = datetime.combine(day, BUSINESS_HOURS_END)

            while candidate + duration <= day_cutoff:
                if day_offset == 0 and candidate == requested_start:
                    candidate += timedelta(minutes=SLOT_STEP_MINUTES)
                    continue

                candidate_end = candidate + duration
                if not self.calendar_client.check_conflicts(candidate, candidate_end):
                    return candidate

                candidate += timedelta(minutes=SLOT_STEP_MINUTES)

        return None

    def _parse(self, raw):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = {}

        return {
            "is_meeting_request": bool(data.get("is_meeting_request", False)),
            "ambiguous": bool(data.get("ambiguous", False)),
            "proposed_date": data.get("proposed_date"),
            "proposed_time": data.get("proposed_time"),
            "duration_minutes": data.get("duration_minutes"),
            "attendees": data.get("attendees", []),
            "confidence": float(data.get("confidence", 0.0)),
            "reasoning": data.get("reasoning", "LLM response was not valid JSON"),
        }
