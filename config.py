"""Central config: loads secrets from environment / .env, never logs them."""
import os

from dotenv import load_dotenv

load_dotenv()

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY")
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5")

# Mock mode is the safe default: it stays on unless USE_MOCK_LLM=false is set
# AND a real key is present. Flip USE_MOCK_LLM=false in .env once the real
# ANTHROPIC_API_KEY is set to switch triage/drafting over to live API calls.
USE_MOCK_LLM = os.environ.get("USE_MOCK_LLM", "true").lower() != "false" or not ANTHROPIC_API_KEY

USER_EMAIL = os.environ.get("USER_EMAIL", "sri.vishal.br@gmail.com")
