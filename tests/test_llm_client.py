import json

from skills.llm_client import LLMClient


def test_mock_triage_json_is_valid_and_shaped_correctly():
    client = LLMClient(use_mock=True)
    raw = client.call_claude_api("triage system", "some email", response_format="triage_json")
    data = json.loads(raw)

    assert set(data.keys()) == {"needs_reply", "category", "reasoning", "confidence"}
    assert isinstance(data["needs_reply"], bool)
    assert isinstance(data["category"], str)
    assert isinstance(data["confidence"], float)


def test_mock_draft_text_is_nonempty_string():
    client = LLMClient(use_mock=True)
    raw = client.call_claude_api("draft system", "some email", response_format="draft_text")

    assert isinstance(raw, str)
    assert len(raw) > 0
