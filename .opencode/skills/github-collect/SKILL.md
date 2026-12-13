---
name: GitHub AI 条目采集
description: 从 GitHub 搜索最近 N 天的 AI 相关仓库、Issue、Discussion，过滤噪声、去重排序并保存原始 JSON。需要先收集 GitHub 数据时使用。
---

# GitHub AI 条目采集

## 目标

调用项目内置的采集器，把 GitHub 最近 N 天的 AI 相关条目保存为结构化原始数据，供后续分析使用。

## 前置检查

1. 在项目根目录执行命令（`/Volumes/study/aigc`）。
2. 确认 `.env` 存在，并且 `GITHUB_TOKEN` 已填写。不要输出 Token 内容，只检查是否存在：

   ```bash
   test -f .env && grep -q '^GITHUB_TOKEN=..*' .env && echo "token: configured" || echo "token: missing"
   ```

3. 确认依赖可用：

   ```bash
   .venv/bin/python -m ai_news_agent --version
   ```

## 标准流程

1. 使用默认窗口采集：

   ```bash
   .venv/bin/python -m ai_news_agent collect --days 7 --max 30
   ```

2. 需要指定数据源或提高质量门槛时：

   ```bash
   # 只要仓库和 Issue
   .venv/bin/python -m ai_news_agent collect --sources repo,issue --min-stars 50

   # 追加自定义仓库查询
   .venv/bin/python -m ai_news_agent collect --query 'topic:rag' --query 'topic:mcp'
   ```

3. 检查日志中的关键指标：

   - `过滤去重后 N 条`：经过 AI 相关性过滤后的总量；
   - `选取 N 条（repo x 条，issue y 条）`：按数据源均衡后的结果；
   - `已为 N 个仓库补充 README 内容`：详情补全数量；
   - `校验[采集]：检查 N 条，保留 N 条，修复 N 处，丢弃 N 条`：落盘前的格式校验结果。

4. 记录输出的原始数据路径，格式为 `data/raw/ai-news-raw-<UTC 时间戳>.json`。

5. 如果接下来要写摘要报告，把该路径交给 `ai-news-analysis` skill。

## 常用参数

| 参数 | 说明 | 默认值 |
|------|------|--------|
| `--days` | 时间窗口（天） | `7` |
| `--max` | 最多采集条目数 | `30` |
| `--per-page` | 每个查询返回条数 | `20` |
| `--min-stars` | 仓库最低 Star 数 | `0` |
| `--sources` | `repo,issue,discussion` | 全部 |
| `--query` | 追加仓库搜索语句，可重复 | 无 |
| `--no-details` | 不拉取 README | 否 |
| `--hook-mode` | 校验模式：`repair` / `warn` / `strict` | `repair` |
| `--no-hooks` | 关闭格式校验 | 否 |
| `--output-dir` | 输出目录 | `data` |
| `-v` | 调试日志 | 否 |

## 筛选规则

- 仓库：标题、描述、Topics 中命中 AI 关键词；
- Issue / Discussion：标题命中即可；否则正文需命中至少 3 个不同 AI 关键词，或所在仓库本身属于 AI 项目且正文有相关信号；
- 选条时按数据源均衡分配名额，避免高 Star 仓库挤占所有位置。

更多查询语法和限流说明见 `references/search-queries.md`。

## 落盘校验

原始 JSON 写入前会经过 `hooks.py` 的 `collect` 阶段校验：

- 必填：`id`、`title`、`kind`（`repo` / `issue` / `discussion`）、`url`、`repo`；
- 链接必须是 `http` / `https`；
- `repo` 缺失时尝试从链接推导；
- 重复的 `id` 或 `url` 只保留第一条；
- 发布时间缺失 / 非法、标题超过 300 字、正文超过 20000 字符、负数热度记为告警（正文截断、负数归零）。

默认 `repair` 模式会丢弃无法修复的条目；`--hook-mode strict` 下出现错误会终止并返回退出码 2。明细见原始 JSON 的 `meta.validation.collect`。

已有的原始文件可以离线补校验，不会重新采集：

```bash
# 只报告，退出码 1 表示存在错误级问题
.venv/bin/python -m ai_news_agent validate --input data/raw/ai-news-raw-xxx.json

# 修复副本（原文件不变）
.venv/bin/python -m ai_news_agent validate --input data/raw/ai-news-raw-xxx.json --fix
```

## 输出契约

```json
{
  "meta": {
    "generated_at": "2026-12-11T14:40:33Z",
    "days": 7,
    "since": "2026-12-04",
    "until": "2026-12-11",
    "sources": ["repo", "issue"],
    "queries": ["AI created:>=2026-12-04"],
    "llm_enabled": false,
    "llm_model": "",
    "validation": {
      "collect": {
        "checked": 8, "kept": 8, "dropped": 0, "repaired": 0,
        "errors": 0, "warnings": 0, "issues": []
      }
    }
  },
  "count": 8,
  "items": [
    {
      "id": "repo:owner/name",
      "kind": "repo",
      "title": "owner/name",
      "url": "https://github.com/owner/name",
      "published_at": "2026-12-10T08:00:00Z",
      "description": "...",
      "stars": 123,
      "topics": ["llm"],
      "score": 5.2
    }
  ]
}
```

## 故障排查

- **401 / 403**：Token 无效或权限不足；公开数据只需要只读 Token。
- **触发限流**：未配置 Token 时搜索限流为 10 次/分钟、核心接口 60 次/小时；配置 Token 后为 30 次/分钟、5000 次/小时。客户端会自动等待重试。
- **结果太少**：放宽 `--days`、降低 `--min-stars`，或增加 `--sources`。
- **Discussion 为空**：没有 Token 时会自动跳过，不影响仓库和 Issue。

## 禁止事项

- 不要在日志、报告或对话中输出 `.env` 内容。
- 不要手工伪造原始 JSON；采集失败时如实报告。
- 不要在未完成采集的情况下直接分析旧数据而不说明来源。
