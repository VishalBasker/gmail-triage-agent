# Gmail Multi-Agent Draft-Response Workflow

The point of this project is to demonstrate a **multi-agent, multi-skill
orchestration pattern**. The Gmail draft-response use case is the vehicle,
not the destination.

## Agents vs. skills

**Agents** own a judgment call and hand off output to the next stage:

- `agents/fetch_agent.py` — pulls messages from the last N hours and
  normalizes them into a common schema.
- `agents/triage_agent.py` — decides, per email, whether it needs a reply
  and why (category + reasoning). Two identical-looking emails can get
  different verdicts, which is why this is agent-owned judgment, not a
  deterministic skill.
- `agents/draft_agent.py` — writes reply text for flagged emails and saves
  it as a Gmail draft.
- `agents/calendar_agent.py` — decides, per email, whether it's proposing a
  meeting at a specific date/time, extracts the details, and checks for
  calendar conflicts. Same "differing verdicts on similar input" reasoning
  as triage — this is agent-owned judgment. If the requested slot
  conflicts, it searches same-day-then-next-2-days, 9AM-8PM, in 30-minute
  steps for a free alternative to propose alongside the original request —
  still read-only (`CalendarClient.check_conflicts` only) and still just a
  proposal (`meeting["resolution"]`: `none_needed` / `alternative_found` /
  `no_alternative_found` / `not_applicable`).
- `agents/thread_match_agent.py` — instruction mode only (see below).
  Given a freeform instruction and a batch of candidate emails, decides
  which single email it refers to. Unlike the other agents (one verdict per
  email), this makes **one** judgment call across the whole batch, since
  detecting ambiguity requires comparing candidates against each other. If
  it can't confidently narrow to one, it reports the ambiguity — it never
  guesses.
- `agents/scheduler_agent.py` — Block mode only (see below). Given a
  freeform instruction to hold time on the user's OWN calendar, extracts a
  concrete date/time/title and reuses `CalendarClient.check_conflicts` (the
  same transparency-aware conflict logic `CalendarAgent` uses) before
  anything is created. Its extraction schema has no `attendees` field at
  all — see "Non-negotiable constraints" for the full enforcement picture.

**Skills** are stateless capabilities any agent can call into, with no
workflow judgment of their own:

- `skills/gmail_client.py` — the Gmail read/create-draft contract (see
  "How live runs work" below).
- `skills/calendar_client.py` — the Calendar contract: `list_events` /
  `check_conflicts` (read-only, used by `CalendarAgent`) plus one write
  method, `create_hold` (used only by `SchedulerAgent`/Block mode). Mirrors
  `gmail_client.py`'s Mock/MCP-fed split. See "Non-negotiable constraints"
  for exactly what `create_hold` can and can't do.
- `skills/llm_client.py` — single entry point for Claude API calls
  (`call_claude_api`). Currently mock-first (see below).
- `skills/logger.py` — structured JSON-lines logging of every agent
  decision, so the orchestration is inspectable, not a black box.

`orchestrator.py` has three modes:

- `run_pipeline()` — the fixed pipeline: Fetch -> Triage -> {Draft,
  Calendar}. Draft and Calendar both run off the triaged list
  independently — Draft gates on `triage["needs_reply"]`, Calendar gates on
  its own `meeting["is_meeting_request"]` judgment; neither depends on the
  other's output.
- `run_instruction_mode()` — Fetch -> ThreadMatch -> Draft, for a specific
  freeform instruction (e.g. "reply to the KT email saying I need to push
  it to next week") instead of the fixed prompt. Bypasses triage entirely
  — your explicit instruction is its own authorization, so
  `TriageAgent`'s separate "should this even be answered" judgment doesn't
  apply. See "Instruction mode" below.
- `run_block_mode()` — Schedule -> (conflict check) -> create hold, for a
  freeform instruction to hold time on the user's own calendar (e.g.
  "block 2 hours tomorrow afternoon for deep work"). On any detected
  conflict it refuses to create the hold and reports the conflict instead
  — it never double-books and never auto-resolves to an alternative slot.
  See "Block mode" below.

Each stage logs its input/output/reasoning to `logs/run_<timestamp>.jsonl`.

## Non-negotiable constraints

- No "send email" tool/call exists anywhere in this codebase.
- Only Gmail list/get-message and create-draft are ever used — no delete,
  no label-modify, no send.
- `CalendarAgent` (the fixed pipeline) is strictly read-only — it only ever
  calls `list_events`/`check_conflicts`. Detected meeting requests are
  surfaced as proposals (printed + logged) for manual review; it never
  creates, confirms, or modifies anything on the calendar.
