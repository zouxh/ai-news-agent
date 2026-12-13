"""GitHub API 客户端：搜索仓库 / Issue / 讨论，并拉取 README。"""

from __future__ import annotations

import logging
import math
import time
from typing import Any

import httpx

from .models import RawArticle
from .relevance import ai_relevance_score

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.github.com"
DEFAULT_GRAPHQL_URL = "https://api.github.com/graphql"

DISCUSSION_QUERY = """
query SearchDiscussions($q: String!, $first: Int!) {
  search(query: $q, type: DISCUSSION, first: $first) {
    nodes {
      ... on Discussion {
        title
        url
        createdAt
        body
        repository {
          nameWithOwner
          stargazerCount
        }
        comments {
          totalCount
        }
        reactions {
          totalCount
        }
      }
    }
  }
}
"""


class GitHubError(RuntimeError):
    """GitHub API 调用失败。"""


class GitHubClient:
    """对 GitHub REST / GraphQL API 的轻量封装，内置限流与重试。"""

    def __init__(
        self,
        token: str = "",
        *,
        base_url: str = DEFAULT_BASE_URL,
        graphql_url: str = DEFAULT_GRAPHQL_URL,
        timeout: float = 20.0,
        max_retries: int = 3,
    ) -> None:
        self._token = token
        self._base_url = base_url.rstrip("/")
        self._graphql_url = graphql_url
        self._max_retries = max_retries

        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ai-news-agent/0.1",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._client = httpx.Client(
            timeout=timeout,
            headers=headers,
            follow_redirects=True,
        )
        # 搜索接口有限流：认证 30 次/分钟，匿名仅 10 次/分钟。
        self._search_gap = 2.1 if token else 6.2
        self._last_search_at = 0.0

    # ------------------------------------------------------------------ 基础请求

    def __enter__(self) -> "GitHubClient":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _throttle_search(self) -> None:
        elapsed = time.monotonic() - self._last_search_at
        wait = self._search_gap - elapsed
        if wait > 0:
            time.sleep(wait)
        self._last_search_at = time.monotonic()

    def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        search: bool = False,
    ) -> httpx.Response:
        attempt = 0
        while True:
            attempt += 1
            if search:
                self._throttle_search()
            try:
                response = self._client.request(
                    method, url, params=params, json=json, headers=headers
                )
            except httpx.RequestError as exc:
                if attempt <= self._max_retries:
                    log.warning("GitHub 请求失败（%s），%.1f 秒后重试", exc, attempt * 1.5)
                    time.sleep(attempt * 1.5)
                    continue
                raise GitHubError(f"GitHub 请求失败：{exc}") from exc

            if response.status_code < 400:
                return response

            remaining = response.headers.get("x-ratelimit-remaining")
            retry_after = response.headers.get("retry-after")
            if response.status_code in (403, 429) and attempt <= self._max_retries:
                if remaining == "0" or retry_after:
                    wait = self._rate_limit_wait(
                        response.headers.get("x-ratelimit-reset"), retry_after
                    )
                    log.warning("触发 GitHub 限流，等待 %.0f 秒后重试", wait)
                    time.sleep(wait)
                    continue

            if 500 <= response.status_code < 600 and attempt <= self._max_retries:
                log.warning(
                    "GitHub 服务端错误 %s，%.1f 秒后重试",
                    response.status_code,
                    attempt * 1.5,
                )
                time.sleep(attempt * 1.5)
                continue

            body = response.text[:300].replace("\n", " ")
            raise GitHubError(f"GitHub API {response.status_code}：{body}")

    @staticmethod
    def _rate_limit_wait(reset_header: str | None, retry_after: str | None) -> float:
        if retry_after:
            try:
                return max(1.0, min(float(retry_after), 90.0))
            except ValueError:
                pass
        if reset_header:
            try:
                return max(1.0, min(float(reset_header) - time.time() + 1.0, 90.0))
            except ValueError:
                pass
        return 5.0

    def _get_json(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        search: bool = False,
    ) -> dict[str, Any]:
        response = self._request(
            "GET", f"{self._base_url}{path}", params=params, search=search
        )
        try:
            data = response.json()
        except ValueError as exc:
            raise GitHubError("GitHub API 返回了无法解析的 JSON") from exc
        if not isinstance(data, dict):
            raise GitHubError("GitHub API 返回格式异常")
        return data

    # ------------------------------------------------------------------ 搜索接口

    def search_repositories(self, query: str, per_page: int = 20) -> list[RawArticle]:
        data = self._get_json(
            "/search/repositories",
            {
                "q": query,
                "sort": "stars",
                "order": "desc",
                "per_page": max(1, min(per_page, 100)),
            },
            search=True,
        )
        return [repo_to_article(item) for item in data.get("items") or [] if item]

    def search_issues(self, query: str, per_page: int = 20) -> list[RawArticle]:
        data = self._get_json(
            "/search/issues",
            {
                "q": query,
                "sort": "reactions",
                "order": "desc",
                "per_page": max(1, min(per_page, 100)),
            },
            search=True,
        )
        return [issue_to_article(item) for item in data.get("items") or [] if item]

    def search_discussions(self, query: str, per_page: int = 20) -> list[RawArticle]:
        if not self._token:
            log.info("未配置 GITHUB_TOKEN，跳过 Discussions 搜索")
            return []
        payload = {
            "query": DISCUSSION_QUERY,
            "variables": {"q": query, "first": max(1, min(per_page, 100))},
        }
        response = self._request("POST", self._graphql_url, json=payload)
        try:
            data = response.json()
        except ValueError as exc:
            raise GitHubError("GitHub GraphQL 返回了无法解析的 JSON") from exc
        if not isinstance(data, dict):
            raise GitHubError("GitHub GraphQL 返回格式异常")
        if data.get("errors"):
            messages = "; ".join(str(err.get("message", err)) for err in data["errors"])
            log.warning("GitHub Discussions 搜索失败：%s", messages)
            return []
        nodes = ((data.get("data") or {}).get("search") or {}).get("nodes") or []
        return [discussion_to_article(node) for node in nodes if node]

    # ------------------------------------------------------------------ 详情补充

    def fetch_readme(self, repo: str, max_chars: int = 3000) -> str:
        if not repo:
            return ""
        try:
            response = self._request(
                "GET",
                f"{self._base_url}/repos/{repo}/readme",
                headers={"Accept": "application/vnd.github.raw"},
            )
        except GitHubError as exc:
            log.debug("拉取 %s 的 README 失败：%s", repo, exc)
            return ""
        return (response.text or "")[:max_chars]


