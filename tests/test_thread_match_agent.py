import json

from agents.thread_match_agent import ThreadMatchAgent
from skills.llm_client import LLMClient

CANDIDATES = [
    {
        "id": "mock-match-1",
        "thread_id": "thread-kt",
        "sender": "sibi@vendorco.com",
        "to": ["me@example.com"],
        "cc": [],
        "subject": "Knowledge Transfer Session",
        "body": "We'd like to schedule a KT session for the ETL pipeline.",
        "received_at": "2026-07-20T06:37:17Z",
        "labels": ["INBOX"],
    },
    {
        "id": "msg-other",
        "thread_id": "thread-other",
        "sender": "newsletter@example.com",
        "to": ["me@example.com"],
        "cc": [],
        "subject": "Weekly digest",
        "body": "Here's what happened this week.",
        "received_at": "2026-07-20T05:00:00Z",
        "labels": ["INBOX"],
    },
]


class FixedLLMClient:
    """Returns whatever thread_match_json payload the test configures."""

    def __init__(self, payload):
        self.payload = payload

    def call_claude_api(self, **kwargs):
        return json.dumps(self.payload)


def test_thread_match_agent_confident_single_match_with_mock_llm():
    agent = ThreadMatchAgent(LLMClient(use_mock=True))

    result = agent.run("reply to the KT email saying I need to push it to next week", CANDIDATES)

    # mock LLM always proposes id "mock-match-1", which is a real candidate here
    assert result["matched_email_id"] == "mock-match-1"
    assert result["is_ambiguous"] is False
    assert result["candidate_email_ids"] == ["mock-match-1"]
    assert 0.0 <= result["confidence"] <= 1.0
    assert result["reasoning"]


def test_thread_match_agent_reports_ambiguity_without_guessing():
    llm_client = FixedLLMClient(
        {
            "matched_email_id": None,
            "is_ambiguous": True,
            "candidate_email_ids": ["mock-match-1", "msg-other"],
            "confidence": 0.4,
            "reasoning": "Two candidates could plausibly match the vague description.",
        }
    )
    agent = ThreadMatchAgent(llm_client)

    result = agent.run("reply to that email about the meeting", CANDIDATES)

    assert result["matched_email_id"] is None
    assert result["is_ambiguous"] is True
    assert sorted(result["candidate_email_ids"]) == ["mock-match-1", "msg-other"]


def test_thread_match_agent_reports_no_match_found():
    llm_client = FixedLLMClient(
        {
            "matched_email_id": None,
            "is_ambiguous": False,
            "candidate_email_ids": [],
            "confidence": 0.9,
            "reasoning": "None of the candidates relate to the instruction at all.",
        }
    )
    agent = ThreadMatchAgent(llm_client)

    result = agent.run("reply to the invoice from Acme Corp", CANDIDATES)

    assert result["matched_email_id"] is None
    assert result["is_ambiguous"] is False
    assert result["candidate_email_ids"] == []


def test_thread_match_agent_ignores_hallucinated_ids_not_in_candidates():
    """If the LLM invents an id that isn't a real candidate, it must not be
    trusted as a match -- this is the guardrail against acting on a
    fabricated thread id."""
    llm_client = FixedLLMClient(
        {
            "matched_email_id": "totally-made-up-id",
            "is_ambiguous": False,
            "candidate_email_ids": ["totally-made-up-id"],
            "confidence": 0.95,
            "reasoning": "Confident match.",
        }
    )
    agent = ThreadMatchAgent(llm_client)

    result = agent.run("reply to the KT email", CANDIDATES)

    assert result["matched_email_id"] is None
    assert result["candidate_email_ids"] == []


def test_thread_match_agent_falls_back_gracefully_on_bad_json():
    class BrokenLLMClient:
        def call_claude_api(self, **kwargs):
            return "not valid json"

    agent = ThreadMatchAgent(BrokenLLMClient())
    result = agent.run("reply to the KT email", CANDIDATES)

    assert result["matched_email_id"] is None
    assert result["is_ambiguous"] is False
    assert result["candidate_email_ids"] == []
