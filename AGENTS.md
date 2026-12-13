# AGENTS.md

本文件面向在此仓库中工作的 AI 编码 Agent，说明项目结构、常用命令和约定。

## 项目简介

一个 Python 实现的 AI 情报 Agent：

1. 从 GitHub 采集最近 N 天的 AI 相关仓库、Issue、Discussion；
2. 做相关性过滤、去重、热度排序和数据源均衡；
3. 调用 OpenAI 兼容接口生成主题、标签、≤200 字摘要和重要度；
4. 输出原始 JSON、分析 JSON 和中文 Markdown 日报。

详细使用说明见 `README.md`。

## 目录结构

```text
ai_news_agent/
├── cli.py            # run / collect / analyze 命令
├── config.py         # 环境变量与 .env
├── collector.py      # 查询、过滤、选条、README 补全
├── github_client.py  # GitHub REST / GraphQL，限流重试
├── relevance.py      # AI 关键词相关性
├── analyzer.py       # LLM 批量分析 + 规则兜底
├── hooks.py          # 落盘校验：字段格式 + 摘要质量，支持 repair/warn/strict
├── report.py         # Markdown 渲染
├── storage.py        # JSON / Markdown / 去重状态
└── models.py         # 数据模型
.opencode/
├── agents/ai-news.md # AI 情报 Agent 定义
└── skills/
    ├── github-collect/SKILL.md
    └── ai-news-analysis/SKILL.md
tests/test_core.py    # 不依赖外网的单元测试
```

## 环境与命令

```bash
# 安装
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # 填入 GITHUB_TOKEN、可选 LLM_API_KEY

# 完整流程
.venv/bin/python -m ai_news_agent run

# 分离流程
.venv/bin/python -m ai_news_agent collect --days 7 --max 30
.venv/bin/python -m ai_news_agent analyze
.venv/bin/python -m ai_news_agent analyze --input data/raw/xxx.json --no-dedupe

# 开发验证
pip install -r requirements-dev.txt
.venv/bin/python -m unittest discover -s tests
.venv/bin/ruff check ai_news_agent tests
```

## 关键约定

- 时间窗口使用 UTC 日期；`--days 7` 表示包含今天在内的最近 7 天。
- 原始数据必须先落盘，再做分析；不要在采集失败时分析其他旧数据而不说明来源。
- 摘要目标是简体中文、≤200 字符，禁止编造。
- 历史去重默认开启，重复分析同一批数据时使用 `--no-dedupe`。
- 没有 LLM Key 时自动使用规则摘要，`generated_by` 标记为 `rule`，不要伪装成 LLM 结果。
- 所有落盘数据必须经过 `hooks.py`：采集校验标题 / 来源 / 链接 / 类型 / 重复，分析校验摘要长度与夸张用语；默认 `repair` 模式，`strict` 用于质量闸门。
- 校验已有文件用 `validate` 子命令（`--fix` 只写 `.fixed` 副本），不要为了校验重新采集或重新调用大模型。
- 不要为了“好看”篡改原文事实；摘要被规则兜底后必须把 `generated_by` 改回 `rule`。
- `.env`、`data/`、`.venv/` 不提交；不要输出或写入任何密钥。
- 修改采集或分析逻辑时，同步更新对应 skill 和 README。
- 新增外部网络请求必须设置超时、重试和清晰的错误日志。

## 测试要求

- 单元测试不访问外网；LLM 相关测试使用本地 HTTP mock。
- 改动后至少运行：
  - `.venv/bin/python -m unittest discover -s tests`
  - `.venv/bin/ruff check ai_news_agent tests`
- 涉及真实 GitHub API 的验证，优先使用小范围参数（如 `--max 5 --sources repo`）。

## Agent 与 Skill

- Agent 定义：`.opencode/agents/ai-news.md`，通过 OpenCode 选择 `ai-news` 使用。
- 采集 skill：`github-collect`，对应 `collect` 命令和 `data/raw/*.json`。
- 分析 skill：`ai-news-analysis`，对应 `analyze` 命令和 `data/reports/*`。
- 只有在任务匹配时才加载 skill；skill 中的路径均相对于其所在目录。
