"""配置加载：环境变量 + .env，CLI 参数可覆盖。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

VALID_SOURCES = ("repo", "issue", "discussion")
VALID_HOOK_MODES = ("repair", "warn", "strict")


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "y", "on"}


def _env_list(name: str) -> tuple[str, ...]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return ()
    parts = re.split(r"[,，、;；]+", raw)
    return tuple(part.strip() for part in parts if part.strip())


def _env_hook_mode(name: str, default: str = "repair") -> str:
    raw = os.getenv(name, "").strip().lower()
    return raw if raw in VALID_HOOK_MODES else default


def _env_sources(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    parts = [part.strip().lower() for part in raw.split(",") if part.strip()]
    valid = tuple(part for part in parts if part in VALID_SOURCES)
    return valid or default


@dataclass
class Settings:
    # GitHub
    github_token: str = ""
    days: int = 7
    per_page: int = 20
    max_articles: int = 30
    min_stars: int = 0
    sources: tuple[str, ...] = VALID_SOURCES
    extra_queries: tuple[str, ...] = field(default_factory=tuple)

    # 详情与去重
    fetch_details: bool = True
    detail_limit: int = 12
    dedupe_history: bool = True

    # LLM
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_batch_size: int = 6
    llm_timeout: float = 60.0
    use_llm: bool = True

    # 落盘校验钩子
    hooks_enabled: bool = True
    hook_mode: str = "repair"
    summary_limit: int = 200
    banned_phrases: tuple[str, ...] = field(default_factory=tuple)

    # 其他
    output_dir: Path = Path("data")
    request_timeout: float = 20.0

    @classmethod
    def from_env(cls) -> "Settings":
        try:
            from dotenv import load_dotenv

            load_dotenv()
        except ImportError:
            pass

        return cls(
            github_token=os.getenv("GITHUB_TOKEN", "").strip(),
            days=_env_int("AI_NEWS_DAYS", 7),
            per_page=_env_int("AI_NEWS_PER_PAGE", 20),
            max_articles=_env_int("AI_NEWS_MAX_ARTICLES", 30),
            min_stars=_env_int("AI_NEWS_MIN_STARS", 0),
            sources=_env_sources("AI_NEWS_SOURCES", VALID_SOURCES),
            fetch_details=_env_bool("AI_NEWS_FETCH_DETAILS", True),
            detail_limit=_env_int("AI_NEWS_DETAIL_LIMIT", 12),
            dedupe_history=_env_bool("AI_NEWS_DEDUPE_HISTORY", True),
            llm_base_url=os.getenv(
                "LLM_BASE_URL", "https://api.openai.com/v1"
            ).strip(),
            llm_api_key=(
                os.getenv("LLM_API_KEY", "").strip()
                or os.getenv("OPENAI_API_KEY", "").strip()
            ),
            llm_model=os.getenv("LLM_MODEL", "gpt-4o-mini").strip(),
            llm_batch_size=_env_int("LLM_BATCH_SIZE", 6),
            llm_timeout=_env_float("LLM_TIMEOUT", 60.0),
            use_llm=_env_bool("AI_NEWS_USE_LLM", True),
            hooks_enabled=_env_bool("AI_NEWS_HOOKS", True),
            hook_mode=_env_hook_mode("AI_NEWS_HOOK_MODE"),
            summary_limit=_env_int("AI_NEWS_SUMMARY_LIMIT", 200),
            banned_phrases=_env_list("AI_NEWS_BANNED_PHRASES"),
            output_dir=Path(os.getenv("AI_NEWS_OUTPUT_DIR", "data")).expanduser(),
            request_timeout=_env_float("AI_NEWS_REQUEST_TIMEOUT", 20.0),
        )
