"""Environment-driven settings with a tiny dependency-free .env loader."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
STATIC_DIR = Path(__file__).resolve().parent / "static"


def load_dotenv(path: Path | None = None) -> None:
    """Read KEY=VALUE pairs from .env without letting it override real env vars."""
    env_file = path or (ROOT / ".env")
    if not env_file.exists():
        return
    try:
        lines = env_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_dotenv()


def _flag(name: str, default: str = "1") -> bool:
    return os.getenv(name, default).strip().lower() not in {"0", "false", "no", "off", ""}


_UPPER_WORDS = {"oss", "moe", "llm", "ai", "api"}


def model_label(model: str) -> str:
    """Human label for a model id: 'gemini-3.5-flash-lite' -> 'Gemini 3.5 Flash-Lite'."""
    raw = (model or "").split("/")[-1].strip()
    if not raw:
        return "AI"
    parts: list[str] = []
    for token in raw.replace("_", "-").split("-"):
        low = token.lower()
        if not low:
            continue
        if low == "gpt":
            parts.append("GPT")
        elif low in _UPPER_WORDS:
            parts.append(low.upper())
        elif low[0].isdigit():
            if parts and parts[-1] == "GPT":
                parts[-1] = f"GPT-{low}"  # gpt-4o -> GPT-4o
            elif re.fullmatch(r"\d+(?:\.\d+)?[bkm]", low):
                parts.append(low.upper())  # 20b -> 20B
            else:
                parts.append(low)
        else:
            parts.append(token[0].upper() + token[1:])
    return " ".join(parts) or raw


@dataclass(frozen=True)
class Settings:
    openai_api_key: str
    openai_model: str
    openai_base_url: str
    apify_token: str
    linkedin_actor: str
    naukri_actor: str
    apify_timeout: float
    default_limit: int
    max_limit: int
    http_timeout: float
    max_upload_mb: int
    use_sample_fallback: bool
    use_public_feed: bool
    feed_timeout: float
    feed_cache_seconds: int
    upstream_daily_cap: int
    llm_cache_seconds: int
    admin_token: str

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            openai_model=os.getenv("OPENAI_MODEL", "gpt-4o").strip(),
            openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip(),
            apify_token=os.getenv("APIFY_TOKEN", "").strip(),
            linkedin_actor=os.getenv(
                "APIFY_LINKEDIN_ACTOR", "curious_coder~linkedin-jobs-scraper"
            ).strip(),
            naukri_actor=os.getenv("APIFY_NAUKRI_ACTOR", "memo23~naukri-scraper").strip(),
            # Actor runs are slow (30-120s); the sync endpoint needs more room than
            # the file-upload timeout, so this is configured separately.
            apify_timeout=float(os.getenv("APIFY_TIMEOUT", "240")),
            default_limit=int(os.getenv("DEFAULT_JOB_LIMIT", "40")),
            max_limit=int(os.getenv("MAX_JOB_LIMIT", "120")),
            http_timeout=float(os.getenv("HTTP_TIMEOUT", "90")),
            max_upload_mb=int(os.getenv("MAX_UPLOAD_MB", "8")),
            use_sample_fallback=_flag("USE_SAMPLE_FALLBACK", "1"),
            use_public_feed=_flag("USE_PUBLIC_FEED", "1"),
            feed_timeout=float(os.getenv("FEED_TIMEOUT", "8")),
            feed_cache_seconds=int(os.getenv("FEED_CACHE_SECONDS", "600")),
            # Total paid upstream calls (LLM + Apify) allowed per UTC day across all
            # clients. 0 disables the cap. The per-IP limiter handles individual
            # abusers; this bounds the aggregate bill on the free instance.
            upstream_daily_cap=int(os.getenv("UPSTREAM_DAILY_CAP", "500")),
            # Identical LLM prompts are served from memory for this long, so
            # repeat calls cost nothing and do not count against the cap.
            llm_cache_seconds=int(os.getenv("LLM_CACHE_SECONDS", "3600")),
            # Token for the /admin/activity page. Empty (the default) leaves the
            # page switched off, so a deployment without it exposes nothing.
            admin_token=os.getenv("ADMIN_TOKEN", "").strip(),
        )

    @property
    def llm_enabled(self) -> bool:
        return bool(self.openai_api_key)

    @property
    def model_label(self) -> str:
        """What the UI may claim, given the configured endpoint: falls back honestly."""
        return model_label(self.openai_model) if self.llm_enabled else "Built-in parser"

    @property
    def model_inline(self) -> str:
        """Same label, but worded to sit inside a sentence."""
        return self.model_label if self.llm_enabled else "a built-in parser"

    @property
    def model_parsing(self) -> str:
        return f"{self.model_label} parsing" if self.llm_enabled else "Offline parsing"

    @property
    def apify_enabled(self) -> bool:
        return bool(self.apify_token)

    @property
    def apify_actors(self) -> dict[str, str]:
        """Only the actors that are actually enabled."""
        actors = {"linkedin": self.linkedin_actor, "naukri": self.naukri_actor}
        return {name: actor for name, actor in actors.items() if actor}


settings = Settings.from_env()
