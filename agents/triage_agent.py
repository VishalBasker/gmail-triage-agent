"""Triage Agent: decides, per email, whether it needs a reply and why.

This is a judgment call that can legitimately differ per email (unlike the
skills it calls into, which are deterministic wrappers), which is why it's
modeled as an agent rather than a skill.
"""
import json

from skills.logger import log_event

CATEGORIES = [
    "actionable_request",
    "fyi_no_action",
    "newsletter_or_marketing",
    "calendar_invite",
    "automated_notification",
    "cc_only_thread",
    "spam",
]

TRIAGE_SYSTEM_PROMPT = f"""You are an email triage assistant. Given one email, decide:

1. needs_reply: true only if a direct, personal reply from the recipient is
   genuinely expected (e.g. a direct question or request). Newsletters,
   marketing, automated notifications, and pure FYI/CC threads should be
   false unless the recipient is explicitly asked to respond or act.
2. category: one of {CATEGORIES}
3. reasoning: one or two sentences explaining the decision.
4. confidence: a float between 0 and 1.

Respond with strict JSON only, no other text, in the shape:
{{"needs_reply": bool, "category": str, "reasoning": str, "confidence": float}}
"""


class TriageAgent:
    def __init__(self, llm_client):
        self.llm_client = llm_client

    def run(self, emails):
        return [{**email, "triage": self._triage_one(email)} for email in emails]

    def _triage_one(self, email):
        user_prompt = self._build_prompt(email)
        raw = self.llm_client.call_claude_api(
            system_prompt=TRIAGE_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_format="triage_json",
        )
        decision = self._parse(raw)

        log_event(
            agent="TriageAgent",
            stage="triage",
            input_summary=f"id={email['id']} subject={email['subject'][:60]!r}",
            output_summary=f"needs_reply={decision['needs_reply']} category={decision['category']}",
            reasoning=decision.get("reasoning"),
        )
        return decision

    def _build_prompt(self, email):
        return (
            f"From: {email['sender']}\n"
            f"To: {email['to']}\n"
            f"CC: {email['cc']}\n"
            f"Subject: {email['subject']}\n\n"
            f"{email['body']}"
        )

    def _parse(self, raw):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = {}

        return {
            "needs_reply": bool(data.get("needs_reply", False)),
            "category": data.get("category", "unknown"),
            "reasoning": data.get("reasoning", "LLM response was not valid JSON"),
            "confidence": float(data.get("confidence", 0.0)),
        }
