# 分析结果结构

## 文件命名

```text
data/
├── raw/ai-news-raw-YYYYMMDD-HHMMSS.json     # 采集结果（UTC 时间戳）
├── reports/ai-news-YYYYMMDD-HHMMSS.json     # 分析结果
├── reports/ai-news-YYYYMMDD-HHMMSS.md       # Markdown 日报
└── state/seen.json                          # 历史去重状态（保留 30 天）
```

## 分析 JSON

```json
{
  "meta": {
    "generated_at": "2026-12-11T14:40:33Z",
    "days": 7,
    "since": "2026-12-04",
    "until": "2026-12-11",
    "sources": ["repo", "issue"],
    "queries": ["AI created:>=2026-12-04"],
    "llm_enabled": true,
    "llm_model": "gpt-4o-mini"
  },
  "count": 2,
  "items": [
    {
      "article": {
        "id": "repo:owner/name",
        "kind": "repo",
        "title": "owner/name",
        "url": "https://github.com/owner/name",
        "repo": "owner/name",
        "published_at": "2026-12-10T08:00:00Z",
        "description": "A lightweight LLM agent framework.",
        "stars": 1234,
        "comments": 0,
        "reactions": 0,
        "language": "Python",
        "topics": ["llm", "agents"],
        "score": 8.6,
        "readme": "..."
      },
      "analysis": {
        "topic": "AI Agent 框架",
        "tags": ["llm", "agent", "framework"],
        "summary": "一个用于构建多智能体应用的轻量框架，支持工具调用与记忆管理。",
        "importance": 8,
        "generated_by": "llm"
      }
    }
  ]
}
```

## 字段约束

| 字段 | 类型 | 约束 |
|------|------|------|
| `article.id` | string | 同一次分析内唯一 |
| `article.kind` | string | `repo` / `issue` / `discussion` |
| `article.published_at` | string | ISO-8601 UTC |
| `article.url` | string | 可访问的 GitHub 地址 |
| `analysis.topic` | string | 中文，≤20 字 |
| `analysis.tags` | string[] | 3–6 个 |
| `analysis.summary` | string | ≤200 字符 |
| `analysis.importance` | int | 1–10 |
| `analysis.generated_by` | string | `llm` / `rule` |

## Markdown 日报示例

```markdown
# AI 热门情报日报 · 2026-12-11

> 数据窗口：2026-12-04 至 2026-12-11（最近 7 天）
> 数据源：GitHub Search API（仓库、Issue）
> 条目数：8 · 生成时间：2026-12-11T14:40:33Z
> 摘要方式：大模型（gpt-4o-mini）

## 概览

| # | 标题 | 类型 | 主题 | 热度 |
|---|------|------|------|------|
| 1 | [owner/name](https://github.com/owner/name) | 仓库 | AI Agent 框架 | 8/10 |

## 条目详情

### 1. [owner/name](https://github.com/owner/name)

- **类型**：仓库
- **主题**：AI Agent 框架
- **标签**：`llm`、`agent`
- **发布时间**：2026-12-10 08:00 UTC
- **来源**：[owner/name](https://github.com/owner/name)
- **热度**：⭐ 1,234 · 重要度 8/10
- **摘要**：一个用于构建多智能体应用的轻量框架，支持工具调用与记忆管理。
```

## 快速校验

```bash
.venv/bin/python - <<'PY'
import json
from pathlib import Path

path = sorted(Path("data/reports").glob("ai-news-*.json"))[-1]
data = json.loads(path.read_text(encoding="utf-8"))
for item in data["items"]:
    analysis = item["analysis"]
    assert analysis["summary"], item["article"]["id"]
    assert len(analysis["summary"]) <= 200, item["article"]["id"]
    assert 1 <= analysis["importance"] <= 10, item["article"]["id"]
print(f"ok: {data['count']} items in {path}")
PY
```
