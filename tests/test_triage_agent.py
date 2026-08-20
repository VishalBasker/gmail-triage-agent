from agents.triage_agent import CATEGORIES, TriageAgent
from skills.llm_client import LLMClient

EMAIL = {
    "id": "msg-001",
    "thread_id": "thread-001",
    "sender": "someone@example.com",
    "to": ["me@example.com"],
    "cc": [],
    "subject": "Can you confirm the address?",
    "body": "Could you confirm the billing address?",
    "received_at": "2026-07-14T08:00:00Z",
    "labels": ["INBOX"],
}


def test_triage_agent_attaches_decision_with_mock_llm():
    agent = TriageAgent(LLMClient(use_mock=True))

    result = agent.run([EMAIL])

    assert len(result) == 1
    triage = result[0]["triage"]
    assert isinstance(triage["needs_reply"], bool)
    assert triage["category"] in CATEGORIES or triage["category"] == "unknown"
    assert triage["reasoning"]
    assert 0.0 <= triage["confidence"] <= 1.0


def test_triage_agent_falls_back_gracefully_on_bad_json():
    class BrokenLLMClient:
        def call_claude_api(self, **kwargs):
            return "not valid json"

    agent = TriageAgent(BrokenLLMClient())
    result = agent.run([EMAIL])

    triage = result[0]["triage"]
    assert triage["needs_reply"] is False
    assert triage["category"] == "unknown"
