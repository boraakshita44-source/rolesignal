"""Point .env at a free OpenAI-compatible provider, or back at OpenAI.

    python scripts/set_llm_provider.py gemini            # Google AI Studio free tier
    python scripts/set_llm_provider.py groq              # Groq free tier
    python scripts/set_llm_provider.py gemini --model gemini-3.8-flash
    python scripts/set_llm_provider.py --show

Only OPENAI_BASE_URL and OPENAI_MODEL are rewritten. OPENAI_API_KEY and every
other line stay untouched, and no secret is ever printed.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"

PROVIDERS: dict[str, tuple[str, str]] = {
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "gemini-3.5-flash-lite"),
    "groq": ("https://api.groq.com/openai/v1", "openai/gpt-oss-20b"),
    "openai": ("https://api.openai.com/v1", "gpt-4o"),
}

HEADER = "# --- Model endpoint (any OpenAI-compatible provider) -----------------------"


def _read_lines(path: Path) -> list[str]:
    if not path.exists():
        raise SystemExit(f"{path} not found; copy .env.example to .env first.")
    return path.read_text(encoding="utf-8").splitlines()


def _set(lines: list[str], key: str, value: str) -> list[str]:
    """Replace the first KEY= line in place, or append one."""
    for index, raw in enumerate(lines):
        stripped = raw.strip()
        if stripped.startswith("#") or "=" not in stripped:
            continue
        if stripped.split("=", 1)[0].strip() == key:
            lines[index] = f"{key}={value}"
            return lines
    lines.append(f"{key}={value}")
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("provider", nargs="?", choices=sorted(PROVIDERS))
    parser.add_argument("--model", help="override the model id for this provider")
    parser.add_argument("--show", action="store_true", help="show current endpoint and model")
    args = parser.parse_args()

    lines = _read_lines(ENV_FILE)
    current = {}
    for raw in lines:
        stripped = raw.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            k, v = stripped.split("=", 1)
            current.setdefault(k.strip(), v.strip().strip('"').strip("'"))

    if args.show or not args.provider:
        print(f"OPENAI_BASE_URL={current.get('OPENAI_BASE_URL', '(unset)')}")
        print(f"OPENAI_MODEL={current.get('OPENAI_MODEL', '(unset)')}")
        key = current.get("OPENAI_API_KEY", "")
        print(f"OPENAI_API_KEY={'set' if key else 'MISSING'}")
        if current.get("OPENAI_API_KEY", "").strip():
            print(f"key length: {len(key)} chars (value hidden)")
        print("providers:", ", ".join(sorted(PROVIDERS)))
        return 0

    base_url, model = PROVIDERS[args.provider]
    model = args.model or model

    lines = _set(lines, "OPENAI_BASE_URL", base_url)
    lines = _set(lines, "OPENAI_MODEL", model)
    body = "\n".join(lines).rstrip() + "\n"

    if HEADER not in body:
        body = HEADER + "\n" + body
    ENV_FILE.write_text(body, encoding="utf-8")

    print(f"provider : {args.provider}")
    print(f"base_url : {base_url}")
    print(f"model    : {model}")
    print("\nNext: put the key in .env as OPENAI_API_KEY=..., then run")
    print("      python scripts/check_llm.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
