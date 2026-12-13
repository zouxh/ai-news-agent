from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ai_news_agent.analyzer import (
    SUMMARY_LIMIT,
    Analyzer,
    _parse_items,
    rule_based_analysis,
    truncate_summary,
)
from ai_news_agent.cli import main
from ai_news_agent.collector import _passes_ai_filter, _select_ranked, build_queries
from ai_news_agent.config import Settings
from ai_news_agent.github_client import issue_to_article, repo_to_article
from ai_news_agent.hooks import (
    HookError,
    HookPolicy,
    run_analysis_hooks,
    run_raw_hooks,
)
from ai_news_agent.models import Analysis, AnalyzedArticle, RawArticle, RunMeta
from ai_news_agent.relevance import ai_match_terms, is_ai_related
from ai_news_agent.report import render_markdown
from ai_news_agent.storage import SeenStore, load_raw, save_analysis, save_raw


class RelevanceTest(unittest.TestCase):
    def test_matches_ai_terms(self) -> None:
        for text in (
            "A new LLM agent framework",
            "OpenAI releases GPT-5",
            "面向大模型的多模态推理",
            "Fine-tuning Stable Diffusion",
        ):
            self.assertTrue(is_ai_related(text), text)

    def test_rejects_false_positives(self) -> None:
        for text in ("Awesome rain pictures", "Mail server setup", "Trail map"):
            self.assertFalse(is_ai_related(text), text)

    def test_scores_distinct_terms(self) -> None:
        terms = ai_match_terms("LLM agent built on an LLM")
        self.assertIn("llm", terms)
        self.assertIn("agent", terms)
        self.assertEqual(len(terms), len(set(terms)))


class MappingTest(unittest.TestCase):
    def test_repo_mapping(self) -> None:
        article = repo_to_article(
            {
                "full_name": "acme/ai-agent",
                "html_url": "https://github.com/acme/ai-agent",
                "created_at": "2026-12-10T08:00:00Z",
                "description": "An LLM agent framework",
                "stargazers_count": 1234,
                "topics": ["llm", "agents"],
                "language": "Python",
            }
        )
        self.assertEqual(article.id, "repo:acme/ai-agent")
        self.assertEqual(article.kind, "repo")
        self.assertEqual(article.stars, 1234)
        self.assertGreater(article.score, 0)

    def test_issue_mapping(self) -> None:
        article = issue_to_article(
            {
                "number": 42,
                "title": "AI infra weekly",
                "html_url": "https://github.com/acme/tools/issues/42",
                "repository_url": "https://api.github.com/repos/acme/tools",
                "created_at": "2026-12-09T10:00:00Z",
                "body": "Discussion about LLM inference",
                "comments": 12,
                "reactions": {"total_count": 30},
            }
        )
        self.assertEqual(article.id, "issue:acme/tools#42")
        self.assertEqual(article.repo, "acme/tools")
        self.assertEqual(article.comments, 12)
        self.assertEqual(article.reactions, 30)


class AnalyzerFallbackTest(unittest.TestCase):
    def test_summary_is_truncated(self) -> None:
        summary = truncate_summary("智能" * 300)
        self.assertLessEqual(len(summary), SUMMARY_LIMIT)
        self.assertTrue(summary.endswith("…"))

    def test_rule_based_analysis(self) -> None:
        article = RawArticle(
            id="repo:acme/llm",
            kind="repo",
            title="acme/llm",
            url="https://github.com/acme/llm",
            repo="acme/llm",
            published_at="2026-12-10T08:00:00Z",
            description="A lightweight LLM serving framework for agents.",
            stars=500,
            topics=["llm", "inference"],
        )
        analysis = rule_based_analysis(article)
        self.assertLessEqual(len(analysis.summary), SUMMARY_LIMIT)
        self.assertEqual(analysis.generated_by, "rule")
        self.assertTrue(analysis.tags)
        self.assertGreaterEqual(analysis.importance, 1)
        self.assertLessEqual(analysis.importance, 10)

    def test_parse_model_output_with_fence(self) -> None:
        content = '说明\n```json\n{"items":[{"id":"a","summary":"x"}]}\n```'
        items = _parse_items(content)
        self.assertEqual(items[0]["id"], "a")

    def test_rule_summary_skips_issue_template(self) -> None:
        article = RawArticle(
            id="issue:acme/tools#1",
            kind="issue",
            title="Add NVFP4 KV cache support",
            url="https://github.com/acme/tools/issues/1",
            repo="acme/tools",
            published_at="2026-12-10T08:00:00Z",
            description=(
                "### Prerequisites\n\n"
                "- [x] I am running the latest code.\n"
                "- [x] I searched existing issues.\n\n"
                "### Feature Description\n\n"
                "Add native NVFP4 KV cache support to reduce inference memory usage."
            ),
        )
        analysis = rule_based_analysis(article)
        self.assertTrue(analysis.summary.startswith("Add native NVFP4"))
        self.assertNotIn("Prerequisites", analysis.summary)