- `SchedulerAgent` (Block mode, see below) is the **one** write path in
  this codebase, via `CalendarClient.create_hold`. What it can never do is
  enforced at multiple layers, not just prompt wording:
  - **No attendees, structurally.** `SchedulerAgent`'s extraction schema
    has no `attendees` field — the LLM is never asked for one, so there's
    nothing for `_parse()` to read even if the model hallucinates one
    anyway (it whitelists only known keys). `create_hold(start, end,
    title)`'s signature has no `attendees` parameter on any
    implementation — there is nowhere in the Python call chain for
    attendee data to flow through, by construction.
  - **Own primary calendar only.** `calendar_id` is fixed at
    `CalendarClient` construction time from `USER_EMAIL`/`user_email`, not
    derived from the instruction or LLM output anywhere.
  - **Notifications always off, baked in.** Every hold record
    `create_hold` produces carries fixed literal fields —
    `notification_level: "NONE"`, `attendees: []`, `availability:
    "AVAILABILITY_BUSY"`, plus the `calendar_id` above — set by Python,
    not left for anyone to recall or type correctly.
  - **Refuses on conflict.** `check_conflicts` (the exact same
    transparency-aware logic `CalendarAgent` uses) runs before any hold is
    created; if the slot conflicts with an existing event, no hold is
    created at all — the conflict is reported instead.
  - **The one boundary Python code cannot itself enforce:** the actual
    live `create_event` MCP call is issued by the orchestrating Claude
    Code session, not by any Python function — Python cannot call MCP
    tools directly (same constraint as every other live Gmail/Calendar
    interaction in this project). The baked-in literal fields above exist
    specifically to minimize what that live call has to get right: it
    copies pre-filled values out of the pending-hold record rather than
    reconstructing them from a remembered checklist. See "Block mode"
    below for the full non-negotiable procedure covering that one call.
- Secrets live in `.env` (git-ignored), never logged in plaintext.
- Every agent and skill is independently unit-tested (`tests/`).
- Instruction mode (`run_instruction_mode`) still only ever creates a Gmail
  draft — same `create_draft`-only constraint as the fixed pipeline. If
  `ThreadMatchAgent` can't confidently identify a single matching email, no
  draft is attempted; ambiguity is reported, never guessed through.

## Current status: mock-first

`skills/llm_client.py` is mock-first: until `ANTHROPIC_API_KEY` is set and
`USE_MOCK_LLM=false` in `.env`, `call_claude_api()` returns canned
responses in the exact shape the real API call returns (same JSON schema
for triage, same plain-text shape for drafts). Swapping to live is a
one-line config change — nothing else in the codebase changes.

The mock triage response always returns the same verdict regardless of
input; it exists to validate wiring and shape, not classification quality.
Real classification only shows up once the real API key is wired in.

## How live runs work

Gmail and Calendar access both go through their respective MCP servers, not
raw API/OAuth code in this codebase. MCP tools are only callable from
inside a Claude Code session — a bare `python orchestrator.py` process
can't reach them. So:

- **Offline/mock run** (`python orchestrator.py --mock`): fully
  self-contained, uses `MockGmailClient` loaded from
  `tests/fixtures/sample_emails.json` and `MockCalendarClient` loaded from
  `tests/fixtures/sample_calendar_events.json`. No network, no MCP, no
  browser.
- **Live run**: driven by the Claude Code session. The agent calls the
  Gmail MCP list-messages tool and the Calendar MCP list-events/free-busy
  tool, feeds results into `MCPFedGmailClient` / `MCPFedCalendarClient`,
  calls `run_pipeline()`, then reads `gmail_client.get_pending_drafts()`
  and calls the MCP create-draft tool once per entry. Calendar proposals
  in `result["meeting_proposals"]` are printed for review only — the
  session does not call any Calendar write tool as part of a normal run.

### One-time Gmail / Calendar MCP setup

Each MCP server is installed but requires its own authorization:

1. Ask Claude to authenticate (`mcp__claude_ai_Gmail__authenticate` or
   `mcp__claude_ai_Google_Calendar__authenticate`) — you'll get a URL to
   open in your browser.
2. Sign in and approve access.
3. Claude completes the flow with the callback URL. After this, the real
   MCP tools for that service become available for the session to call.

This only needs to happen once per session/setup; it does not touch this
codebase or get logged in plaintext.

## Instruction mode

The fixed pipeline (`run_pipeline`) is unchanged and remains the default.
Instruction mode is an **additional**, separately-invoked mode for a
specific, freeform instruction on one email instead of "check everything
from the last N hours."

Because MCP tools are only callable from inside a live Claude Code session
(same constraint as the fixed pipeline — see "How live runs work"), there
is no CLI flag that runs this live end-to-end by itself. Invoking it means
asking a Claude Code session to run the following procedure:

**Invocation** (e.g. from an external scheduler, non-interactive):
```bash
claude -p "INSTRUCTION MODE: reply to the KT email saying I need to push it to next week" \
  --allowedTools "Read,Write,Bash" --max-turns 30
```
The `INSTRUCTION MODE:` prefix is the trigger convention: its presence
means run the procedure below instead of the fixed pipeline; its absence
means run the fixed pipeline exactly as before.

