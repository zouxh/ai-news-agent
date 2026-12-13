"""分析模块：调用 OpenAI 兼容接口生成主题、标签、摘要与重要度。"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from typing import Any, Sequence

import httpx

from .models import Analysis, AnalyzedArticle, RawArticle
from .relevance import ai_match_terms, ai_relevance_score

log = logging.getLogger(__name__)

SUMMARY_LIMIT = 200
DEFAULT_TAGS = ["AI"]

SYSTEM_PROMPT = (
    "你是一名资深 AI 技术情报分析师。"
    "你的任务是从 GitHub 最近的热门条目中提炼高价值信息。\n"
    "要求：\n"
    "1. 只基于给定内容分析，不要编造事实。\n"
    "2. 输出必须是严格的 JSON，不要包含 Markdown 代码块或额外解释。\n"
    "3. 所有面向读者的字段使用简体中文（专有名词可保留英文）。\n"
    "4. summary 不超过 200 个字符，说明条目是什么、解决什么问题或主要亮点，避免空话。"
)


class AnalyzerError(RuntimeError):
    """分析接口调用失败。"""


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def truncate_summary(text: str, limit: int = SUMMARY_LIMIT) -> str:
    """压缩空白并保证长度不超过 limit 个字符。"""
    text = _collapse(text)
    if len(text) <= limit:
        return text
    clipped = text[: limit - 1].rstrip("，。；、,. ;:：")
    return clipped + "…"


def _clip(text: str, limit: int) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


_SECTION_RE = re.compile(r"^#{1,6}\s+(.+?)\s*$", re.MULTILINE)
_PREFERRED_SECTIONS = (
    "what's wrong",
    "what is wrong",
    "problem statement",
    "problem",
    "feature description",
    "description",
    "summary",
    "motivation",
    "proposed solution",
    "model information",
    "background",
    "背景",
    "问题",
    "描述",
    "需求",
    "功能",
    "简介",
)


def _markdown_to_text(text: str) -> str:
    """去掉 Issue 模板里的勾选项、标题符号与链接语法。"""
    text = re.sub(r"```.*?```", " ", text or "", flags=re.DOTALL)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"^\s*[-*]\s*\[[ xX]\].*$", " ", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*[-*+]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*\d+\.\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^#{1,6}\s+", " ", text, flags=re.MULTILINE)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    return _collapse(text)


def _extract_main_section(text: str) -> str:
    """优先提取 Issue 模板中的正文小节，跳过 Preflight/Prerequisites。"""
    matches = list(_SECTION_RE.finditer(text or ""))
    for index, match in enumerate(matches):
        heading = match.group(1).strip().lower()
        if not any(key in heading for key in _PREFERRED_SECTIONS):
            continue
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        section = text[start:end].strip()
        if section:
            return section
    return text or ""


def _fallback_topic(article: RawArticle) -> str:
    if article.topics:
        first = article.topics[0].replace("_", "-").strip()
        special = {
            "llm": "LLM",
            "ai": "AI",
            "nlp": "NLP",
            "rag": "RAG",
            "mcp": "MCP",
            "gpt": "GPT",
            "aigc": "AIGC",
        }
        topic = special.get(first.lower(), first.replace("-", " ").title())
        if topic:
            return topic[:30]

    terms = ai_match_terms(f"{article.title} {article.description}")
    if terms:
        term = terms[0]
        return term.upper() if term.isascii() else term[:30]
    return "AI"


def _fallback_tags(article: RawArticle) -> list[str]:
    tags: list[str] = []
    for tag in list(article.topics) + ai_match_terms(
        f"{article.title} {article.description[:1000]}"
    ):
        tag = _collapse(str(tag))
        if not tag or tag.lower() in {item.lower() for item in tags}:
            continue
        tags.append(tag[:24])
        if len(tags) >= 5:
            break
    return tags or list(DEFAULT_TAGS)


def _fallback_importance(article: RawArticle) -> int:
    relevance = ai_relevance_score(f"{article.title} {article.description[:2000]}")
    if article.kind == "repo":
        heat = math.log1p(max(article.stars, 0))
    else:
        heat = math.log1p(max(article.reactions, 0)) * 1.5 + math.log1p(
            max(article.comments, 0)
        )
    value = 4 + min(4.0, heat) + min(2.0, relevance * 0.3)
    return max(1, min(10, int(round(value))))


def rule_based_analysis(article: RawArticle) -> Analysis:
    """没有可用大模型时的兜底分析，保证流程始终可产出结果。"""
    raw_source = article.description or article.readme
    source = _markdown_to_text(_extract_main_section(raw_source))
    if not source:
        source = f"{article.title}（{article.kind_label}，来自 {article.repo or 'GitHub'}）"
    return Analysis(
        topic=_fallback_topic(article),
        tags=_fallback_tags(article),
        summary=truncate_summary(source),
        importance=_fallback_importance(article),
        generated_by="rule",
    )


class Analyzer:
    """批量分析条目。支持任意 OpenAI 兼容的 chat/completions 接口。"""

    def __init__(
        self,
        *,
        api_key: str = "",
        base_url: str = "https://api.openai.com/v1",
        model: str = "gpt-4o-mini",
        batch_size: int = 6,
        timeout: float = 60.0,
        enabled: bool = True,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.batch_size = max(1, batch_size)
        self.timeout = timeout
        self.enabled = enabled and bool(api_key)
        self._json_mode = True
        self._client = httpx.Client(timeout=timeout)

    # ------------------------------------------------------------------ 生命周期

    def __enter__(self) -> "Analyzer":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    @property
    def endpoint(self) -> str:
        return f"{self.base_url}/chat/completions"

    # ------------------------------------------------------------------ 对外入口

    def analyze_many(self, articles: Sequence[RawArticle]) -> list[AnalyzedArticle]:
        if not self.enabled:
            if articles:
                log.warning("未启用大模型分析，使用规则摘要（可通过 LLM_API_KEY 配置）")
            return [
                AnalyzedArticle(article=article, analysis=rule_based_analysis(article))
                for article in articles
            ]

        results: list[AnalyzedArticle] = []
        total = len(articles)
        for start in range(0, total, self.batch_size):
            chunk = list(articles[start : start + self.batch_size])
            log.info(
                "分析进度：%d-%d / %d", start + 1, start + len(chunk), total
            )
            results.extend(self._analyze_batch(chunk))
        return results

    # ------------------------------------------------------------------ 单批分析

    def _analyze_batch(self, articles: Sequence[RawArticle]) -> list[AnalyzedArticle]:
        payload = {
            "articles": [self._article_payload(article) for article in articles]
        }
        user_prompt = (
            "下面是 GitHub 上最近采集到的 AI 相关条目，请逐条分析。\n"
            '返回 JSON：{"items":[{"id":"条目标识","topic":"中文主题",'
            '"tags":["关键词"],"summary":"中文摘要","importance":7}]}\n'
            "importance 为 1-10 的整数，综合热度与技术价值评分。\n\n"
            + json.dumps(payload, ensure_ascii=False, indent=2)
        )
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]

        try:
            content = self._chat(messages)
            parsed_items = _parse_items(content)
        except AnalyzerError as exc:
            log.warning("本批分析失败，使用规则摘要兜底：%s", exc)
            return [
                AnalyzedArticle(article=article, analysis=rule_based_analysis(article))
                for article in articles
            ]

        by_id: dict[str, dict[str, Any]] = {}
        for item in parsed_items:
            item_id = str(item.get("id") or "")
            if item_id:
                by_id[item_id] = item

        analyzed: list[AnalyzedArticle] = []
        for article in articles:
            item = by_id.get(article.id)
            if item is None:
                analyzed.append(
                    AnalyzedArticle(
                        article=article, analysis=rule_based_analysis(article)
                    )
                )
            else:
                analyzed.append(
                    AnalyzedArticle(
                        article=article,
                        analysis=self._clean_analysis(item, article),
                    )
                )
        return analyzed

    @staticmethod
    def _article_payload(article: RawArticle) -> dict[str, Any]:
        return {
            "id": article.id,
            "kind": article.kind_label,
            "title": article.title,
            "repo": article.repo,
            "published_at": article.published_at,
            "stars": article.stars,
            "comments": article.comments,
            "reactions": article.reactions,
            "topics": article.topics,
            "description": _clip(_collapse(article.description), 800),
            "readme": _clip(_collapse(article.readme), 800),
        }

    def _clean_analysis(
        self, item: dict[str, Any], article: RawArticle
    ) -> Analysis:
        summary = truncate_summary(str(item.get("summary") or ""))
        if not summary:
            summary = rule_based_analysis(article).summary

        topic = _collapse(str(item.get("topic") or ""))[:30]
        if not topic:
            topic = _fallback_topic(article)

        raw_tags = item.get("tags") or []
        if isinstance(raw_tags, str):
            raw_tags = re.split(r"[,，、;；\s]+", raw_tags)
        tags: list[str] = []
        if isinstance(raw_tags, list):
            for tag in raw_tags:
                cleaned = _collapse(str(tag))
                if cleaned and cleaned not in tags:
                    tags.append(cleaned[:24])
                if len(tags) >= 6:
                    break
        if not tags:
            tags = _fallback_tags(article)

        try:
            importance = int(round(float(item.get("importance", 5))))
        except (TypeError, ValueError):
            importance = _fallback_importance(article)
        importance = max(1, min(10, importance))

        return Analysis(
            topic=topic,
            tags=tags,
            summary=summary,
            importance=importance,
            generated_by="llm",
        )

    # ------------------------------------------------------------------ HTTP 调用

    def _chat(self, messages: list[dict[str, str]]) -> str:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.3,
            "max_tokens": 4096,
        }

        last_error = ""
        for attempt in range(1, 4):
            if self._json_mode:
                payload["response_format"] = {"type": "json_object"}
            else:
                payload.pop("response_format", None)

            try:
                response = self._client.post(
                    self.endpoint, headers=headers, json=payload
                )
            except httpx.HTTPError as exc:
                last_error = str(exc)
                if attempt < 3:
                    time.sleep(attempt * 1.5)
                    continue
                raise AnalyzerError(f"LLM 请求失败：{exc}") from exc

            if response.status_code == 400 and self._json_mode:
                # 部分 OpenAI 兼容服务不支持 response_format，降级重试。
                log.info("分析接口不支持 JSON 模式，改用普通文本模式")
                self._json_mode = False
                continue

            if response.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                wait = attempt * 2.0
                log.warning(
                    "分析接口返回 %s，%.1f 秒后重试", response.status_code, wait
                )
                time.sleep(wait)
                continue

            if response.status_code >= 400:
                body = response.text[:300].replace("\n", " ")
                raise AnalyzerError(f"LLM API {response.status_code}：{body}")

            try:
                data = response.json()
            except ValueError as exc:
                raise AnalyzerError("LLM 返回了无法解析的 JSON") from exc

            choices = data.get("choices") or []
            if not choices:
                raise AnalyzerError("LLM 返回结果缺少 choices")
            message = choices[0].get("message") or {}
            content = message.get("content")
            if isinstance(content, list):
                content = "".join(
                    part.get("text", "")
                    for part in content
                    if isinstance(part, dict)
                )
            if not content:
                raise AnalyzerError("LLM 返回内容为空")
            return str(content)

        raise AnalyzerError(last_error or "LLM 调用失败")


def _parse_items(content: str) -> list[dict[str, Any]]:
    """从模型输出中提取条目数组，兼容代码块、前后缀文本等格式。"""
    text = (content or "").strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()

    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        raise AnalyzerError(f"无法从模型输出中解析 JSON：{text[:120]}")

    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise AnalyzerError(f"模型输出不是合法 JSON：{exc}") from exc

    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get("items")
        if items is None and "summary" in data:
            items = [data]
    else:
        items = []

    if not isinstance(items, list):
        raise AnalyzerError("模型输出缺少 items 数组")
    return [item for item in items if isinstance(item, dict)]
