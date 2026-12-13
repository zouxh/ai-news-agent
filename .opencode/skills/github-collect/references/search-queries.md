# GitHub 搜索查询速查

## 默认查询

采集器会为每类数据源分别执行多条查询，`{since}` 由 `--days` 自动计算：

| 数据源 | 默认查询 |
|--------|----------|
| 仓库 | `AI`、`LLM`、`"large language model"`、`"machine learning"`、`"artificial intelligence"`、`AI agent`，均带 `created:>={since}` |
| Issue | 同关键词，带 `in:title,body is:issue created:>={since}` |
| Discussion | `AI`、`LLM`、`"artificial intelligence"`，带 `created:>={since}` |

仓库查询会按 `--min-stars` 追加 `stars:>=N`。自定义 `--query` 只追加到仓库搜索，缺少 `created:` 或 `stars:` 时会自动补齐。

## 常用限定符

| 限定符 | 作用 | 示例 |
|--------|------|------|
| `created:>=YYYY-MM-DD` | 创建时间下限 | `created:>=2026-12-04` |
| `pushed:>=YYYY-MM-DD` | 最近推送时间 | `pushed:>=2026-12-04` |
| `stars:>=N` | 仓库 Star 下限 | `stars:>=100` |
| `topic:xxx` | 按仓库话题过滤 | `topic:rag` |
| `language:Python` | 按语言过滤 | `language:Python` |
| `is:issue` | 只搜索 Issue | `is:issue` |
| `is:pr` | 只搜索 PR | `is:pr` |
| `in:title,body` | 限定 Issue 搜索字段 | `AI in:title,body` |
| `org:xxx` | 限定组织 | `org:openai` |
| `user:xxx` | 限定用户 | `user:karpathy` |
| `"phrase"` | 精确词组 | `"model context protocol"` |

## 自定义查询示例

```bash
# 关注 RAG / MCP / Agent 生态
.venv/bin/python -m ai_news_agent collect \
  --query 'topic:rag' \
  --query 'topic:mcp' \
  --query 'topic:ai-agents'

# 关注特定组织最近发布的 AI 项目
.venv/bin/python -m ai_news_agent collect \
  --query 'org:openai created:>=2026-12-04' \
  --query 'org:anthropics created:>=2026-12-04'

# 关注视频生成方向
.venv/bin/python -m ai_news_agent collect \
  --query '"text-to-video" created:>=2026-12-04'
```

## 限流

| 认证方式 | Search API | 核心 API（README） |
|----------|-----------|-------------------|
| 未配置 Token | 10 次/分钟 | 60 次/小时 |
| `GITHUB_TOKEN` | 30 次/分钟 | 5000 次/小时 |

客户端在每次搜索前主动节流，并在遇到 `403/429` 且 `x-ratelimit-remaining: 0` 时按重置时间等待重试，最多 3 次。

## 设计说明

- 每个关键词单独查询再合并去重，比一条超长 OR 查询更稳定；
- 搜索接口返回的是候选集，最终还会经过 AI 相关性过滤与数据源均衡选条；
- Issue 正文噪声较大，因此正文关键词阈值高于标题；
- Discussion 使用 GraphQL `search(type: DISCUSSION)`，必须配置 Token。
