"""落盘前的数据钩子：格式校验、内容校验与自动修复。

两个阶段：

- ``collect``：采集结果写入原始 JSON 之前，校验标题、来源仓库、链接、类型等字段；
- ``analyze``：分析结果写入报告之前，校验摘要长度、夸张用语、主题、标签、重要度。

三种模式（默认 ``repair``）：

- ``repair``：能修的问题自动修（截断、替换、规则兜底），修不了的条目丢弃；
- ``warn``：只记录问题，不修改任何数据；
- ``strict``：出现 ``error`` 级问题直接抛 :class:`HookError`，终止本次运行。
"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Sequence
from urllib.parse import urlsplit

from .analyzer import rule_based_analysis, truncate_summary
from .models import Analysis, AnalyzedArticle, RawArticle

if TYPE_CHECKING:
    from .config import Settings

log = logging.getLogger(__name__)

ERROR = "error"
WARNING = "warning"
HOOK_MODES = ("repair", "warn", "strict")
VALID_KINDS = ("repo", "issue", "discussion")
STAGE_LABELS = {"collect": "采集", "analyze": "分析"}

MAX_TITLE_CHARS = 300
MAX_BODY_CHARS = 20000
MAX_TOPIC_CHARS = 30
MAX_TAG_CHARS = 24
MAX_TAGS = 6

# 夸张、营销类用语：大模型摘要里出现时视为口吻失实。
DEFAULT_BANNED_PHRASES: tuple[str, ...] = (
    "遥遥领先",
    "功能强大",
    "强大无比",
    "史上最强",
    "最强",
    "顶级",
    "极致",
    "完美",
    "革命性",
    "颠覆性",
    "颠覆",
    "吊打",
    "碾压",
    "秒杀",
    "神器",
    "一键搞定",
    "史无前例",
    "game-changing",
    "revolutionary",
    "world-class",
    "best-in-class",
    "unrivaled",
)

# 自动修复时的中性替换；没有映射的词会触发规则摘要兜底。
NEUTRAL_REPLACEMENTS: dict[str, str] = {
    "遥遥领先": "较为领先",
    "功能强大": "功能较完整",
    "强大无比": "能力较强",
    "史上最强": "较强",
    "最强": "较强",
    "顶级": "主流",
    "极致": "较优",
    "完美": "较好",
    "革命性": "有较大变化",
    "颠覆性": "有较大影响",
    "颠覆": "改变",
    "吊打": "优于",
    "碾压": "优于",
    "秒杀": "优于",
    "神器": "工具",
    "一键搞定": "简化操作",
    "史无前例": "较为少见",
    "game-changing": "notable",
    "revolutionary": "novel",
    "world-class": "solid",
    "best-in-class": "competitive",
    "unrivaled": "strong",
}

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


class HookError(RuntimeError):
    """严格模式下校验未通过。"""


@dataclass
class HookIssue:
    """一条校验问题。"""

    stage: str
    level: str
    field: str
    message: str
    article_id: str = ""
    repaired: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class HookReport:
    """一次校验的汇总结果，会写入 JSON 的 ``meta.validation``。"""

    stage: str
    checked: int = 0
    kept: int = 0
    dropped: int = 0
    repaired: int = 0
    issues: list[HookIssue] = field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for issue in self.issues if issue.level == ERROR)

    @property
    def warning_count(self) -> int:
        return sum(1 for issue in self.issues if issue.level == WARNING)

    def add(
        self,
        level: str,
        field_name: str,
        message: str,
        article_id: str = "",
        *,
        repaired: bool = False,
    ) -> None:
        self.issues.append(
            HookIssue(
                stage=self.stage,
                level=level,
                field=field_name,
                message=message,
                article_id=article_id,
                repaired=repaired,
            )
        )
        if repaired:
            self.repaired += 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "checked": self.checked,
            "kept": self.kept,
            "dropped": self.dropped,
            "repaired": self.repaired,
            "errors": self.error_count,
            "warnings": self.warning_count,
            "issues": [issue.to_dict() for issue in self.issues],
        }


@dataclass(frozen=True)
class HookPolicy:
    """校验策略，从 :class:`Settings` 构建，便于单独测试。"""

    enabled: bool = True
    mode: str = "repair"
    summary_limit: int = 200
    summary_min: int = 8
    banned_phrases: tuple[str, ...] = DEFAULT_BANNED_PHRASES

    @classmethod
    def from_settings(cls, settings: "Settings") -> "HookPolicy":
        mode = (getattr(settings, "hook_mode", "repair") or "repair").strip().lower()
        if mode not in HOOK_MODES:
            mode = "repair"
        extra = tuple(getattr(settings, "banned_phrases", ()) or ())
        phrases = tuple(dict.fromkeys(DEFAULT_BANNED_PHRASES + extra))
        return cls(
            enabled=bool(getattr(settings, "hooks_enabled", True)),
            mode=mode,
            summary_limit=max(20, int(getattr(settings, "summary_limit", 200))),
            banned_phrases=phrases,
        )


# --------------------------------------------------------------------- 采集校验


def run_raw_hooks(
    articles: Sequence[RawArticle], policy: HookPolicy
) -> tuple[list[RawArticle], HookReport]:
    """校验原始条目；``repair`` 模式下修复或丢弃不合格条目。"""
    items = list(articles)
    report = HookReport(stage="collect", checked=len(items))

    if not policy.enabled:
        report.kept = len(items)
        return items, report

    kept: list[RawArticle] = []
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()

    for article in items:
        ref = _article_ref(article)

        # 来源仓库缺失时可以先从链接推导，避免直接判死。
        if policy.mode == "repair" and not _text(article.repo):
            derived = _repo_from_url(article.url)
            if derived:
                article.repo = derived
                report.add(
                    WARNING,
                    "repo",
                    f"来源仓库为空，已从链接推导为 {derived}",
                    ref,
                    repaired=True,
                )

        structural = _structural_problems(article)
        for field_name, message in structural:
            report.add(ERROR, field_name, message, ref)

        if structural:
            if policy.mode == "warn":
                kept.append(article)
            else:
                report.dropped += 1
            continue

        id_key = _text(article.id).lower()
        url_key = _text(article.url).lower()
        if id_key in seen_ids or url_key in seen_urls:
            report.add(ERROR, "id", "重复条目（id 或链接已出现）", ref)
            if policy.mode == "warn":
                kept.append(article)
            else:
                report.dropped += 1
            continue
        seen_ids.add(id_key)
        seen_urls.add(url_key)

        _check_raw_fields(article, policy, report, ref)
        kept.append(article)

    report.kept = len(kept)
    _log_report(report)
    _raise_if_strict(report, policy)
    return kept, report


def _structural_problems(article: RawArticle) -> list[tuple[str, str]]:
    problems: list[tuple[str, str]] = []
    if not _text(article.id):
        problems.append(("id", "缺少条目标识 id"))
    if not _text(article.title):
        problems.append(("title", "缺少标题"))
    if not _text(article.kind):
        problems.append(("kind", "缺少条目类型 kind"))
    elif article.kind not in VALID_KINDS:
        problems.append(("kind", f"未知条目类型：{article.kind}"))
    if not _text(article.url):
        problems.append(("url", "缺少来源链接 url"))
    elif not _valid_url(article.url):
        problems.append(("url", f"来源链接格式不合法：{article.url[:80]}"))
    if not _text(article.repo):
        problems.append(("repo", "缺少来源仓库 repo"))
    return problems


def _check_raw_fields(
    article: RawArticle, policy: HookPolicy, report: HookReport, ref: str
) -> None:
    repair = policy.mode == "repair"

    title = _collapse(article.title)
    if len(title) > MAX_TITLE_CHARS:
        report.add(
            WARNING,
            "title",
            f"标题过长（{len(title)} > {MAX_TITLE_CHARS} 字）",
            ref,
            repaired=repair,
        )
        if repair:
            title = title[:MAX_TITLE_CHARS]
    if repair:
        article.title = title

    if not _text(article.published_at):
        report.add(WARNING, "published_at", "缺少发布时间", ref)
    elif not _valid_time(article.published_at):
        report.add(
            WARNING,
            "published_at",
            f"发布时间格式不合法：{article.published_at[:40]}",
            ref,
        )

    oversized = []
    if len(article.description or "") > MAX_BODY_CHARS:
        oversized.append("description")
    if len(article.readme or "") > MAX_BODY_CHARS:
        oversized.append("readme")
    for field_name in oversized:
        report.add(
            WARNING,
            field_name,
            f"{field_name} 超过 {MAX_BODY_CHARS} 字符，已截断",
            ref,
            repaired=repair,
        )
        if repair:
            setattr(article, field_name, getattr(article, field_name)[:MAX_BODY_CHARS])

    for field_name in ("stars", "comments", "reactions"):
        value = getattr(article, field_name)
        if isinstance(value, int) and value < 0:
            report.add(
                WARNING,
                field_name,
                f"{field_name} 为负数（{value}），已重置为 0",
                ref,
                repaired=repair,
            )
            if repair:
                setattr(article, field_name, 0)


# --------------------------------------------------------------------- 分析校验


def run_analysis_hooks(
    items: Sequence[AnalyzedArticle], policy: HookPolicy
) -> tuple[list[AnalyzedArticle], HookReport]:
    """校验分析结果；``repair`` 模式下修复摘要、主题、标签与重要度。"""
    entries = list(items)
    report = HookReport(stage="analyze", checked=len(entries))

    if not policy.enabled:
        report.kept = len(entries)
        return entries, report

    kept: list[AnalyzedArticle] = []
    seen: set[str] = set()

    for item in entries:
        ref = _article_ref(item.article)
        if ref in seen:
            report.add(ERROR, "id", "重复的分析条目，已丢弃", ref)
            report.dropped += 1
            continue
        seen.add(ref)

        _check_summary(item, policy, report, ref)
        _check_topic(item, policy, report, ref)
        _check_tags(item, policy, report, ref)
        _check_importance(item, policy, report, ref)
        kept.append(item)

    report.kept = len(kept)
    _log_report(report)
    _raise_if_strict(report, policy)
    return kept, report


def _check_summary(
    item: AnalyzedArticle, policy: HookPolicy, report: HookReport, ref: str
) -> None:
    article = item.article
    analysis = item.analysis
    repair = policy.mode == "repair"
    summary = _collapse(analysis.summary)

    if not summary:
        _fallback_summary(article, analysis, policy, report, ref, "摘要为空")
        return
    if len(summary) < policy.summary_min:
        _fallback_summary(
            article,
            analysis,
            policy,
            report,
            ref,
            f"摘要过短（{len(summary)} 字）",
        )
        return

    if len(summary) > policy.summary_limit:
        report.add(
            ERROR,
            "summary",
            f"摘要超长（{len(summary)} > {policy.summary_limit} 字）",
            ref,
            repaired=repair,
        )
        if repair:
            summary = truncate_summary(summary, policy.summary_limit)

    if repair:
        analysis.summary = summary

    hits = _banned_hits(summary, policy.banned_phrases)
    if hits:
        report.add(
            ERROR,
            "summary",
            f"摘要含夸张用语：{'、'.join(hits)}",
            ref,
            repaired=repair,
        )
        if repair:
            neutral = _neutralize(summary, policy.banned_phrases)
            if _banned_hits(neutral, policy.banned_phrases):
                _fallback_summary(article, analysis, policy, report, ref)
                return
            analysis.summary = neutral
            summary = neutral

    if analysis.generated_by == "llm" and not _has_cjk(summary):
        report.add(WARNING, "summary", "摘要不含中文，建议人工检查", ref)


def _fallback_summary(
    article: RawArticle,
    analysis: Analysis,
    policy: HookPolicy,
    report: HookReport,
    ref: str,
    reason: str | None = None,
) -> None:
    repair = policy.mode == "repair"
    if reason:
        report.add(ERROR, "summary", reason, ref, repaired=repair)
    if not repair:
        return
    fallback = rule_based_analysis(article)
    analysis.summary = fallback.summary
    analysis.generated_by = "rule"
    if len(analysis.summary) < policy.summary_min:
        report.add(WARNING, "summary", "规则摘要同样过短，建议人工补充", ref)


def _check_topic(
    item: AnalyzedArticle, policy: HookPolicy, report: HookReport, ref: str
) -> None:
    analysis = item.analysis
    repair = policy.mode == "repair"
    topic = _collapse(analysis.topic)

    if not topic:
        report.add(ERROR, "topic", "主题为空", ref, repaired=repair)
        if repair:
            analysis.topic = rule_based_analysis(item.article).topic
        return

    if len(topic) > MAX_TOPIC_CHARS:
        report.add(
            WARNING,
            "topic",
            f"主题过长（{len(topic)} > {MAX_TOPIC_CHARS} 字），已截断",
            ref,
            repaired=repair,
        )
        topic = topic[:MAX_TOPIC_CHARS]
    if repair:
        analysis.topic = topic


def _check_tags(
    item: AnalyzedArticle, policy: HookPolicy, report: HookReport, ref: str
) -> None:
    analysis = item.analysis
    repair = policy.mode == "repair"
    raw_tags = analysis.tags if isinstance(analysis.tags, list) else []

    cleaned: list[str] = []
    for tag in raw_tags:
        text = _collapse(str(tag))
        if not text:
            continue
        if len(text) > MAX_TAG_CHARS:
            report.add(
                WARNING,
                "tags",
                f"标签过长：{text[:16]}…",
                ref,
                repaired=repair,
            )
            text = text[:MAX_TAG_CHARS]
        if text.lower() in {existing.lower() for existing in cleaned}:
            continue
        cleaned.append(text)

    if len(cleaned) > MAX_TAGS:
        report.add(
            WARNING,
            "tags",
            f"标签过多（{len(cleaned)} 个），仅保留前 {MAX_TAGS} 个",
            ref,
            repaired=repair,
        )
        cleaned = cleaned[:MAX_TAGS]

    if not cleaned:
        report.add(ERROR, "tags", "标签为空", ref, repaired=repair)
        if repair:
            cleaned = rule_based_analysis(item.article).tags

    if repair:
        analysis.tags = cleaned


def _check_importance(
    item: AnalyzedArticle, policy: HookPolicy, report: HookReport, ref: str
) -> None:
    analysis = item.analysis
    repair = policy.mode == "repair"

    try:
        importance = int(round(float(analysis.importance)))
    except (TypeError, ValueError):
        importance = None

    if importance is None:
        report.add(ERROR, "importance", "重要度不是数字", ref, repaired=repair)
        if repair:
            analysis.importance = rule_based_analysis(item.article).importance
        return

    if importance < 1 or importance > 10:
        report.add(
            ERROR,
            "importance",
            f"重要度越界（{importance}），应为 1-10",
            ref,
            repaired=repair,
        )
        importance = max(1, min(10, importance))

    if repair:
        analysis.importance = importance


# --------------------------------------------------------------------- 工具函数


def _text(value: Any) -> str:
    return str(value or "").strip()


def _collapse(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _article_ref(article: RawArticle) -> str:
    return _text(article.id or article.url or article.title) or "unknown"


def _valid_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _valid_time(text: str) -> bool:
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _repo_from_url(url: str) -> str:
    try:
        parts = [part for part in urlsplit(url).path.split("/") if part]
    except ValueError:
        return ""
    if len(parts) >= 2:
        return f"{parts[0]}/{parts[1]}"
    return ""


def _has_cjk(text: str) -> bool:
    return bool(_CJK_RE.search(text or ""))


def _banned_hits(text: str, phrases: Sequence[str]) -> list[str]:
    lowered = (text or "").lower()
    return [phrase for phrase in phrases if phrase.lower() in lowered]


def _neutralize(text: str, phrases: Sequence[str]) -> str:
    result = text or ""
    for phrase in sorted(phrases, key=len, reverse=True):
        replacement = NEUTRAL_REPLACEMENTS.get(phrase)
        if not replacement:
            continue
        flags = re.IGNORECASE if phrase.isascii() else 0
        result = re.sub(re.escape(phrase), replacement, result, flags=flags)
    return _collapse(result)


def _log_report(report: HookReport, *, sample: int = 20) -> None:
    label = STAGE_LABELS.get(report.stage, report.stage)
    for issue in report.issues[:sample]:
        level = logging.ERROR if issue.level == ERROR else logging.WARNING
        target = f" {issue.article_id}" if issue.article_id else ""
        log.log(level, "校验[%s] %s%s：%s", label, issue.field, target, issue.message)
    remaining = len(report.issues) - sample
    if remaining > 0:
        log.warning("校验[%s] 还有 %d 条问题未逐条打印", label, remaining)

    log.info(
        "校验[%s]：检查 %d 条，保留 %d 条，修复 %d 处，丢弃 %d 条，"
        "错误 %d / 告警 %d",
        label,
        report.checked,
        report.kept,
        report.repaired,
        report.dropped,
        report.error_count,
        report.warning_count,
    )


def _raise_if_strict(report: HookReport, policy: HookPolicy) -> None:
    if policy.mode != "strict" or not report.error_count:
        return
    label = STAGE_LABELS.get(report.stage, report.stage)
    first = next(
        (issue for issue in report.issues if issue.level == ERROR), None
    )
    detail = f"：{first.field} {first.message}" if first else ""
    raise HookError(
        f"{label}校验未通过（{report.error_count} 个错误）{detail}；"
        "如需自动修复请使用 --hook-mode repair"
    )
