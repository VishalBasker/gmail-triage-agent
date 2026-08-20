"""Fetch Agent: retrieves recent emails via the Gmail skill and normalizes them
into the schema every downstream agent expects.
"""
from datetime import datetime, timedelta, timezone

from skills.logger import log_event


class FetchAgent:
    def __init__(self, gmail_client):
        self.gmail_client = gmail_client

    def run(self, hours=24):
        since = datetime.now(timezone.utc) - timedelta(hours=hours)
        raw_messages = self.gmail_client.list_recent_messages(since=since)
        normalized = [self._normalize(m) for m in raw_messages]

        log_event(
            agent="FetchAgent",
            stage="fetch",
            input_summary=f"since={since.isoformat()}",
            output_summary=f"{len(normalized)} messages fetched",
        )
        return normalized

    def _normalize(self, raw):
        return {
            "id": raw["id"],
            "thread_id": raw.get("thread_id", raw["id"]),
            "sender": raw.get("from", ""),
            "to": raw.get("to", []),
            "cc": raw.get("cc", []),
            "subject": raw.get("subject", ""),
            "body": raw.get("body", ""),
            "received_at": raw.get("date"),
            "labels": raw.get("labels", []),
        }
