"""Draft Agent: writes a reply for each email flagged needs_reply and saves
it as a Gmail DRAFT only, via the Gmail skill. Never sends anything.

draft_with_instruction() is instruction mode's entry point (see
orchestrator.run_instruction_mode): given ONE specific email and a
freeform instruction from the user, it drafts a reply following that
instruction instead of triage's fixed generic-reply prompt, and bypasses
the needs_reply gate entirely -- the user's explicit instruction is its own
authorization. It still only ever creates an unsent Gmail draft, and skips
creating one if a draft already exists on that thread (checked via
gmail_client.has_existing_draft) so repeated invocations don't pile up
duplicates.
"""
from skills.logger import log_event

DRAFT_SYSTEM_PROMPT = """You are drafting an email reply on behalf of {user_email}.

Tone: consistently professional and neutral, regardless of the sender's tone.
Keep it concise. Only reference facts present in the original email thread —
do not invent commitments, dates, or information not given.
Output only the reply body text. No subject line, no preamble, no explanation.
"""

INSTRUCTION_DRAFT_SYSTEM_PROMPT = """You are drafting an email reply on behalf of {user_email}.

Follow this specific instruction for what the reply should say:
{instruction}

Tone: consistently professional and neutral, regardless of the sender's tone.
Keep it concise. Only reference facts present in the original email thread,
plus whatever the instruction itself directs — do not invent commitments,
dates, or information beyond that.
Output only the reply body text. No subject line, no preamble, no explanation.
"""


class DraftAgent:
    def __init__(self, llm_client, gmail_client, user_email):
        self.llm_client = llm_client
        self.gmail_client = gmail_client
        self.user_email = user_email

    def run(self, triaged_emails):
        drafts = []
        for email in triaged_emails:
            if not email["triage"]["needs_reply"]:
                continue

            body = self._draft_reply(email)
            draft = self.gmail_client.create_draft(
                thread_id=email["thread_id"],
                to=email["sender"],
                subject=self._reply_subject(email["subject"]),
                body=body,
            )
            drafts.append(draft)

            log_event(
                agent="DraftAgent",
                stage="draft",
                input_summary=f"id={email['id']} category={email['triage']['category']}",
                output_summary=f"draft created ({len(body)} chars)",
            )
        return drafts

    def draft_with_instruction(self, email, instruction):
        """Instruction-mode drafting for a single, already-matched email.
        Returns None (and creates nothing) if a draft already exists on
        this thread. Never gated on triage -- see module docstring.
        """
        if self.gmail_client.has_existing_draft(email["thread_id"]):
            log_event(
                agent="DraftAgent",
                stage="instruction_draft",
                input_summary=f"id={email['id']} instruction={instruction[:80]!r}",
                output_summary="skipped: existing draft already found on this thread",
            )
            return None

        body = self._draft_reply_with_instruction(email, instruction)
        draft = self.gmail_client.create_draft(
            thread_id=email["thread_id"],
            to=email["sender"],
            subject=self._reply_subject(email["subject"]),
            body=body,
        )

        log_event(
            agent="DraftAgent",
            stage="instruction_draft",
            input_summary=f"id={email['id']} instruction={instruction[:80]!r}",
            output_summary=f"draft created ({len(body)} chars)",
        )
        return draft

    def _draft_reply_with_instruction(self, email, instruction):
        system_prompt = INSTRUCTION_DRAFT_SYSTEM_PROMPT.format(
            user_email=self.user_email, instruction=instruction
        )
        user_prompt = f"From: {email['sender']}\nSubject: {email['subject']}\n\n{email['body']}"
        return self.llm_client.call_claude_api(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_format="draft_text",
        )

    def _reply_subject(self, subject):
        return subject if subject.lower().startswith("re:") else f"Re: {subject}"

    def _draft_reply(self, email):
        system_prompt = DRAFT_SYSTEM_PROMPT.format(user_email=self.user_email)
        user_prompt = (
            f"From: {email['sender']}\n"
            f"Subject: {email['subject']}\n\n"
            f"{email['body']}\n\n"
            f"Triage category: {email['triage']['category']}\n"
            f"Triage reasoning: {email['triage']['reasoning']}"
        )
        return self.llm_client.call_claude_api(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_format="draft_text",
        )