# ---------------------------------------------------------------------- 数据映射


def _score(kind: str, stars: int, reactions: int, comments: int, relevance: int) -> float:
    """把不同来源的热度折算到大致可比的量级。"""
    if kind == "repo":
        base = math.log1p(max(stars, 0)) * 1.2
    else:
        base = math.log1p(max(reactions, 0)) * 1.6 + math.log1p(max(comments, 0))
    return round(base + relevance * 0.15, 3)


def repo_to_article(item: dict[str, Any]) -> RawArticle:
    full_name = str(item.get("full_name") or item.get("name") or "unknown/unknown")
    description = str(item.get("description") or "")
    topics = [str(topic) for topic in item.get("topics") or []]
    stars = int(item.get("stargazers_count") or 0)
    relevance = ai_relevance_score(" ".join([full_name, description, " ".join(topics)]))
    return RawArticle(
        id=f"repo:{full_name}",
        kind="repo",
        title=full_name,
        url=str(item.get("html_url") or f"https://github.com/{full_name}"),
        repo=full_name,
        published_at=str(item.get("created_at") or ""),
        description=description,
        stars=stars,
        language=str(item.get("language") or ""),
        topics=topics,
        score=_score("repo", stars, 0, 0, relevance),
    )


def _repo_from_api_url(url: str) -> str:
    marker = "/repos/"
    if marker in url:
        return url.split(marker, 1)[1].strip("/")
    return ""


def issue_to_article(item: dict[str, Any]) -> RawArticle:
    repo = _repo_from_api_url(str(item.get("repository_url") or ""))
    number = item.get("number") or 0
    title = str(item.get("title") or "(无标题)")
    body = str(item.get("body") or "")
    comments = int(item.get("comments") or 0)
    reactions = int((item.get("reactions") or {}).get("total_count") or 0)
    relevance = ai_relevance_score(" ".join([title, body[:2000], repo]))
    return RawArticle(
        id=f"issue:{repo}#{number}",
        kind="issue",
        title=title,
        url=str(item.get("html_url") or ""),
        repo=repo,
        published_at=str(item.get("created_at") or ""),
        description=body,
        comments=comments,
        reactions=reactions,
        score=_score("issue", 0, reactions, comments, relevance),
    )


def discussion_to_article(node: dict[str, Any]) -> RawArticle:
    repository = node.get("repository") or {}
    repo = str(repository.get("nameWithOwner") or "")
    title = str(node.get("title") or "(无标题)")
    body = str(node.get("body") or "")
    comments = int((node.get("comments") or {}).get("totalCount") or 0)
    reactions = int((node.get("reactions") or {}).get("totalCount") or 0)
    stars = int(repository.get("stargazerCount") or 0)
    relevance = ai_relevance_score(" ".join([title, body[:2000], repo]))
    url = str(node.get("url") or "")
    return RawArticle(
        id=f"discussion:{url or title}",
        kind="discussion",
        title=title,
        url=url,
        repo=repo,
        published_at=str(node.get("createdAt") or ""),
        description=body,
        stars=stars,
        comments=comments,
        reactions=reactions,
        score=_score("discussion", stars, reactions, comments, relevance),
    )
