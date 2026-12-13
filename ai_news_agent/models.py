"""Agent 内部使用的数据模型。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

KIND_LABELS = {
    "repo": "仓库",
    "issue": "Issue",
    "discussion": "讨论",
}


def utc_now_iso() -> str:
    """返回当前 UTC 时间，格式与 GitHub API 保持一致。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def format_time(iso_text: str) -> str:
    """把 ISO-8601 时间格式化为便于阅读的 UTC 时间。"""
    if not iso_text:
        return "未知"
    try:
        parsed = datetime.fromisoformat(iso_text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except ValueError:
        return iso_text


@dataclass
class RawArticle:
    """从 GitHub 采集到的一条原始条目（仓库 / Issue / 讨论）。"""

    id: str
    kind: str
    title: str
    url: str
    repo: str = ""
    published_at: str = ""
    description: str = ""
    stars: int = 0
    comments: int = 0
    reactions: int = 0
    language: str = ""
    topics: list[str] = field(default_factory=list)
    score: float = 0.0
    readme: str = ""

    @property
    def kind_label(self) -> str:
        return KIND_LABELS.get(self.kind, self.kind)

    @property
    def source_label(self) -> str:
        return self.repo or self.url

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Analysis:
    """大模型（或规则兜底）对单条条目给出的分析结果。"""

    topic: str
    tags: list[str] = field(default_factory=list)
    summary: str = ""
    importance: int = 5
    generated_by: str = "rule"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AnalyzedArticle:
    article: RawArticle
    analysis: Analysis

    def to_dict(self) -> dict[str, Any]:
        return {
            "article": self.article.to_dict(),
            "analysis": self.analysis.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AnalyzedArticle":
        return cls(
            article=RawArticle(**data.get("article", {})),
            analysis=Analysis(**data.get("analysis", {})),
        )


@dataclass
class RunMeta:
    """一次运行的基础信息，会写入 JSON 与 Markdown。"""

    generated_at: str
    days: int
    since: str
    until: str
    sources: list[str] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    llm_enabled: bool = False
    llm_model: str = ""
    validation: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