**Session procedure, on seeing that prefix:**
1. Derive a Gmail search query from the instruction text (e.g. extract
   "KT" / "Knowledge Transfer") and call `search_threads` / `get_thread`
   over the last 7 days by default (matches `run_instruction_mode`'s own
   default `hours=24*7`).
2. Feed the fetched candidates into `MCPFedGmailClient.feed_messages(...)`.
3. Call `orchestrator.run_instruction_mode(gmail_client, llm_client,
   instruction)`.
4. If the result is ambiguous (`result["match"]["is_ambiguous"]`) or has no
   match (`result["matched_email"] is None`) — **stop here** and report the
   candidates for the user to review; no MCP write calls happen at all in
   this case.
5. Otherwise, call the real `list_drafts` MCP tool filtered to the matched
   thread. If a draft already exists there, report that (this mirrors
   `DraftAgent.draft_with_instruction`'s own duplicate check in mock mode —
   in a live run the *real* existing-draft state has to come from the
   session, since `MCPFedGmailClient` has no visibility into drafts from a
   prior session on its own).
6. Otherwise, call the real `create_draft` MCP tool with
   `result["draft"]`'s content, threaded via `replyToMessageId`.
7. Report back clearly: which thread was matched (sender/subject), the
   full draft body, and whether it was created, skipped as a duplicate, or
   left unresolved due to ambiguity — so the user can verify before
   reviewing/sending it themselves.

**Offline/mock testing** (no MCP, no live account):
```bash
python orchestrator.py --mock --instruction "reply to the KT email saying I need to push it to next week"
```
Matches against `tests/fixtures/sample_emails.json` instead of live Gmail.

## Block mode

Also additional, also separately invoked — for holding time on your OWN
calendar from a freeform instruction, instead of detecting meetings from
email. See "Non-negotiable constraints" above for the full breakdown of
what's structurally enforced vs. procedural; this section is the exact
live procedure covering the procedural part.

**Invocation:**
```bash
claude -p "BLOCK MODE: block 2 hours tomorrow afternoon for deep work" \
  --allowedTools "Read,Write,Bash" --max-turns 30
```
The `BLOCK MODE:` prefix is the trigger, parallel to `INSTRUCTION MODE:`.

**Session procedure, on seeing that prefix — follow exactly, no exceptions:**
1. Construct `MCPFedCalendarClient(user_email=<your primary calendar
   email>)`. This is the only place `user_email` is set for the whole run.
2. Call the real Calendar MCP `list_events` tool for a window around the
   instruction's likely target date (widen if the date itself is unclear
   — `SchedulerAgent` will report ambiguity rather than guess if it can't
   resolve one). Feed the results into `.feed_events(...)`.
3. Call `orchestrator.run_block_mode(calendar_client, llm_client,
   instruction)`.
4. If `result["hold"] is None` — **stop here.** This covers three cases:
   invalid/not a block request, ambiguous date/time, or a genuine
   conflict. Report which one, plus the conflict details if applicable
   (`result["decision"]["conflicts"]`). No MCP write call happens in any
   of these cases.
5. Otherwise, call the real `create_event` MCP tool using
   `result["hold"]`'s fields **exactly as given, with no additions**:
   - `calendarId`: `result["hold"]["calendar_id"]`
   - `attendees`: omit the parameter entirely (the value is always `[]`)
   - `notificationLevel`: `result["hold"]["notification_level"]` (always
     `"NONE"`)
   - `availability`: `result["hold"]["availability"]` (always
     `AVAILABILITY_BUSY`)
   - `summary`: `result["hold"]["title"]` (already prefixed `"[Hold] "`)
   - `startTime`/`endTime`: `result["hold"]["start"]`/`["end"]`
   Do not add attendees, change the calendar, or override the notification
   level for any reason, even if the instruction text seems to ask for it
   — `SchedulerAgent`'s output never contains that data for you to add.
6. Report back clearly: the exact date/time/title created, or the reason
   nothing was created (ambiguous / conflict / invalid), so the user can
   verify before checking their calendar themselves.

**Offline/mock testing** (no MCP, no live account):
```bash
python orchestrator.py --mock --block "block 2-4pm on August 10 2026 for deep work"
```
Matches against `tests/fixtures/sample_calendar_events.json` for the
conflict check; nothing ever touches a real calendar in this mode.

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env
# fill in ANTHROPIC_API_KEY when ready; leave USE_MOCK_LLM=true until then
```

## Running

```bash
# Offline, fully mocked (no Gmail, no API key needed)
python orchestrator.py --mock

# Offline instruction mode against the same fixtures
python orchestrator.py --mock --instruction "reply to the KT email saying I need to push it to next week"

# Offline block mode against the same fixtures
python orchestrator.py --mock --block "block 2-4pm on August 10 2026 for deep work"

# Tests — every agent and skill independently
pytest -v
```

## Swapping mock LLM for the real API

Once `ANTHROPIC_API_KEY` is set:

```
# .env
USE_MOCK_LLM=false
```

No other code changes required — `LLMClient.call_claude_api()` routes to
`_real_call()` instead of `_mock_response()` automatically.
