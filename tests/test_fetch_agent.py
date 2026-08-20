from agents.fetch_agent import FetchAgent
from skills.gmail_client import MockGmailClient

RAW_MESSAGE = {
    "id": "msg-001",
    "thread_id": "thread-001",
    "from": "someone@example.com",
    "to": ["me@example.com"],
    "cc": [],
    "subject": "Hello",
    "body": "Hi there",
    "date": "2026-07-14T08:00:00Z",
    "labels": ["INBOX"],
}


def test_fetch_agent_normalizes_messages():
    gmail_client = MockGmailClient(fixture_messages=[RAW_MESSAGE])
    agent = FetchAgent(gmail_client)

    result = agent.run(hours=24)

    assert len(result) == 1
    email = result[0]
    assert email["id"] == "msg-001"
    assert email["sender"] == "someone@example.com"
    assert email["subject"] == "Hello"
    assert email["body"] == "Hi there"


def test_fetch_agent_handles_no_messages():
    gmail_client = MockGmailClient(fixture_messages=[])
    agent = FetchAgent(gmail_client)

    assert agent.run(hours=24) == []