class QueryTest(unittest.TestCase):
    def test_extra_query_gets_created_and_stars(self) -> None:
        queries = build_queries(
            "repo",
            "2026-12-04",
            min_stars=100,
            extra_queries=["topic:llm"],
        )
        self.assertIn("topic:llm created:>=2026-12-04 stars:>=100", queries)

    def test_issue_query_keeps_is_issue(self) -> None:
        queries = build_queries("issue", "2026-12-04")
        self.assertTrue(all("is:issue" in query for query in queries))


class SelectionTest(unittest.TestCase):
    @staticmethod
    def _article(article_id: str, kind: str, score: float) -> RawArticle:
        return RawArticle(
            id=article_id,
            kind=kind,
            title=article_id,
            url=f"https://example.com/{article_id}",
            score=score,
            published_at="2026-12-10T00:00:00Z",
        )

    def test_issue_requires_strong_signal(self) -> None:
        unrelated = RawArticle(
            id="issue:1",
            kind="issue",
            title="Adopt 384-bit elliptic curves",
            url="https://example.com/1",
            repo="monero-project/research-lab",
            description="Some AI and LLM context mentioned in passing.",
        )
        self.assertFalse(_passes_ai_filter(unrelated))

        focused = RawArticle(
            id="issue:2",
            kind="issue",
            title="Adopt 384-bit elliptic curves",
            url="https://example.com/2",
            repo="monero-project/research-lab",
            description="An LLM agent, transformer inference and RAG pipeline.",
        )
        self.assertTrue(_passes_ai_filter(focused))

        titled = RawArticle(
            id="issue:3",
            kind="issue",
            title="Fix Claude tool call bug",
            url="https://example.com/3",
            repo="some/tools",
            description="Steps to reproduce.",
        )
        self.assertTrue(_passes_ai_filter(titled))

    def test_repo_uses_description_and_topics(self) -> None:
        article = RawArticle(
            id="repo:a/b",
            kind="repo",
            title="a/b",
            url="https://example.com/b",
            repo="a/b",
            description="A small toolkit",
            topics=["llm"],
        )
        self.assertTrue(_passes_ai_filter(article))

    def test_keeps_source_diversity(self) -> None:
        articles = [
            self._article(f"repo{i}", "repo", 10 - i) for i in range(4)
        ] + [self._article("issue1", "issue", 1)]
        selected = _select_ranked(articles, ["repo", "issue"], 4)
        kinds = [article.kind for article in selected]
        self.assertEqual(len(selected), 4)
        self.assertIn("issue", kinds)
        self.assertIn("repo", kinds)

    def test_respects_limit(self) -> None:
        articles = [
            self._article(f"repo{i}", "repo", 10 - i) for i in range(10)
        ]
        selected = _select_ranked(articles, ["repo"], 3)
        self.assertEqual([article.id for article in selected], ["repo0", "repo1", "repo2"])


class _CompletionHandler(BaseHTTPRequestHandler):
    """模拟 OpenAI 兼容接口，用于验证分析请求与解析流程。"""

    reject_json_mode = False

    def log_message(self, *args: object) -> None:  # 保持测试输出干净
        pass

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")

        if self.reject_json_mode and "response_format" in payload:
            body = b'{"error":{"message":"response_format is not supported"}}'
            status = 400
        else:
            content = json.dumps(
                {
                    "items": [
                        {
                            "id": "a",
                            "topic": "Agent",
                            "tags": ["llm", "agent"],
                            "summary": "条目 A 的摘要",
                            "importance": 8,
                        },
                        {
                            "id": "b",
                            "topic": "推理",
                            "tags": ["inference"],
                            "summary": "条目 B 的摘要",
                            "importance": 6,
                        },
                    ]
                },
                ensure_ascii=False,
            )
            body = json.dumps(
                {"choices": [{"message": {"content": content}}]},
                ensure_ascii=False,
            ).encode("utf-8")
            status = 200

        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _handler_class(reject_json_mode: bool) -> type[_CompletionHandler]:
    class Handler(_CompletionHandler):
        pass

    Handler.reject_json_mode = reject_json_mode
    return Handler


