"""Markdown 报告渲染。"""

from __future__ import annotations

import re

from .models import KIND_LABELS, AnalyzedArticle, RunMeta, format_time


def _escape(text: str) -> str:
    """转义 Markdown 表格 / 链接文本中的特殊字符。"""
    text = (text or "").replace("\\", "\\\\")
    text = text.replace("|", "\\|").replace("[", "\\[").replace("]", "\\]")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _url(url: str) -> str:
    return (url or "").replace(" ", "%20").replace("(", "%28").replace(")", "%29")


def _link(title: str, url: str) -> str:
    return f"[{_escape(title)}]({_url(url)})"


def _sort_key(item: AnalyzedArticle) -> tuple[int, float]:
    return (item.analysis.importance, item.article.score)


def _validation_line(meta: RunMeta) -> str:
    """有校验问题时在报告头部提示，避免修复过程被静默吞掉。"""
    report = (meta.validation or {}).get("analyze") or {}
    repaired = int(report.get("repaired", 0) or 0)
    dropped = int(report.get("dropped", 0) or 0)
    warnings = int(report.get("warnings", 0) or 0)
    if not (repaired or dropped or warnings):
        return ""
    return (
        f"> 校验：修复 {repaired} 处 · 丢弃 {dropped} 条 · 告警 {warnings} 条  "
    )


def render_markdown(items: list[AnalyzedArticle], meta: RunMeta) -> str:
    """把分析结果渲染为可读的中文日报。"""
    ordered = sorted(items, key=_sort_key, reverse=True)
    source_labels = "、".join(
        KIND_LABELS.get(source, source) for source in meta.sources
    ) or "GitHub"

    lines: list[str] = [
        f"# AI 热门情报日报 · {meta.until}",
        "",
        f"> 数据窗口：{meta.since} 至 {meta.until}（最近 {meta.days} 天）  ",
        f"> 数据源：GitHub Search API（{source_labels}）  ",
        f"> 条目数：{len(ordered)} · 生成时间：{meta.generated_at}  ",
        f"> 摘要方式：{'大模型（' + meta.llm_model + '）' if meta.llm_enabled else '规则抽取'}  ",
    ]
    validation_line = _validation_line(meta)
    if validation_line:
        lines.append(validation_line)
    lines.extend(["", "## 概览", ""])

    if not ordered:
        lines.extend(
            [
                "本次没有发现符合条件的新条目。可以尝试放宽 `--days`、降低 `--min-stars`，",
                "或关闭历史去重（`--no-dedupe`）后重新运行。",
                "",
            ]
        )
        return "\n".join(lines)

    lines.extend(
        [
            "| # | 标题 | 类型 | 主题 | 热度 |",
            "|---|------|------|------|------|",
        ]
    )
    for index, item in enumerate(ordered, start=1):
        article = item.article
        lines.append(
            f"| {index} | {_link(article.title, article.url)} "
            f"| {article.kind_label} | {_escape(item.analysis.topic)} "
            f"| {item.analysis.importance}/10 |"
        )

    lines.extend(["", "## 条目详情", ""])

    for index, item in enumerate(ordered, start=1):
        article = item.article
        analysis = item.analysis

        heat_parts: list[str] = []
        if article.stars:
            heat_parts.append(f"⭐ {article.stars:,}")
        if article.reactions:
            heat_parts.append(f"👍 {article.reactions:,}")
        if article.comments:
            heat_parts.append(f"💬 {article.comments:,}")
        heat = " · ".join(heat_parts) or "—"

        tags = "、".join(f"`{tag.replace('`', '')}`" for tag in analysis.tags) or "—"
        source_name = article.repo or "GitHub"

        lines.extend(
            [
                f"### {index}. {_link(article.title, article.url)}",
                "",
                f"- **类型**：{article.kind_label}",
                f"- **主题**：{_escape(analysis.topic)}",
                f"- **标签**：{tags}",
                f"- **发布时间**：{format_time(article.published_at)}",
                f"- **来源**：{_link(source_name, article.url)}",
                f"- **热度**：{heat} · 重要度 {analysis.importance}/10",
                f"- **摘要**：{analysis.summary or '（暂无摘要）'}",
                "",
                "---",
                "",
            ]
        )

    lines.append("*本报告由 AI 情报 Agent 自动生成，摘要内容仅供参考。*")
    lines.append("")
    return "\n".join(lines)
