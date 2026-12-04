"""Thin OpenAI chat-completions client.

Deliberately uses plain HTTP instead of the vendor SDK so the project is not
pinned to an SDK release, and so self-hosted OpenAI-compatible endpoints work by
setting OPENAI_BASE_URL.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from typing import Any

import httpx

from . import upstream
from .config import settings


class LLMUnavailable(RuntimeError):
    """Raised when the model cannot be reached or returns an unusable payload."""


def enabled() -> bool:
    return settings.llm_enabled


def _endpoint() -> str:
    return settings.openai_base_url.rstrip("/") + "/chat/completions"


# --------------------------------------------------------------------------- #
# Identical-prompt cache.
#
# Resume parsing, gap analysis and roadmaps all re-send the same prompts over and
# over (same resume, same target role). Caching the completed prompt means a
# repeat costs nothing: it neither hits the network nor counts against the daily
# upstream cap. The key is the full request payload, so a changed prompt or a
# different model is a cache miss.
# --------------------------------------------------------------------------- #

# key -> (timestamp, raw completion content)
_LLM_CACHE: dict[str, tuple[float, str]] = {}
_LLM_CACHE_LOCK = threading.Lock()


def _cache_key(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _post(payload: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
    if not settings.llm_enabled:
        raise LLMUnavailable("OPENAI_API_KEY is not set")

    headers = {
        "Authorization": f"Bearer {settings.openai_api_key}",
        "Content-Type": "application/json",
    }
    last_error = "unknown error"
    for attempt in range(3):
        try:
            response = httpx.post(
                _endpoint(),
                json=payload,
                headers=headers,
                timeout=timeout or settings.http_timeout,
            )
            if response.status_code in (408, 429) or response.status_code >= 500:
                last_error = f"HTTP {response.status_code}: {response.text[:200]}"
                time.sleep(1.5 * (attempt + 1))
                continue
            if response.status_code >= 400:
                raise LLMUnavailable(
                    f"HTTP {response.status_code}: {response.text[:300]}"
                )
            return response.json()
        except httpx.HTTPError as exc:  # network timeouts, DNS, resets
            last_error = f"{type(exc).__name__}: {exc}"
            time.sleep(1.5 * (attempt + 1))
    raise LLMUnavailable(last_error)


def chat(
    system: str,
    user: str,
    *,
    json_mode: bool = False,
    temperature: float = 0.2,
    max_tokens: int = 1600,
) -> str:
    payload: dict[str, Any] = {
        "model": settings.openai_model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    # Cache hit: no network call, no charge against the daily cap.
    key = _cache_key(payload)
    ttl = settings.llm_cache_seconds
    with _LLM_CACHE_LOCK:
        entry = _LLM_CACHE.get(key)
        if entry is not None and entry[0] + ttl > time.time():
            return entry[1]

    # A real network call is a paid call: charge the shared daily budget. If the
    # cap is exhausted, raise so callers can fall back (parse) or 503 (board).
    if not upstream.charge_call():
        raise upstream.UpstreamLimitReached(
            "Daily upstream-call cap reached; try again after the next UTC day."
        )

    data = _post(payload)
    try:
        content = data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMUnavailable(f"unexpected completion shape: {exc}") from exc

    with _LLM_CACHE_LOCK:
        _LLM_CACHE[key] = (time.time(), content)
        # Bound the cache: keep at most 256 distinct prompts, oldest first.
        if len(_LLM_CACHE) > 256:
            for cache_key, _ in sorted(_LLM_CACHE.items(), key=lambda item: item[1][0])[
                : len(_LLM_CACHE) - 256
            ]:
                _LLM_CACHE.pop(cache_key, None)
    return content


_JSON_BLOCK = re.compile(r"\{.*\}", re.DOTALL)


def extract_json(text: str) -> dict[str, Any]:
    """Parse JSON out of a model reply, tolerating fences and surrounding prose."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z]*\s*", "", cleaned)
        cleaned = re.sub(r"```\s*$", "", cleaned).strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        match = _JSON_BLOCK.search(cleaned)
        if not match:
            raise LLMUnavailable("model reply contained no JSON object")
        try:
            parsed = json.loads(match.group(0))
        except json.JSONDecodeError as exc:
            raise LLMUnavailable(f"invalid JSON from model: {exc}") from exc
    if not isinstance(parsed, dict):
        raise LLMUnavailable("model returned a non-object JSON value")
    return parsed


def chat_json(
    system: str,
    user: str,
    *,
    temperature: float = 0.1,
    max_tokens: int = 1800,
) -> dict[str, Any]:
    return extract_json(
        chat(system, user, json_mode=True, temperature=temperature, max_tokens=max_tokens)
    )