class AnalyzerHTTPTest(unittest.TestCase):
    @staticmethod
    def _articles() -> list[RawArticle]:
        return [
            RawArticle(
                id=article_id,
                kind="repo",
                title=article_id,
                url=f"https://example.com/{article_id}",
                description="An LLM agent project",
            )
            for article_id in ("a", "b")
        ]

    def _start(self, reject_json_mode: bool) -> ThreadingHTTPServer:
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _handler_class(reject_json_mode)
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def _analyze(self, server: ThreadingHTTPServer):
        with Analyzer(
            api_key="test-key",
            base_url=f"http://127.0.0.1:{server.server_port}/v1",
            model="fake-model",
            batch_size=2,
            timeout=10,
        ) as analyzer:
            return analyzer.analyze_many(self._articles())

    def test_batch_analysis_over_http(self) -> None:
        server = self._start(reject_json_mode=False)
        results = self._analyze(server)
        self.assertEqual(
            [result.analysis.summary for result in results],
            ["条目 A 的摘要", "条目 B 的摘要"],
        )
        self.assertTrue(
            all(result.analysis.generated_by == "llm" for result in results)
        )
        self.assertEqual(results[0].analysis.tags, ["llm", "agent"])

    def test_falls_back_when_json_mode_unsupported(self) -> None:
        server = self._start(reject_json_mode=True)
        results = self._analyze(server)
        self.assertTrue(
            all(result.analysis.generated_by == "llm" for result in results)
        )


