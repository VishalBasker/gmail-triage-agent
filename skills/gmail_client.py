"""Gmail skill: the fixed contract every agent codes against.

Design note: Gmail I/O in this project goes through the Gmail MCP server,
not a standalone Python HTTP client. MCP tools (list/get messages, create
draft) are only invocable from inside a Claude Code session — a bare
`python orchestrator.py` process cannot call them itself. So:

  - GmailClient defines the interface every agent depends on.
  - MockGmailClient fulfils it from fixture data, for fully offline testing.
  - MCPFedGmailClient fulfils it during a *live* run: the orchestrating
    Claude Code agent calls the real MCP tools directly, feeds the raw
    messages in via `feed_messages`, runs the pipeline, then reads back
    `get_pending_drafts()` and calls the MCP create-draft tool for each one.
    This class itself never makes a network call — it's just the seam
    between "MCP tool output" and "pipeline input".

Only list/get-message and create-draft are ever used. No send, delete, or
label-modify tool is called anywhere in this codebase.

`has_existing_draft` supports instruction mode's duplicate-draft check (see
agents/draft_agent.py's draft_with_instruction): in a live run the
orchestrating session must first call the real list-drafts MCP tool and
feed matching thread ids in via `feed_existing_draft_thread_ids` — this
class has no way to see drafts created in a previous session on its own.
"""


class GmailClient:
    def list_recent_messages(self, since):
        raise NotImplementedError

    def create_draft(self, thread_id, to, subject, body):
        raise NotImplementedError

    def has_existing_draft(self, thread_id):
        raise NotImplementedError


class MockGmailClient(GmailClient):
    """Offline client backed by fixture data. Used by tests and --mock runs."""

    def __init__(self, fixture_messages=None):
        self.fixture_messages = fixture_messages or []
        self.created_drafts = []

    def list_recent_messages(self, since):
        return self.fixture_messages

    def create_draft(self, thread_id, to, subject, body):
        draft = {
            "draft_id": f"mock-draft-{len(self.created_drafts) + 1}",
            "thread_id": thread_id,
            "to": to,
            "subject": subject,
            "body": body,
        }
        self.created_drafts.append(draft)
        return draft

    def has_existing_draft(self, thread_id):
        return any(d["thread_id"] == thread_id for d in self.created_drafts)


class MCPFedGmailClient(GmailClient):
    """Live client: data is pushed in by the orchestrating Claude Code agent
    after it calls the real Gmail MCP tools. See module docstring.
    """

    def __init__(self):
        self._messages = []
        self._pending_drafts = []
        self._existing_draft_thread_ids = set()

    def feed_messages(self, messages):
        self._messages = messages

    def feed_existing_draft_thread_ids(self, thread_ids):
        self._existing_draft_thread_ids = set(thread_ids)

    def list_recent_messages(self, since):
        return self._messages

    def create_draft(self, thread_id, to, subject, body):
        draft = {"thread_id": thread_id, "to": to, "subject": subject, "body": body}
        self._pending_drafts.append(draft)
        return draft

    def get_pending_drafts(self):
        return self._pending_drafts

    def has_existing_draft(self, thread_id):
        return thread_id in self._existing_draft_thread_ids
