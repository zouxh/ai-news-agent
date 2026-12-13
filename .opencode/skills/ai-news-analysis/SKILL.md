---
name: GitHub AI 条目分析
description: 对已采集的 GitHub AI 条目 JSON 做主题、标签、200 字以内摘要和重要度分析，生成结构化 JSON 与中文 Markdown 日报。已有原始数据、需要写摘要报告时使用。
---

# GitHub AI 条目分析

## 目标

读取采集阶段保存的原始 JSON，为每条条目生成主题、标签、摘要和重要度，并输出分析 JSON 与 Markdown 日报。

## 前置检查

1. 确认存在原始数据文件：

   ```bash
   ls -1 data/raw/ai-news-raw-*.json | tail -1
   ```

2. 检查 `.env` 中的 LLM 配置。没有 Key 也能运行，但会降级为规则摘要：

   ```bash
   test -n "$(grep -E '^LLM_API_KEY=..*' .env 2>/dev/null)" && echo "llm: configured" || echo "llm: fallback"
   ```

3. 确认原始文件条目数大于 0。

## 标准流程

1. 分析最新一次采集结果：

   ```bash
   .venv/bin/python -m ai_news_agent analyze
   ```

2. 分析指定文件：

   ```bash
   .venv/bin/python -m ai_news_agent analyze --input data/raw/ai-news-raw-20261211-144033.json
   ```

3. 重新分析已处理过的条目时，关闭历史去重：

   ```bash
   .venv/bin/python -m ai_news_agent analyze --no-dedupe
   ```

4. 只验证前几条时使用 `--limit`：

   ```bash
   .venv/bin/python -m ai_news_agent analyze --limit 5 --no-llm
   ```

5. 检查输出：

   - `data/reports/ai-news-<时间戳>.json`：结构化分析结果；
   - `data/reports/ai-news-<时间戳>.md`：中文日报。

6. 查看校验结果（写入后打印，也记录在 `meta.validation.analyze`）：

   ```bash
   .venv/bin/python -m ai_news_agent analyze --hook-mode strict   # 有质量问题直接失败
   ```

   日志形如 `校验[分析]：检查 30 条，保留 30 条，修复 2 处，丢弃 0 条，错误 1 / 告警 1`。

## 分析要求

| 字段 | 要求 |
|------|------|
| `topic` | 中文主题，不超过 20 字；专有名词可保留英文 |
| `tags` | 3–5 个关键词，优先使用具体技术名 |
| `summary` | 简体中文，不超过 200 字符，说明是什么、解决什么问题或亮点 |
| `importance` | 1–10 的整数，综合热度和技术价值 |
| `generated_by` | `llm` 或 `rule` |

## 结果质量检查

1. 每条记录都必须包含 `topic`、`tags`、`summary`、`importance`；
2. 摘要长度不超过 200 字符，不能是空话或复述标题；
3. 摘要不得编造原始数据中不存在的事实；
4. 来源 URL 与标题能对应；
5. 如果大量记录是 `generated_by: rule`，说明 LLM 未配置或接口失败，需要在汇报中说明。

## 入库校验

分析结果写盘前由 `hooks.py` 的 `analyze` 阶段自动检查：

- 摘要为空或少于 8 字 → 规则摘要兜底，`generated_by` 改为 `rule`；
- 摘要超过上限（默认 200 字符）→ 截断；
- 摘要含夸张用语（如「遥遥领先」「功能强大」「最强」「颠覆性」「一键搞定」）→ 先替换为中性表达，无法替换时改用规则摘要；
- 主题为空 / 过长、标签为空 / 重复 / 过多、重要度越界 → 自动修复；
- 大模型摘要不含中文 → 告警，便于人工检查。

模式：

| 模式 | 行为 |
|------|------|
| `repair`（默认） | 自动修复，修不好的丢弃 |
| `warn` | 只记录，不改数据 |
| `strict` | 有错误级问题直接终止，退出码 2 |

内置词表可用 `AI_NEWS_BANNED_PHRASES` 追加，摘要上限可用 `AI_NEWS_SUMMARY_LIMIT` 调整。校验明细见 `meta.validation.analyze`，有修复 / 丢弃 / 告警时 Markdown 日报头部也会提示。

已有的分析报告可以离线校验，不会重新调用大模型：

```bash
# 只报告，退出码 1 表示存在错误级问题
.venv/bin/python -m ai_news_agent validate --input data/reports/ai-news-xxx.json

# 修复副本：写出 ai-news-xxx.fixed.json 与 ai-news-xxx.fixed.md
.venv/bin/python -m ai_news_agent validate --input data/reports/ai-news-xxx.json --fix
```

## LLM 配置

项目支持任意 OpenAI 兼容接口：

```dotenv
LLM_BASE_URL=https://api.openai.com/v1
LLM_API_KEY=sk-xxx
LLM_MODEL=gpt-4o-mini
```

常见兼容服务：

| 服务 | `LLM_BASE_URL` | 示例模型 |
|------|----------------|----------|
| OpenAI | `https://api.openai.com/v1` | `gpt-4o-mini` |
| DeepSeek | `https://api.deepseek.com/v1` | `deepseek-chat` |
| 通义千问 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` |

接口不支持 `response_format` 时会自动降级为普通 JSON 文本解析；单批失败时仅该批回退规则摘要，不会中断整个任务。

更多输出结构见 `references/report-schema.md`。

## 输出契约

分析 JSON：

```json
{
  "meta": {
    "days": 7, "since": "2026-12-04", "until": "2026-12-11", "llm_enabled": true,
    "validation": {
      "analyze": {
        "checked": 8, "kept": 8, "dropped": 0, "repaired": 1,
        "errors": 1, "warnings": 0, "issues": []
      }
    }
  },
  "count": 8,
  "items": [
    {
      "article": { "id": "repo:owner/name", "title": "owner/name", "url": "..." },
      "analysis": {
        "topic": "AI Agent 框架",
        "tags": ["llm", "agent"],
        "summary": "不超过 200 字的摘要。",
        "importance": 8,
        "generated_by": "llm"
      }
    }
  ]
}
```

Markdown 日报包含：数据窗口、概览表，以及每条条目的类型、主题、标签、发布时间、来源、热度、摘要。

## 故障排查

- **没有新条目**：历史去重生效，使用 `--no-dedupe`，或换一个原始文件。
- **LLM 调用失败**：检查 `LLM_BASE_URL`、Key、模型名和网络；失败批次会自动用规则摘要。
- **摘要质量差**：确认模型能力，或调大 `LLM_TIMEOUT`；规则摘要只截取正文，不擅长归纳。
- **摘要被改写或变短**：多数是校验钩子的中性替换 / 截断；查看 `meta.validation.analyze.issues` 确认原因，必要时用 `--hook-mode warn` 只告警。
- **校验导致退出码 2**：当前为 `strict` 模式且存在错误级问题；改用 `repair` 自动修复，或根据日志修正原始数据。
- **文件不存在**：先运行 `github-collect` skill 采集数据。

## 禁止事项

- 不要输出或写入 API Key。
- 不要手工修改分析 JSON 充当真实模型结果；规则摘要应保留 `generated_by: rule`。
- 不要把未经采集的 URL 直接写进报告。