class ReportAndStorageTest(unittest.TestCase):
    def _item(self) -> AnalyzedArticle:
        article = RawArticle(
            id="repo:acme/ai-agent",
            kind="repo",
            title="acme/ai-agent | 2026",
            url="https://github.com/acme/ai-agent",
            repo="acme/ai-agent",
            published_at="2026-12-10T08:00:00Z",
            description="An LLM agent framework",
            stars=200,
        )
        analysis = Analysis(
            topic="AI Agent",
            tags=["llm", "agent"],
            summary="这是一个用于构建 AI Agent 的框架。",
            importance=9,
            generated_by="llm",
        )
        return AnalyzedArticle(article=article, analysis=analysis)

    def test_markdown_contains_required_fields(self) -> None:
        meta = RunMeta(
            generated_at="2026-12-11T00:00:00Z",
            days=7,
            since="2026-12-04",
            until="2026-12-11",
            sources=["repo"],
            queries=["AI created:>=2026-12-04"],
            llm_enabled=True,
            llm_model="test-model",
        )
        markdown = render_markdown([self._item()], meta)
        for expected in (
            "AI 热门情报日报",
            "AI Agent",
            "2026-12-10 08:00 UTC",
            "https://github.com/acme/ai-agent",
            "这是一个用于构建 AI Agent 的框架。",
            "acme/ai-agent",
        ):
            self.assertIn(expected, markdown)
        self.assertIn("acme/ai-agent \\| 2026", markdown)

    def test_save_analysis_writes_both_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            meta = RunMeta(
                generated_at="2026-12-11T00:00:00Z",
                days=7,
                since="2026-12-04",
                until="2026-12-11",
                sources=["repo"],
            )
            json_path, md_path = save_analysis(
                [self._item()], meta, Path(tmp)
            )
            self.assertTrue(json_path.exists())
            self.assertTrue(md_path.exists())
            self.assertIn("AI Agent", md_path.read_text(encoding="utf-8"))

    def test_seen_store_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "seen.json"
            store = SeenStore(path, keep_days=30).load()
            store.mark(["repo:a/b"]).save()
            reloaded = SeenStore(path, keep_days=30).load()
            self.assertIn("repo:a/b", reloaded)
            self.assertNotIn("repo:c/d", reloaded)

    def test_load_raw_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            meta = RunMeta(
                generated_at="2026-12-11T00:00:00Z",
                days=7,
                since="2026-12-04",
                until="2026-12-11",
                sources=["repo"],
            )
            raw_path = save_raw([self._item().article], meta, Path(tmp))
            articles, loaded_meta = load_raw(raw_path)
            self.assertEqual(articles[0].id, "repo:acme/ai-agent")
            self.assertIsNotNone(loaded_meta)
            self.assertEqual(loaded_meta.days, 7)

    def test_load_raw_accepts_plain_array(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "raw.json"
            path.write_text(
                json.dumps(
                    [self._item().article.to_dict()], ensure_ascii=False
                ),
                encoding="utf-8",
            )
            articles, meta = load_raw(path)
            self.assertEqual(articles[0].id, "repo:acme/ai-agent")
            self.assertIsNone(meta)

    def test_analyze_command_from_raw_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            meta = RunMeta(
                generated_at="2026-12-11T00:00:00Z",
                days=7,
                since="2026-12-04",
                until="2026-12-11",
                sources=["repo"],
            )
            raw_path = save_raw([self._item().article], meta, Path(tmp))
            with redirect_stdout(io.StringIO()):
                code = main(
                    [
                        "analyze",
                        "--input",
                        str(raw_path),
                        "--no-llm",
                        "--no-dedupe",
                        "--output-dir",
                        tmp,
                    ]
                )
            self.assertEqual(code, 0)
            reports = list((Path(tmp) / "reports").glob("*.md"))
            self.assertEqual(len(reports), 1)
            self.assertIn("规则抽取", reports[0].read_text(encoding="utf-8"))


class HookTest(unittest.TestCase):
    @staticmethod
    def _article(**overrides) -> RawArticle:
        data = {
            "id": "repo:acme/ai-agent",
            "kind": "repo",
            "title": "acme/ai-agent",
            "url": "https://github.com/acme/ai-agent",
            "repo": "acme/ai-agent",
            "published_at": "2026-12-10T08:00:00Z",
            "description": "An LLM agent framework for building tools.",
            "stars": 100,
        }
        data.update(overrides)
        return RawArticle(**data)

    def _item(self, analysis: Analysis) -> AnalyzedArticle:
        return AnalyzedArticle(article=self._article(), analysis=analysis)

    # ---------------------------------------------------------------- 采集校验

    def test_raw_hook_drops_entry_without_title(self) -> None:
        broken = self._article(id="repo:acme/broken", title="")
        kept, report = run_raw_hooks([broken], HookPolicy())
        self.assertEqual(kept, [])
        self.assertEqual(report.dropped, 1)
        self.assertGreaterEqual(report.error_count, 1)
        self.assertIn("title", {issue.field for issue in report.issues})

    def test_raw_hook_repairs_missing_repo_from_url(self) -> None:
        article = self._article(repo="")
        kept, report = run_raw_hooks([article], HookPolicy())
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].repo, "acme/ai-agent")
        self.assertEqual(report.repaired, 1)

    def test_raw_hook_drops_duplicates(self) -> None:
        first = self._article()
        second = self._article(id="repo:acme/ai-agent-copy")
        kept, report = run_raw_hooks([first, second], HookPolicy())
        self.assertEqual(len(kept), 1)
        self.assertEqual(report.dropped, 1)

    def test_raw_hook_warn_mode_keeps_invalid(self) -> None:
        broken = self._article(title="")
        kept, report = run_raw_hooks([broken], HookPolicy(mode="warn"))
        self.assertEqual(len(kept), 1)
        self.assertEqual(report.dropped, 0)

    def test_raw_hook_strict_mode_raises(self) -> None:
        broken = self._article(url="")
        with self.assertRaises(HookError):
            run_raw_hooks([broken], HookPolicy(mode="strict"))

    def test_raw_hook_truncates_oversized_body(self) -> None:
        article = self._article(readme="x" * 30000)
        kept, _report = run_raw_hooks([article], HookPolicy())
        self.assertLessEqual(len(kept[0].readme), 20000)

    # ---------------------------------------------------------------- 摘要校验

    def test_analysis_hook_truncates_overlong_summary(self) -> None:
        item = self._item(
            Analysis(
                topic="Agent",
                tags=["llm"],
                summary="智能" * 150,
                importance=8,
                generated_by="llm",
            )
        )
        kept, report = run_analysis_hooks([item], HookPolicy())
        self.assertEqual(len(kept), 1)
        self.assertLessEqual(len(kept[0].analysis.summary), SUMMARY_LIMIT)
        self.assertEqual(report.repaired, 1)

    def test_analysis_hook_neutralizes_banned_phrase(self) -> None:
        item = self._item(
            Analysis(
                topic="Agent",
                tags=["llm"],
                summary="该工具功能强大，遥遥领先。",
                importance=8,
                generated_by="llm",
            )
        )
        kept, report = run_analysis_hooks([item], HookPolicy())
        summary = kept[0].analysis.summary
        self.assertNotIn("功能强大", summary)
        self.assertNotIn("遥遥领先", summary)
        self.assertIn("功能较完整", summary)
        self.assertGreaterEqual(report.error_count, 1)

    def test_analysis_hook_falls_back_for_unmapped_phrase(self) -> None:
        item = self._item(
            Analysis(
                topic="Agent",
                tags=["llm"],
                summary="这是一个吊炸天的框架。",
                importance=8,
                generated_by="llm",
            )
        )
        kept, _report = run_analysis_hooks(
            [item], HookPolicy(banned_phrases=("吊炸天",))
        )
        analysis = kept[0].analysis
        self.assertNotIn("吊炸天", analysis.summary)
        self.assertEqual(analysis.generated_by, "rule")

    def test_analysis_hook_replaces_empty_summary(self) -> None:
        item = self._item(
            Analysis(
                topic="Agent",
                tags=["llm"],
                summary="",
                importance=8,
                generated_by="llm",
            )
        )
        kept, _report = run_analysis_hooks([item], HookPolicy())
        analysis = kept[0].analysis
        self.assertTrue(analysis.summary)
        self.assertEqual(analysis.generated_by, "rule")

    def test_analysis_hook_repairs_topic_tags_and_importance(self) -> None:
        item = self._item(
            Analysis(
                topic="",
                tags=[],
                summary="一个用于构建 AI Agent 的框架。",
                importance=99,
                generated_by="llm",
            )
        )
        kept, report = run_analysis_hooks([item], HookPolicy())
        analysis = kept[0].analysis
        self.assertTrue(analysis.topic)
        self.assertTrue(analysis.tags)
        self.assertEqual(analysis.importance, 10)
        self.assertGreaterEqual(report.repaired, 3)

    def test_analysis_hook_strict_mode_raises_on_banned_phrase(self) -> None:
        item = self._item(
            Analysis(
                topic="Agent",
                tags=["llm"],
                summary="功能强大，遥遥领先。",
                importance=8,
                generated_by="llm",
            )
        )
        with self.assertRaises(HookError):
            run_analysis_hooks([item], HookPolicy(mode="strict"))

    def test_analysis_hook_warn_mode_keeps_summary(self) -> None:
        original = "该工具功能强大，遥遥领先。"
        item = self._item(
            Analysis(
                topic="Agent",
                tags=["llm"],
                summary=original,
                importance=8,
                generated_by="llm",
            )
        )
        kept, _report = run_analysis_hooks([item], HookPolicy(mode="warn"))
        self.assertEqual(kept[0].analysis.summary, original)

    def test_analysis_hook_disabled_leaves_data_untouched(self) -> None:
        item = self._item(
            Analysis(
                topic="",
                tags=[],
                summary="功能强大，遥遥领先。",
                importance=99,
                generated_by="llm",
            )
        )
        kept, _report = run_analysis_hooks([item], HookPolicy(enabled=False))
        self.assertEqual(kept[0].analysis.importance, 99)
        self.assertEqual(kept[0].analysis.summary, "功能强大，遥遥领先。")

    # ---------------------------------------------------------------- 策略与报告

    def test_policy_reads_settings_and_merges_phrases(self) -> None:
        settings = Settings(
            hook_mode="strict",
            summary_limit=120,
            banned_phrases=("吊炸天",),
        )
        policy = HookPolicy.from_settings(settings)
        self.assertEqual(policy.mode, "strict")
        self.assertEqual(policy.summary_limit, 120)
        self.assertIn("吊炸天", policy.banned_phrases)
        self.assertIn("遥遥领先", policy.banned_phrases)

    def test_policy_falls_back_on_unknown_mode(self) -> None:
        policy = HookPolicy.from_settings(Settings(hook_mode="whatever"))
        self.assertEqual(policy.mode, "repair")

    def test_markdown_shows_validation_line(self) -> None:
        meta = RunMeta(
            generated_at="2026-12-11T00:00:00Z",
            days=7,
            since="2026-12-04",
            until="2026-12-11",
            sources=["repo"],
            validation={
                "analyze": {"repaired": 2, "dropped": 1, "warnings": 1}
            },
        )
        item = AnalyzedArticle(
            article=self._article(),
            analysis=Analysis(
                topic="Agent",
                tags=["llm"],
                summary="一个用于构建 AI Agent 的框架。",
                importance=8,
                generated_by="llm",
            ),
        )
        markdown = render_markdown([item], meta)
        self.assertIn("校验：修复 2 处 · 丢弃 1 条 · 告警 1 条", markdown)

    def test_validate_command_reports_without_modifying(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            meta = RunMeta(
                generated_at="2026-12-11T00:00:00Z",
                days=7,
                since="2026-12-04",
                until="2026-12-11",
                sources=["repo"],
            )
            broken = self._article(id="repo:acme/broken", title="")
            raw_path = save_raw([self._article(), broken], meta, Path(tmp))
            original = raw_path.read_text(encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                code = main(
                    ["validate", "--input", str(raw_path), "--output-dir", tmp]
                )
            self.assertEqual(code, 1)
            self.assertEqual(raw_path.read_text(encoding="utf-8"), original)
            self.assertFalse(
                any((Path(tmp) / "raw").glob("*.fixed.json"))
            )

    def test_validate_fix_writes_repaired_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            meta = RunMeta(
                generated_at="2026-12-11T00:00:00Z",
                days=7,
                since="2026-12-04",
                until="2026-12-11",
                sources=["repo"],
            )
            broken = self._article(id="repo:acme/broken", title="")
            raw_path = save_raw([self._article(), broken], meta, Path(tmp))
            with redirect_stdout(io.StringIO()):
                code = main(
                    [
                        "validate",
                        "--input",
                        str(raw_path),
                        "--output-dir",
                        tmp,
                        "--fix",
                    ]
                )
            self.assertEqual(code, 0)
            fixed_paths = list((Path(tmp) / "raw").glob("*.fixed.json"))
            self.assertEqual(len(fixed_paths), 1)
            payload = json.loads(fixed_paths[0].read_text(encoding="utf-8"))
            self.assertEqual(payload["count"], 1)
            self.assertEqual(payload["meta"]["validation"]["collect"]["dropped"], 1)

    def test_validate_analysis_fix_rewrites_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            meta = RunMeta(
                generated_at="2026-12-11T00:00:00Z",
                days=7,
                since="2026-12-04",
                until="2026-12-11",
                sources=["repo"],
            )
            item = self._item(
                Analysis(
                    topic="Agent",
                    tags=["llm"],
                    summary="该工具功能强大，遥遥领先。",
                    importance=8,
                    generated_by="llm",
                )
            )
            json_path, _md_path = save_analysis([item], meta, Path(tmp))
            with redirect_stdout(io.StringIO()):
                code = main(
                    ["validate", "--input", str(json_path), "--output-dir", tmp]
                )
            self.assertEqual(code, 1)

            with redirect_stdout(io.StringIO()):
                code = main(
                    [
                        "validate",
                        "--input",
                        str(json_path),
                        "--output-dir",
                        tmp,
                        "--fix",
                    ]
                )
            self.assertEqual(code, 0)
            fixed_json = json_path.with_name(f"{json_path.stem}.fixed.json")
            fixed_md = json_path.with_name(f"{json_path.stem}.fixed.md")
            self.assertTrue(fixed_json.exists())
            self.assertTrue(fixed_md.exists())
            payload = json.loads(fixed_json.read_text(encoding="utf-8"))
            summary = payload["items"][0]["analysis"]["summary"]
            self.assertNotIn("功能强大", summary)
            self.assertNotIn("遥遥领先", summary)
            self.assertIn("功能较完整", summary)

    def test_validate_command_accepts_clean_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            meta = RunMeta(
                generated_at="2026-12-11T00:00:00Z",
                days=7,
                since="2026-12-04",
                until="2026-12-11",
                sources=["repo"],
            )
            raw_path = save_raw([self._article()], meta, Path(tmp))
            with redirect_stdout(io.StringIO()):
                code = main(
                    ["validate", "--input", str(raw_path), "--output-dir", tmp]
                )
            self.assertEqual(code, 0)

    def test_analyze_command_records_validation_meta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            meta = RunMeta(
                generated_at="2026-12-11T00:00:00Z",
                days=7,
                since="2026-12-04",
                until="2026-12-11",
                sources=["repo"],
            )
            raw_path = save_raw([self._article()], meta, Path(tmp))
            with redirect_stdout(io.StringIO()):
                code = main(
                    [
                        "analyze",
                        "--input",
                        str(raw_path),
                        "--no-llm",
                        "--no-dedupe",
                        "--output-dir",
                        tmp,
                    ]
                )
            self.assertEqual(code, 0)
            report_path = next((Path(tmp) / "reports").glob("*.json"))
            payload = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["meta"]["validation"]["analyze"]["checked"], 1)
            self.assertEqual(
                payload["meta"]["validation"]["analyze"]["dropped"], 0
            )


if __name__ == "__main__":
    unittest.main()
