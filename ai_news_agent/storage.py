"""本地存储：原始 JSON、分析 JSON / Markdown，以及历史去重状态。"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import fields
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence, TypeVar

from .models import AnalyzedArticle, RawArticle, RunMeta, utc_now_iso
from .report import render_markdown

log = logging.getLogger(__name__)


def _slug() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def _write_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, path)


def _dump_json(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def write_raw(
    articles: Sequence[RawArticle], meta: RunMeta, path: Path
) -> Path:
    payload = {
        "meta": meta.to_dict(),
        "count": len(articles),
        "items": [article.to_dict() for article in articles],
    }
    _write_atomic(path, _dump_json(payload))
    return path


def save_raw(
    articles: Sequence[RawArticle], meta: RunMeta, output_dir: Path
) -> Path:
    return write_raw(articles, meta, output_dir / "raw" / f"ai-news-raw-{_slug()}.json")


T = TypeVar("T")


def _dataclass_kwargs(cls: type[T], data: Any) -> dict[str, Any]:
    """只保留数据类认识的字段，兼容旧版本或手工编辑的 JSON。"""
    if not isinstance(data, dict):
        return {}
    allowed = {field.name for field in fields(cls)}
    return {key: value for key, value in data.items() if key in allowed}


def load_raw(path: Path) -> tuple[list[RawArticle], RunMeta | None]:
    """读取 save_raw 生成的原始数据；也兼容纯条目数组。"""
    data = json.loads(path.read_text(encoding="utf-8"))

    if isinstance(data, list):
        items = data
        meta_data: Any = None
    elif isinstance(data, dict):
        items = data.get("items") or []
        meta_data = data.get("meta")
    else:
        raise ValueError("原始数据格式不正确：应为对象或数组")

    if not isinstance(items, list):
        raise ValueError("原始数据格式不正确：items 应为数组")

    articles: list[RawArticle] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            articles.append(RawArticle(**_dataclass_kwargs(RawArticle, item)))
        except TypeError as exc:
            raise ValueError(f"原始数据条目格式错误：{exc}") from exc

    meta: RunMeta | None = None
    if isinstance(meta_data, dict):
        try:
            meta = RunMeta(**_dataclass_kwargs(RunMeta, meta_data))
        except TypeError:
            meta = None
    return articles, meta


def load_analysis(path: Path) -> tuple[list[AnalyzedArticle], RunMeta | None]:
    """读取 save_analysis 生成的分析 JSON，用于离线校验。"""
    data = json.loads(path.read_text(encoding="utf-8"))

    if isinstance(data, list):
        items = data
        meta_data: Any = None
    elif isinstance(data, dict):
        items = data.get("items") or []
        meta_data = data.get("meta")
    else:
        raise ValueError("分析数据格式不正确：应为对象或数组")

    if not isinstance(items, list):
        raise ValueError("分析数据格式不正确：items 应为数组")

    analyzed: list[AnalyzedArticle] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            analyzed.append(AnalyzedArticle.from_dict(item))
        except TypeError as exc:
            raise ValueError(f"分析条目格式错误：{exc}") from exc

    meta: RunMeta | None = None
    if isinstance(meta_data, dict):
        try:
            meta = RunMeta(**_dataclass_kwargs(RunMeta, meta_data))
        except TypeError:
            meta = None
    return analyzed, meta


def write_analysis(
    items: Sequence[AnalyzedArticle],
    meta: RunMeta,
    json_path: Path,
    markdown_path: Path,
) -> tuple[Path, Path]:
    payload = {
        "meta": meta.to_dict(),
        "count": len(items),
        "items": [item.to_dict() for item in items],
    }
    _write_atomic(json_path, _dump_json(payload))
    _write_atomic(markdown_path, render_markdown(list(items), meta))
    return json_path, markdown_path


def save_analysis(
    items: Sequence[AnalyzedArticle], meta: RunMeta, output_dir: Path
) -> tuple[Path, Path]:
    slug = _slug()
    return write_analysis(
        items,
        meta,
        output_dir / "reports" / f"ai-news-{slug}.json",
        output_dir / "reports" / f"ai-news-{slug}.md",
    )


class SeenStore:
    """记录已分析过的条目，避免定时任务重复输出。"""

    def __init__(self, path: Path, keep_days: int = 30) -> None:
        self.path = path
        self.keep_days = keep_days
        self._entries: dict[str, str] = {}

    def load(self) -> "SeenStore":
        if not self.path.exists():
            return self
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("读取历史去重状态失败，将重新开始：%s", exc)
            return self
        if isinstance(data, dict):
            self._entries = {
                str(key): str(value)
                for key, value in data.items()
                if isinstance(key, str)
            }
        return self

    def prune(self) -> "SeenStore":
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=self.keep_days)
        ).date().isoformat()
        self._entries = {
            key: seen_at
            for key, seen_at in self._entries.items()
            if seen_at >= cutoff
        }
        return self

    def __contains__(self, article_id: str) -> bool:
        return article_id in self._entries

    def mark(self, article_ids: Sequence[str]) -> "SeenStore":
        today = datetime.now(timezone.utc).date().isoformat()
        for article_id in article_ids:
            self._entries[article_id] = today
        return self

    def save(self) -> None:
        _write_atomic(self.path, _dump_json(self._entries))
        log.debug("历史去重状态已保存：%s", self.path)


def default_meta(
    *,
    days: int,
    since: str,
    until: str,
    sources: Sequence[str],
    queries: Sequence[str],
    llm_enabled: bool,
    llm_model: str,
) -> RunMeta:
    return RunMeta(
        generated_at=utc_now_iso(),
        days=days,
        since=since,
        until=until,
        sources=list(sources),
        queries=list(queries),
        llm_enabled=llm_enabled,
        llm_model=llm_model if llm_enabled else "",
    )
