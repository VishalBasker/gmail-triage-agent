"""Thread Match Agent: given a freeform instruction (e.g. "reply to the KT
email saying I need to push it to next week") and a batch of candidate
emails, decides which single email the instruction refers to.

Unlike TriageAgent/CalendarAgent (one verdict per email), this agent makes
ONE judgment call across the whole candidate batch, since deciding "is this
ambiguous" inherently requires comparing candidates against each other, not
scoring each in isolation. Still agent-owned judgment for the same reason as
triage: two similar instructions, or two similar-looking candidate emails,
can legitimately resolve differently depending on wording.

This agent never drafts or sends anything -- it only identifies a thread.
If it can't confidently narrow to a single candidate, it reports the
ambiguity (or the lack of any match) rather than guessing.
"""
import json

from skills.logger import log_event

MATCH_SYSTEM_PROMPT = """You are an email-thread matching assistant. You will be given a
free-form instruction describing an action to take on ONE specific email,
and a list of candidate emails. Decide which single candidate (if any) the
instruction is referring to.

1. matched_email_id: the "id" of the single best-matching candidate, or null
   if you cannot confidently identify one.
2. is_ambiguous: true if two or more candidates plausibly match and you
   cannot confidently pick a single one. If true, matched_email_id must be
   null.
3. candidate_email_ids: the "id"s of all plausibly-matching candidates.
   Contains exactly one id when is_ambiguous is false and a match was found,
   two or more when is_ambiguous is true, or is empty when nothing matches.
4. confidence: a float between 0 and 1.
5. reasoning: one or two sentences explaining the decision.

Respond with strict JSON only, no other text, in the shape:
{"matched_email_id": str|null, "is_ambiguous": bool, "candidate_email_ids": [str], "confidence": float, "reasoning": str}
"""


class ThreadMatchAgent:
    def __init__(self, llm_client):
        self.llm_client = llm_client

    def run(self, instruction, candidate_emails):
        user_prompt = self._build_prompt(instruction, candidate_emails)
        raw = self.llm_client.call_claude_api(
            system_prompt=MATCH_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_format="thread_match_json",
        )
        decision = self._parse(raw, candidate_emails)

        log_event(
            agent="ThreadMatchAgent",
            stage="match",
            input_summary=f"instruction={instruction[:80]!r} candidates={len(candidate_emails)}",
            output_summary=(
                f"matched_email_id={decision['matched_email_id']} "
                f"is_ambiguous={decision['is_ambiguous']} "
                f"candidates={decision['candidate_email_ids']}"
            ),
            reasoning=decision.get("reasoning"),
        )
        return decision

    def _build_prompt(self, instruction, candidate_emails):
        candidates_block = "\n\n".join(
            f"id: {e['id']}\n"
            f"sender: {e['sender']}\n"
            f"subject: {e['subject']}\n"
            f"snippet: {e['body'][:200]}"
            for e in candidate_emails
        )
        return f"Instruction: {instruction}\n\nCandidate emails:\n\n{candidates_block}"

    def _parse(self, raw, candidate_emails):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = {}

        valid_ids = {e["id"] for e in candidate_emails}

        matched_email_id = data.get("matched_email_id")
        if matched_email_id not in valid_ids:
            matched_email_id = None

        candidate_email_ids = [cid for cid in data.get("candidate_email_ids", []) if cid in valid_ids]

        return {
            "matched_email_id": matched_email_id,
            "is_ambiguous": bool(data.get("is_ambiguous", False)),
            "candidate_email_ids": candidate_email_ids,
            "confidence": float(data.get("confidence", 0.0)),
            "reasoning": data.get("reasoning", "LLM response was not valid JSON"),
        }
