"""Scheduler Agent: Block mode's entry point. Given a freeform instruction
describing time to hold/block on the user's OWN calendar, extracts a
concrete date/time/title, checks for conflicts (reusing the exact same
transparency-aware CalendarClient.check_conflicts CalendarAgent already
uses), and only creates the hold if the slot is genuinely free.

Like ThreadMatchAgent, this makes one judgment call per invocation rather
than per-item — there's a single instruction to interpret, not a batch to
compare.

Hard safety constraints for this agent, enforced structurally, not just by
prompt wording:
  - The extraction schema below has NO "attendees" field. The LLM is never
    asked for attendees, so _parse() has nothing to read even if the model
    hallucinates one -- it whitelists only the known keys.
  - CalendarClient.create_hold(start, end, title) has no attendees,
    calendar_id, or notification parameter on ANY implementation -- there
    is nowhere in this codebase for that data to flow through, by
    construction. See skills/calendar_client.py's module docstring for the
    full picture, including what remains a documented (not code-enforced)
    procedure for the one live MCP call Python cannot itself make.
  - On any detected conflict, this agent refuses to create the hold and
    reports the conflict instead -- it never silently double-books, and it
    never auto-resolves to an alternative slot (unlike CalendarAgent) --
    Block mode is intentionally scoped narrower than that.
  - If the instruction names a weekday (e.g. "Monday") that doesn't match
    the resolved date's actual weekday, or the resolved date/time is
    already in the past, this agent refuses and reports the mismatch --
    the same "ambiguous, don't guess" path as an unresolvable date,
    instead of silently picking one interpretation. See
    _validate_resolved_date.
"""
import json
import re
from datetime import datetime, timedelta

from skills.logger import log_event

WEEKDAY_PATTERN = re.compile(
    r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", re.IGNORECASE
)

BLOCK_SYSTEM_PROMPT = """You are a calendar-blocking assistant. Given a freeform
instruction describing time the user wants to hold/block on their OWN
calendar, decide:

1. is_valid_block_request: true if the instruction describes blocking a
   specific date and time on the calendar (not a meeting to invite anyone
   to -- just a personal hold).
2. ambiguous: true if the instruction doesn't specify a concrete enough
   date/time to block a slot (e.g. "sometime this week"). If true,
   proposed_date and proposed_time must both be null -- do not guess.
3. proposed_date: the date to block, in YYYY-MM-DD format, or null if not
   applicable or ambiguous. If only a relative day is given ("tomorrow",
   "next Tuesday"), infer the date from context; if you cannot confidently
   resolve a specific date, set ambiguous to true instead of guessing.
4. proposed_time: the block's start time in 24-hour HH:MM format, or null.
5. duration_minutes: a best-guess length in minutes if not stated, or null
   if not applicable.
6. title: a short descriptive title for the calendar hold, based only on
   the instruction's stated purpose (e.g. "Deep work block", "Prep time").
   Never include any person's name or email address in the title, even if
   one is mentioned in the instruction.
7. confidence: a float between 0 and 1.
8. reasoning: one or two sentences explaining the decision.

This calendar hold will NEVER include attendees, regardless of what the
instruction says. Do not extract or report attendee names or emails --
they are irrelevant to this task.

Respond with strict JSON only, no other text, in the shape:
{"is_valid_block_request": bool, "ambiguous": bool, "proposed_date": str|null, "proposed_time": str|null, "duration_minutes": int|null, "title": str, "confidence": float, "reasoning": str}
"""

TITLE_PREFIX = "[Hold] "


class SchedulerAgent:
    def __init__(self, llm_client, calendar_client):
        self.llm_client = llm_client
        self.calendar_client = calendar_client

    def run(self, instruction):
        raw = self.llm_client.call_claude_api(
            system_prompt=BLOCK_SYSTEM_PROMPT,
            user_prompt=instruction,
            response_format="block_json",
        )
        decision = self._parse(raw)
        decision = self._validate_resolved_date(instruction, decision)
        decision["conflicts"] = self._check_conflicts(decision)

        log_event(
            agent="SchedulerAgent",
            stage="block",
            input_summary=f"instruction={instruction[:80]!r}",
            output_summary=(
                f"is_valid_block_request={decision['is_valid_block_request']} "
                f"ambiguous={decision['ambiguous']} "
                f"conflicts={len(decision['conflicts'])}"
            ),
            reasoning=decision.get("reasoning"),
        )
        return decision

    def _validate_resolved_date(self, instruction, decision):
        """Catches two classes of extraction error the LLM can produce
        confidently and wrongly: naming a weekday inconsistent with the
        resolved date (e.g. "Monday July 28" when July 28 is a Tuesday),
        and resolving to a date/time already in the past. Either one flips
        the decision to ambiguous -- same "don't guess" path as an
        unresolvable date -- rather than silently creating a hold for the
        wrong day.
        """
        has_concrete_slot = (
            decision["is_valid_block_request"]
            and not decision["ambiguous"]
            and decision["proposed_date"]
            and decision["proposed_time"]
        )
        if not has_concrete_slot:
            return decision

        resolved = datetime.fromisoformat(f"{decision['proposed_date']}T{decision['proposed_time']}:00")

        stated_weekday = self._extract_stated_weekday(instruction)
        if stated_weekday is not None:
            actual_weekday = resolved.strftime("%A").lower()
            if stated_weekday != actual_weekday:
                decision["ambiguous"] = True
                decision["reasoning"] = (
                    f"Instruction names '{stated_weekday.capitalize()}' but "
                    f"{decision['proposed_date']} is a {actual_weekday.capitalize()} -- "
                    f"refusing to guess which was intended."
                )
                return decision

        if resolved < datetime.now():
            decision["ambiguous"] = True
            decision["reasoning"] = (
                f"Resolved date/time ({resolved}) is in the past -- "
                f"refusing to create a hold for a date that has already passed."
            )
            return decision

        return decision

    def _extract_stated_weekday(self, instruction):
        match = WEEKDAY_PATTERN.search(instruction)
        return match.group(1).lower() if match else None

    def _check_conflicts(self, decision):
        has_concrete_slot = (
            decision["is_valid_block_request"]
            and not decision["ambiguous"]
            and decision["proposed_date"]
            and decision["proposed_time"]
        )
        if not has_concrete_slot:
            return []

        start = datetime.fromisoformat(f"{decision['proposed_date']}T{decision['proposed_time']}:00")
        duration_minutes = decision.get("duration_minutes") or 30
        end = start + timedelta(minutes=duration_minutes)
        return self.calendar_client.check_conflicts(start, end)

    def _parse(self, raw):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = {}

        title = data.get("title") or "Hold"
        return {
            "is_valid_block_request": bool(data.get("is_valid_block_request", False)),
            "ambiguous": bool(data.get("ambiguous", False)),
            "proposed_date": data.get("proposed_date"),
            "proposed_time": data.get("proposed_time"),
            "duration_minutes": data.get("duration_minutes"),
            "title": f"{TITLE_PREFIX}{title}",
            "confidence": float(data.get("confidence", 0.0)),
            "reasoning": data.get("reasoning", "LLM response was not valid JSON"),
        }
