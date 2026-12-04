"""Ping the configured OpenAI-compatible endpoint and explain the outcome.

Usage (from the job-recommender folder):

    python scripts/check_llm.py

Reads the same .env as the app and never prints the key itself, so a failing
setup can be diagnosed without guessing whether the app silently fell back to
the heuristic parser.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import llm  # noqa: E402
from app.config import settings  # noqa: E402


def main() -> int:
    print(f"base_url : {settings.openai_base_url}")
    print(f"model    : {settings.openai_model}")
    if settings.openai_api_key:
        print(f"api key  : set ({len(settings.openai_api_key)} chars, value hidden)")
    else:
        print("api key  : MISSING")
        print("\nOPENAI_API_KEY is empty, so the app parses resumes with the")
        print("offline heuristic parser. Fill it in .env and run this again.")
        return 2

    try:
        result = llm.chat_json(
            "You are a health check. Reply with JSON only.",
            'Return exactly {"ok": true, "model": "<your model id>"}',
            max_tokens=300,
        )
    except Exception as exc:  # noqa: BLE001 - the point is to report anything raised
        print(f"\nFAILED: {type(exc).__name__}: {exc}")
        print(
            "\nCommon fixes:\n"
            "  401 - wrong key for this base_url (Gemini and Groq keys are not interchangeable)\n"
            "  404 - model id does not exist on this provider; fix OPENAI_MODEL\n"
            "  429 - free-tier rate limit reached; wait a minute or switch model\n"
            "  empty/JSON error - model spent the token budget on reasoning; raise max_tokens"
        )
        return 1

    print("\nOK:", json.dumps(result)[:400])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
