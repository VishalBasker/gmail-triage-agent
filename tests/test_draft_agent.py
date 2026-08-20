from agents.draft_agent import DraftAgent
from skills.gmail_client import MockGmailClient
from skills.llm_client import LLMClient

EMAIL_NEEDING_REPLY = {
    "id": "msg-001",
    "thread_id": "thread-001",
    "sender": "someone@example.com",
    "to": ["me@example.com"],
    "cc": [],
    "subject": "Can you confirm the address?",
    "body": "Could you confirm the billing address?",
    "received_at": "2026-07-14T08:00:00Z",
    "labels": ["INBOX"],
    "triage": {
        "needs_reply": True,
        "category": "actionable_request",
        "reasoning": "Direct question requiring a response.",
        "confidence": 0.9,
    },
}

EMAIL_NOT_NEEDING_REPLY = {
    **EMAIL_NEEDING_REPLY,
    "id": "msg-002",
    "triage": {
        "needs_reply": False,
        "category": "newsletter_or_marketing",
        "reasoning": "Bulk newsletter, no action needed.",
        "confidence": 0.95,
    },
}


def test_draft_agent_only_drafts_flagged_emails():
    gmail_client = MockGmailClient()
    agent = DraftAgent(LLMClient(use_mock=True), gmail_client, user_email="me@example.com")

    drafts = agent.run([EMAIL_NEEDING_REPLY, EMAIL_NOT_NEEDING_REPLY])

    assert len(drafts) == 1
    assert len(gmail_client.created_drafts) == 1
    draft = gmail_client.created_drafts[0]
    assert draft["thread_id"] == "thread-001"
    assert draft["to"] == "someone@example.com"
    assert draft["subject"].startswith("Re:")
    assert len(draft["body"]) > 0


def test_draft_agent_reply_subject_avoids_double_re():
    gmail_client = MockGmailClient()
    agent = DraftAgent(LLMClient(use_mock=True), gmail_client, user_email="me@example.com")

    already_re = {**EMAIL_NEEDING_REPLY, "subject": "Re: Can you confirm the address?"}
    agent.run([already_re])

    assert gmail_client.created_drafts[0]["subject"] == "Re: Can you confirm the address?"


def test_draft_with_instruction_creates_draft_bypassing_triage():
    # deliberately has no "triage" key at all -- instruction mode must not
    # depend on it
    email_without_triage = {k: v for k, v in EMAIL_NEEDING_REPLY.items() if k != "triage"}
    gmail_client = MockGmailClient()
    agent = DraftAgent(LLMClient(use_mock=True), gmail_client, user_email="me@example.com")

    draft = agent.draft_with_instruction(email_without_triage, "tell them I need one more day")

    assert draft is not None
    assert len(gmail_client.created_drafts) == 1
    assert gmail_client.created_drafts[0]["thread_id"] == "thread-001"
    assert gmail_client.created_drafts[0]["to"] == "someone@example.com"


def test_draft_with_instruction_skips_when_draft_already_exists():
    gmail_client = MockGmailClient()
    agent = DraftAgent(LLMClient(use_mock=True), gmail_client, user_email="me@example.com")

    # simulate a pre-existing draft on this thread from an earlier run
    gmail_client.create_draft(thread_id="thread-001", to="someone@example.com", subject="Re: existing", body="...")

    draft = agent.draft_with_instruction(EMAIL_NEEDING_REPLY, "push this to next week")

    assert draft is None
    # still only the one pre-existing draft -- nothing new was created
    assert len(gmail_client.created_drafts) == 1
