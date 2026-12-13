"""采集编排：构造查询、过滤 AI 相关性、去重、排序并补充详情。"""

from __future__ import annotations

import logging
from typing import Iterable, Sequence

from .github_client import GitHubClient
from .models import RawArticle
from .relevance import ai_match_terms, is_ai_related

log = logging.getLogger(__name__)

REPO_QUERIES: tuple[str, ...] = (
    "AI created:>={since}",
    "LLM created:>={since}",
    '"large language model" created:>={since}',
    '"machine learning" created:>={since}',
    '"artificial intelligence" created:>={since}',
    "AI agent created:>={since}",
)

ISSUE_QUERIES: tuple[str, ...] = (
    "AI in:title,body is:issue created:>={since}",
    "LLM in:title,body is:issue created:>={since}",
    '"large language model" in:title,body is:issue created:>={since}',
    '"artificial intelligence" in:title,body is:issue created:>={since}',
    "AI agent in:title,body is:issue created:>={since}",
)

DISCUSSION_QUERIES: tuple[str, ...] = (
    "AI created:>={since}",
    "LLM created:>={since}",
    '"artificial intelligence" created:>={since}',
)


def build_queries(
    kind: str,
    since: str,
    *,
    min_stars: int = 0,
    extra_queries: Sequence[str] = (),
) -> list[str]:
    """为某类数据源生成搜索语句。额外的自定义查询只追加到仓库搜索。"""
    templates = {
        "repo": REPO_QUERIES,
        "issue": ISSUE_QUERIES,
        "discussion": DISCUSSION_QUERIES,
    }.get(kind)
    if templates is None:
        raise ValueError(f"未知数据源：{kind}")

    queries: list[str] = []
    for template in templates:
        query = template.format(since=since)
        if kind == "repo" and min_stars > 0:
            query += f" stars:>={min_stars}"
        queries.append(query)

    if kind == "repo":
        for raw_query in extra_queries:
            query = raw_query.strip()
            if not query:
                continue
            if "created:" not in query:
                query += f" created:>={since}"
            if min_stars > 0 and "stars:" not in query:
                query += f" stars:>={min_stars}"
            queries.append(query)
    return queries


def _relevance_text(article: RawArticle) -> str:
    return " ".join(
        [
            article.title,
            article.repo,
            " ".join(article.topics),
            article.description[:4000],
        ]
    )


def _passes_ai_filter(article: RawArticle) -> bool:
    """仓库看标题/描述/话题；Issue/讨论要求更强信号，避免正文顺带提到的噪声。"""
    if article.kind == "repo":
        return is_ai_related(_relevance_text(article))

    if ai_match_terms(article.title):
        return True

    body_terms = set(ai_match_terms(article.description[:4000]))
    if len(body_terms) >= 3:
        return True
    # 位于 AI 项目下的 Issue，正文至少要有相关信号才保留。
    if ai_match_terms(article.repo) and body_terms:
        return True
    return False


def collect(
    client: GitHubClient,
    *,
    sources: Sequence[str],
    since: str,
    per_page: int,
    max_articles: int,
    min_stars: int = 0,
    extra_queries: Sequence[str] = (),
    fetch_details: bool = True,
    detail_limit: int = 12,
) -> tuple[list[RawArticle], list[str]]:
    """采集条目并返回（排序后的条目列表，实际使用的查询语句）。"""
    searchers = {
        "repo": client.search_repositories,
        "issue": client.search_issues,
        "discussion": client.search_discussions,
    }

    found: dict[str, RawArticle] = {}
    seen_urls: set[str] = set()
    used_queries: list[str] = []

    # 去重数据源列表，避免重复消耗搜索额度。
    unique_sources = list(dict.fromkeys(sources))

    for kind in unique_sources:
        searcher = searchers.get(kind)
        if searcher is None:
            log.warning("忽略未知数据源：%s", kind)
            continue
        for query in build_queries(
            kind, since, min_stars=min_stars, extra_queries=extra_queries
        ):
            used_queries.append(query)
            log.info("搜索 %s：%s", kind, query)
            try:
                batch = searcher(query, per_page=per_page)
            except Exception as exc:  # 单个查询失败不应中断整体采集
                log.warning("查询失败，已跳过：%s（%s）", query, exc)
                continue

            for article in batch:
                if not article.title or not article.url:
                    continue
                if min_stars and article.kind == "repo" and article.stars < min_stars:
                    continue
                if not _passes_ai_filter(article):
                    continue
                url_key = article.url.lower()
                if article.id in found or url_key in seen_urls:
                    continue
                found[article.id] = article
                seen_urls.add(url_key)

    ranked = _select_ranked(found.values(), unique_sources, max_articles)
    selected_counts: dict[str, int] = {}
    for article in ranked:
        selected_counts[article.kind] = selected_counts.get(article.kind, 0) + 1

    log.info(
        "采集完成：过滤去重后 %d 条，选取 %d 条（%s）",
        len(found),
        len(ranked),
        "，".join(
            f"{kind} {selected_counts.get(kind, 0)} 条" for kind in unique_sources
        )
        or "无数据",
    )

    if fetch_details and detail_limit > 0:
        _enrich_details(client, ranked, detail_limit)

    return ranked, used_queries


def _select_ranked(
    articles: Iterable[RawArticle], sources: Sequence[str], limit: int
) -> list[RawArticle]:
    """按数据源配额选取条目，避免某一类（通常是仓库）挤占全部名额。"""
    grouped: dict[str, list[RawArticle]] = {}
    for article in articles:
        grouped.setdefault(article.kind, []).append(article)

    for items in grouped.values():
        items.sort(key=lambda article: (article.score, article.published_at), reverse=True)

    active = [kind for kind in sources if grouped.get(kind)]
    if not active:
        return []

    base, remainder = divmod(limit, len(active))
    selected: list[RawArticle] = []
    leftovers: list[RawArticle] = []
    for index, kind in enumerate(active):
        quota = base + (1 if index < remainder else 0)
        quota = max(1, quota)
        items = grouped[kind]
        selected.extend(items[:quota])
        leftovers.extend(items[quota:])

    if len(selected) < limit:
        leftovers.sort(
            key=lambda article: (article.score, article.published_at), reverse=True
        )
        selected.extend(leftovers[: limit - len(selected)])

    selected.sort(key=lambda article: (article.score, article.published_at), reverse=True)
    return selected[:limit]


def _enrich_details(
    client: GitHubClient, articles: Iterable[RawArticle], limit: int
) -> None:
    """为排名靠前的仓库补充 README，提升摘要质量。"""
    enriched = 0
    for article in list(articles)[:limit]:
        if article.kind != "repo" or not article.repo:
            continue
        readme = client.fetch_readme(article.repo)
        if readme:
            article.readme = readme
            enriched += 1
    if enriched:
        log.info("已为 %d 个仓库补充 README 内容", enriched)
