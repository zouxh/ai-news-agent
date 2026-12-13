"""命令行入口：run / collect / analyze。"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import __version__
from .analyzer import Analyzer
from .collector import collect
from .config import VALID_HOOK_MODES, VALID_SOURCES, Settings
from .github_client import GitHubClient, GitHubError
from .hooks import (
    ERROR,
    HookError,
    HookPolicy,
    HookReport,
    run_analysis_hooks,
    run_raw_hooks,
)
from .models import AnalyzedArticle, RawArticle, RunMeta, utc_now_iso
from .storage import (
    SeenStore,
    default_meta,
    load_analysis,
    load_raw,
    save_analysis,
    save_raw,
    write_analysis,
    write_raw,
)

log = logging.getLogger("ai_news_agent")


def _parse_sources(value: str) -> tuple[str, ...]:
    parts = tuple(
        part.strip().lower() for part in value.split(",") if part.strip()
    )
    if not parts:
        raise argparse.ArgumentTypeError("至少选择一个数据源")
    invalid = [part for part in parts if part not in VALID_SOURCES]
    if invalid:
        raise argparse.ArgumentTypeError(
            f"不支持的数据源：{', '.join(invalid)}；可选：{', '.join(VALID_SOURCES)}"
        )
    return parts


def _add_collect_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--days", type=int, help="时间窗口，默认 7 天")
    parser.add_argument(
        "--max", dest="max_articles", type=int, help="最多采集的条目数，默认 30"
    )
    parser.add_argument(
        "--per-page", type=int, help="每个查询最多返回多少条，默认 20"
    )
    parser.add_argument("--min-stars", type=int, help="仓库最低 Star 数，默认 0")
    parser.add_argument(
        "--sources",
        type=_parse_sources,
        help="数据源，逗号分隔：repo,issue,discussion（默认全部）",
    )
    parser.add_argument(
        "--query",
        action="append",
        metavar="QUERY",
        help="追加自定义 GitHub 仓库搜索语句，可重复使用",
    )
    parser.add_argument(
        "--no-details", action="store_true", help="不拉取仓库 README 补充内容"
    )
    parser.add_argument("--timeout", type=float, help="GitHub 请求超时秒数")


def _add_analysis_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--no-llm", action="store_true", help="不调用大模型，使用规则摘要"
    )
    parser.add_argument(
        "--no-dedupe", action="store_true", help="忽略历史去重状态，重新分析全部条目"
    )
    parser.add_argument("--model", help="覆盖 LLM 模型名")
    parser.add_argument("--llm-base-url", help="覆盖 OpenAI 兼容接口地址")


def _add_runtime_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--output-dir", type=Path, help="数据输出目录，默认 data/")
    parser.add_argument(
        "--hook-mode",
        choices=VALID_HOOK_MODES,
        help="落盘校验模式：repair 自动修复（默认）、warn 只告警、strict 直接失败",
    )
    parser.add_argument("--no-hooks", action="store_true", help="关闭落盘格式与摘要校验")
    parser.add_argument("-v", "--verbose", action="store_true", help="输出调试日志")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ai-news-agent",
        description="采集并分析 GitHub 最近 N 天的 AI 热门条目，生成中文日报。",
    )
    parser.add_argument("--version", action="version", version=__version__)
    subparsers = parser.add_subparsers(dest="command")

    run = subparsers.add_parser("run", help="采集并分析（默认命令）")
    _add_collect_options(run)
    _add_analysis_options(run)
    _add_runtime_options(run)
    run.add_argument(
        "--collect-only", action="store_true", help="只采集并保存原始数据，不分析"
    )

    collect_parser = subparsers.add_parser(
        "collect", help="只采集并保存原始数据"
    )
    _add_collect_options(collect_parser)
    _add_runtime_options(collect_parser)

    analyze_parser = subparsers.add_parser(
        "analyze", help="分析已保存的原始数据，生成日报"
    )
    analyze_parser.add_argument(
        "--input",
        type=Path,
        help="原始 JSON 路径；默认使用输出目录 raw/ 下最新的文件",
    )
    analyze_parser.add_argument(
        "--limit", type=int, help="最多分析多少条，默认分析文件中的全部条目"
    )
    _add_analysis_options(analyze_parser)
    _add_runtime_options(analyze_parser)

    validate_parser = subparsers.add_parser(
        "validate", help="校验已有的原始数据或分析报告，不重新采集或分析"
    )
    validate_parser.add_argument(
        "--input", type=Path, required=True, help="要校验的 JSON 文件"
    )
    validate_parser.add_argument(
        "--fix",
        action="store_true",
        help="按 repair 规则修复，并写入 <文件名>.fixed.json（不改动原文件）",
    )
    _add_runtime_options(validate_parser)

    return parser


def _apply_args(settings: Settings, args: argparse.Namespace) -> Settings:
    if getattr(args, "days", None) is not None:
        settings.days = max(1, args.days)
    if getattr(args, "max_articles", None) is not None:
        settings.max_articles = max(1, args.max_articles)
    if getattr(args, "per_page", None) is not None:
        settings.per_page = max(1, args.per_page)
    if getattr(args, "min_stars", None) is not None:
        settings.min_stars = max(0, args.min_stars)
    if getattr(args, "sources", None):
        settings.sources = args.sources
    if getattr(args, "query", None):
        settings.extra_queries = tuple(args.query)
    if getattr(args, "no_llm", False):
        settings.use_llm = False
    if getattr(args, "no_details", False):
        settings.fetch_details = False
    if getattr(args, "no_dedupe", False):
        settings.dedupe_history = False
    if getattr(args, "output_dir", None):
        settings.output_dir = args.output_dir.expanduser()
    if getattr(args, "no_hooks", False):
        settings.hooks_enabled = False
    if getattr(args, "hook_mode", None):
        settings.hook_mode = args.hook_mode
    if getattr(args, "model", None):
        settings.llm_model = args.model
    if getattr(args, "llm_base_url", None):
        settings.llm_base_url = args.llm_base_url
    if getattr(args, "timeout", None) is not None:
        settings.request_timeout = max(1.0, args.timeout)
    return settings


def _window(settings: Settings) -> tuple[str, str]:
    now = datetime.now(timezone.utc)
    since = (now - timedelta(days=settings.days)).date().isoformat()
    return since, now.date().isoformat()


def _collect_data(
    settings: Settings,
) -> tuple[list[RawArticle], RunMeta, Path, HookReport]:
    settings.days = max(1, settings.days)
    settings.max_articles = max(1, settings.max_articles)
    since, until = _window(settings)

    output_dir: Path = settings.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    log.info("时间窗口：%s ~ %s（最近 %d 天）", since, until, settings.days)
    if not settings.github_token:
        log.warning(
            "未配置 GITHUB_TOKEN：匿名搜索限流为 10 次/分钟，建议在 .env 中配置"
        )

    with GitHubClient(
        token=settings.github_token, timeout=settings.request_timeout
    ) as client:
        articles, queries = collect(
            client,
            sources=settings.sources,
            since=since,
            per_page=settings.per_page,
            max_articles=settings.max_articles,
            min_stars=settings.min_stars,
            extra_queries=settings.extra_queries,
            fetch_details=settings.fetch_details,
            detail_limit=settings.detail_limit,
        )

    articles, collect_report = run_raw_hooks(
        articles, HookPolicy.from_settings(settings)
    )

    llm_configured = settings.use_llm and bool(settings.llm_api_key)
    meta = default_meta(
        days=settings.days,
        since=since,
        until=until,
        sources=settings.sources,
        queries=queries,
        llm_enabled=llm_configured,
        llm_model=settings.llm_model,
    )
    if settings.hooks_enabled:
        meta.validation["collect"] = collect_report.to_dict()
    raw_path = save_raw(articles, meta, output_dir)
    log.info("原始数据已保存：%s", raw_path)
    return articles, meta, raw_path, collect_report


def _analyze_data(
    articles: list[RawArticle], meta: RunMeta, settings: Settings
) -> tuple[list[AnalyzedArticle], Path, Path, HookReport]:
    store: SeenStore | None = None
    new_articles = list(articles)
    if settings.dedupe_history:
        store = SeenStore(settings.output_dir / "state" / "seen.json").load().prune()
        new_articles = [article for article in articles if article.id not in store]
        skipped = len(articles) - len(new_articles)
        if skipped:
            log.info("历史去重：跳过 %d 条已分析过的条目", skipped)

    if settings.use_llm and not settings.llm_api_key:
        log.warning("未配置 LLM_API_KEY，本次使用规则摘要")

    with Analyzer(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        model=settings.llm_model,
        batch_size=settings.llm_batch_size,
        timeout=settings.llm_timeout,
        enabled=settings.use_llm,
    ) as analyzer:
        analyzed = analyzer.analyze_many(new_articles)

    analyzed, analyze_report = run_analysis_hooks(
        analyzed, HookPolicy.from_settings(settings)
    )
    if settings.hooks_enabled:
        meta.validation["analyze"] = analyze_report.to_dict()

    llm_used = any(item.analysis.generated_by == "llm" for item in analyzed)
    meta.generated_at = utc_now_iso()
    meta.llm_enabled = llm_used
    meta.llm_model = settings.llm_model if llm_used else ""

    json_path, markdown_path = save_analysis(analyzed, meta, settings.output_dir)
    if store is not None:
        store.mark([article.id for article in new_articles]).save()
    return analyzed, json_path, markdown_path, analyze_report


def _print_validation_line(report: HookReport | None) -> None:
    if report is None:
        return
    if report.repaired or report.dropped or report.warning_count:
        print(
            f"校验：修复 {report.repaired} 处，丢弃 {report.dropped} 条，"
            f"告警 {report.warning_count} 条"
        )


def _print_collect_result(
    articles: list[RawArticle], raw_path: Path, report: HookReport | None = None
) -> None:
    print(f"\n采集完成：{len(articles)} 条")
    _print_validation_line(report)
    print(f"原始数据：{raw_path.resolve()}")


def _print_analysis_result(
    analyzed: list[AnalyzedArticle],
    json_path: Path,
    markdown_path: Path,
    report: HookReport | None = None,
) -> None:
    print(f"\n分析完成：{len(analyzed)} 条")
    _print_validation_line(report)
    print(f"分析 JSON：{json_path.resolve()}")
    print(f"Markdown 日报：{markdown_path.resolve()}")


def run(args: argparse.Namespace, settings: Settings) -> int:
    try:
        articles, meta, raw_path, collect_report = _collect_data(settings)
    except GitHubError as exc:
        log.error("采集失败：%s", exc)
        return 2

    if args.collect_only:
        _print_collect_result(articles, raw_path, collect_report)
        return 0

    analyzed, json_path, markdown_path, analyze_report = _analyze_data(
        articles, meta, settings
    )
    print(f"\n运行完成：分析 {len(analyzed)} 条（收集 {len(articles)} 条）")
    _print_validation_line(analyze_report)
    print(f"原始数据：{raw_path.resolve()}")
    print(f"分析 JSON：{json_path.resolve()}")
    print(f"Markdown 日报：{markdown_path.resolve()}")
    return 0


def run_collect(args: argparse.Namespace, settings: Settings) -> int:
    try:
        articles, _meta, raw_path, report = _collect_data(settings)
    except GitHubError as exc:
        log.error("采集失败：%s", exc)
        return 2
    _print_collect_result(articles, raw_path, report)
    return 0


def _latest_raw(output_dir: Path) -> Path | None:
    files = sorted((output_dir / "raw").glob("ai-news-raw-*.json"))
    return files[-1] if files else None


def run_analyze(args: argparse.Namespace, settings: Settings) -> int:
    settings.days = max(1, settings.days)
    input_path = args.input or _latest_raw(settings.output_dir)
    if input_path is None:
        log.error("没有找到原始数据，请先运行 collect 或指定 --input")
        return 2
    if not input_path.exists():
        log.error("原始数据文件不存在：%s", input_path)
        return 2

    try:
        articles, stored_meta = load_raw(input_path)
    except (OSError, ValueError) as exc:
        log.error("读取原始数据失败：%s", exc)
        return 2

    if args.limit is not None:
        articles = articles[: max(1, args.limit)]
    articles, collect_report = run_raw_hooks(
        articles, HookPolicy.from_settings(settings)
    )
    if not articles:
        log.error("原始数据中没有通过校验、可分析的条目：%s", input_path)
        return 2

    since, until = _window(settings)
    meta = stored_meta or default_meta(
        days=settings.days,
        since=since,
        until=until,
        sources=settings.sources,
        queries=(),
        llm_enabled=settings.use_llm and bool(settings.llm_api_key),
        llm_model=settings.llm_model,
    )
    if not meta.sources:
        meta.sources = list(settings.sources)
    if settings.hooks_enabled:
        meta.validation["collect"] = collect_report.to_dict()

    log.info("分析输入：%s（%d 条）", input_path, len(articles))
    analyzed, json_path, markdown_path, report = _analyze_data(articles, meta, settings)
    _print_analysis_result(analyzed, json_path, markdown_path, report)
    return 0


def _payload_kind(data: Any) -> str:
    """根据 JSON 结构判断文件类型：分析报告还是原始数据。"""
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get("items") or []
    else:
        return "raw"
    if isinstance(items, list) and items:
        first = items[0]
        if isinstance(first, dict) and isinstance(first.get("analysis"), dict):
            return "analysis"
    return "raw"


def _print_issue_preview(report: HookReport, limit: int = 50) -> None:
    for issue in report.issues[:limit]:
        level = "错误" if issue.level == ERROR else "告警"
        target = f" {issue.article_id}" if issue.article_id else ""
        print(f"  [{level}] {issue.field}{target}：{issue.message}")
    remaining = len(report.issues) - limit
    if remaining > 0:
        print(f"  … 其余 {remaining} 条问题见上方日志")


def run_validate(args: argparse.Namespace, settings: Settings) -> int:
    """对已有文件做离线校验，不触发采集或大模型调用。"""
    path: Path = args.input.expanduser()
    if not path.exists():
        log.error("文件不存在：%s", path)
        return 2

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.error("读取文件失败：%s", exc)
        return 2

    if args.fix:
        settings.hook_mode = "repair"
    elif args.hook_mode is None:
        # 离线校验默认只看不改，避免误伤已有数据。
        settings.hook_mode = "warn"
    policy = HookPolicy.from_settings(settings)
    kind = _payload_kind(data)

    if kind == "analysis":
        try:
            items, meta = load_analysis(path)
        except (OSError, ValueError) as exc:
            log.error("读取分析数据失败：%s", exc)
            return 2
        kept, report = run_analysis_hooks(items, policy)
        label = "分析结果"
        if args.fix:
            meta = meta or RunMeta(
                generated_at=utc_now_iso(),
                days=settings.days,
                since="",
                until="",
            )
            meta.validation["analyze"] = report.to_dict()
            fixed_json = path.with_name(f"{path.stem}.fixed.json")
            fixed_md = path.with_name(f"{path.stem}.fixed.md")
            write_analysis(kept, meta, fixed_json, fixed_md)
            print(f"\n修复结果：{fixed_json.resolve()}")
            print(f"修复日报：{fixed_md.resolve()}")
    else:
        try:
            articles, meta = load_raw(path)
        except (OSError, ValueError) as exc:
            log.error("读取原始数据失败：%s", exc)
            return 2
        kept, report = run_raw_hooks(articles, policy)
        label = "原始数据"
        if args.fix:
            meta = meta or RunMeta(
                generated_at=utc_now_iso(),
                days=settings.days,
                since="",
                until="",
            )
            meta.validation["collect"] = report.to_dict()
            fixed = path.with_name(f"{path.stem}.fixed{path.suffix}")
            write_raw(kept, meta, fixed)
            print(f"\n修复结果：{fixed.resolve()}")

    print(
        f"\n校验完成（{label}）：检查 {report.checked} 条，保留 {report.kept} 条，"
        f"修复 {report.repaired} 处，丢弃 {report.dropped} 条，"
        f"错误 {report.error_count} / 告警 {report.warning_count}"
    )
    _print_issue_preview(report)

    if not args.fix and report.error_count:
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if not raw_argv:
        raw_argv = ["run"]
    elif raw_argv[0].startswith("-") and raw_argv[0] not in {
        "-h",
        "--help",
        "--version",
    }:
        raw_argv.insert(0, "run")

    parser = build_parser()
    args = parser.parse_args(raw_argv)
    if args.command not in {"run", "collect", "analyze", "validate"}:
        parser.print_help()
        return 1

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    # 第三方库默认的 INFO 日志会淹没采集进度，仅在调试模式下保留。
    if not args.verbose:
        for noisy in ("httpx", "httpcore"):
            logging.getLogger(noisy).setLevel(logging.WARNING)

    settings = _apply_args(Settings.from_env(), args)
    try:
        if args.command == "collect":
            return run_collect(args, settings)
        if args.command == "analyze":
            return run_analyze(args, settings)
        if args.command == "validate":
            return run_validate(args, settings)
        return run(args, settings)
    except HookError as exc:
        log.error("校验失败：%s", exc)
        return 2
    except KeyboardInterrupt:
        log.error("已取消")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
