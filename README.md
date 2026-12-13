# AI 热门情报 Agent

从 GitHub 采集最近 7 天的 AI 相关热门条目（仓库 / Issue / Discussion），自动完成：

- **采集**：调用 GitHub Search API，按关键词 + 时间窗口批量搜索；
- **过滤**：关键词相关性校验，剔除 "rain / mail" 这类误匹配；Issue / 讨论还要求标题命中，或正文命中多个 AI 关键词；
- **排序**：按 Star、Reaction、评论数与相关性折算热度；
- **补全**：为靠前的仓库抓取 README，提升摘要质量；
- **分析**：调用 OpenAI 兼容接口，生成 **主题 / 标签 / 不超过 200 字的摘要 / 重要度**；
- **落地**：输出原始 JSON、结构化分析 JSON 和中文 Markdown 日报；
- **去重**：记录历史条目，定时运行时只分析新内容。

## 目录结构

```text
.
├── ai_news_agent/
│   ├── cli.py            # run / collect / analyze 命令
│   ├── config.py         # 环境变量 / .env 配置
│   ├── collector.py      # 查询构造、过滤、去重、排序、详情补全
│   ├── github_client.py  # GitHub REST / GraphQL 客户端（限流与重试）
│   ├── relevance.py      # AI 关键词相关性与噪声过滤
│   ├── analyzer.py       # LLM 批量分析 + 规则兜底
│   ├── hooks.py          # 落盘前的格式校验、摘要校验与自动修复
│   ├── report.py         # Markdown 报告渲染
│   ├── storage.py        # JSON / Markdown 落盘与历史去重
│   └── models.py         # 数据模型
├── .opencode/
│   ├── agents/ai-news.md              # OpenCode Agent 定义
│   └── skills/
│       ├── github-collect/SKILL.md    # 采集 skill
│       └── ai-news-analysis/SKILL.md  # 分析 skill
├── tests/test_core.py    # 不依赖网络的单元测试
├── AGENTS.md             # 项目级 Agent 说明
├── pyproject.toml        # ruff 配置
├── .env.example
├── requirements.txt
├── requirements-dev.txt  # ruff 等开发依赖
└── data/                 # 运行后生成：raw / reports / state
```

## 快速开始

要求 Python 3.9+。

```bash
cd /Volumes/study/aigc
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# 编辑 .env，至少填入 GITHUB_TOKEN 和 LLM_API_KEY
```

> 如果运行 `python3` 时出现 `xcrun: error: invalid active developer path`，说明系统的 Python / Xcode Command Line Tools 不可用，需要先修复 Python 环境（或改用独立的 Python 3.12 运行时）后重建虚拟环境。

运行：

```bash
python -m ai_news_agent run
```

`run` 是默认命令，下面写法等价：

```bash
python -m ai_news_agent
```

### 配置说明

| 变量 | 说明 | 默认值 |
|------|------|--------|
| `GITHUB_TOKEN` | GitHub Token，公开数据只读即可，无需写权限 | 空（匿名，限流严格） |
| `AI_NEWS_DAYS` | 时间窗口（天） | `7` |
| `AI_NEWS_MAX_ARTICLES` | 单次最多分析条目数 | `30` |
| `AI_NEWS_PER_PAGE` | 每个搜索查询返回条数 | `20` |
| `AI_NEWS_MIN_STARS` | 仓库最低 Star 数 | `0` |
| `AI_NEWS_SOURCES` | 数据源：`repo,issue,discussion` | 全部 |
| `AI_NEWS_FETCH_DETAILS` | 是否抓取 README | `true` |
| `AI_NEWS_DEDUPE_HISTORY` | 是否按历史去重 | `true` |
| `AI_NEWS_OUTPUT_DIR` | 输出目录 | `data` |
| `AI_NEWS_HOOKS` | 是否启用落盘校验 | `true` |
| `AI_NEWS_HOOK_MODE` | 校验模式：`repair` / `warn` / `strict` | `repair` |
| `AI_NEWS_SUMMARY_LIMIT` | 摘要长度上限（字符） | `200` |
| `AI_NEWS_BANNED_PHRASES` | 追加的夸张用语，逗号分隔 | 空（内置词表生效） |
| `LLM_BASE_URL` | OpenAI 兼容接口地址 | `https://api.openai.com/v1` |
| `LLM_API_KEY` | 接口密钥（也兼容 `OPENAI_API_KEY`） | 空 |
| `LLM_MODEL` | 模型名 | `gpt-4o-mini` |
| `LLM_BATCH_SIZE` | 每次请求分析多少条 | `6` |
| `LLM_TIMEOUT` | LLM 请求超时（秒） | `60` |

任一 OpenAI 兼容服务都可以接入，例如 DeepSeek：

```dotenv
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_API_KEY=sk-xxx
LLM_MODEL=deepseek-chat
```

> Discussion 搜索使用 GraphQL，必须有 `GITHUB_TOKEN`；没有 Token 时会自动跳过，不影响仓库和 Issue 采集。

### 常用命令

```bash
# 完整流程：采集 + 分析
python -m ai_news_agent run

# 只采集，原始数据落盘到 data/raw/
python -m ai_news_agent collect --days 7 --max 30

# 分析最新一次采集结果（默认取 data/raw/ 下最新文件）
python -m ai_news_agent analyze

# 分析指定原始文件；--no-dedupe 强制重新分析全部条目
python -m ai_news_agent analyze --input data/raw/xxx.json --no-dedupe

# 只看仓库，最多 20 条
python -m ai_news_agent run --sources repo --max 20

# 时间窗口改成 3 天，只看 100 Star 以上的项目
python -m ai_news_agent run --days 3 --min-stars 100

# 不调用大模型，用规则摘要（零成本，便于先验证流程）
python -m ai_news_agent run --no-llm

# 追加自定义仓库搜索语句（自动补 created 时间条件）
python -m ai_news_agent run --query 'topic:rag' --query 'topic:mcp'

# 校验默认自动修复；strict 模式下发现问题直接失败，便于定时任务把关
python -m ai_news_agent analyze --hook-mode strict

# 只看问题、不改数据
python -m ai_news_agent analyze --hook-mode warn

# 完全关闭落盘校验
python -m ai_news_agent run --no-hooks

# 校验已有文件（不采集、不调用大模型）
python -m ai_news_agent validate --input data/raw/xxx.json
python -m ai_news_agent validate --input data/reports/xxx.json

# 按规则修复，写入 xxx.fixed.json / xxx.fixed.md，不改动原文件
python -m ai_news_agent validate --input data/reports/xxx.json --fix
```

## Agent 与 Skill

项目内置一个 OpenCode Agent 和两个可独立调用的 Skill：

| 类型 | 位置 | ID / 说明 |
|------|------|-----------|
| Agent | `.opencode/agents/ai-news.md` | `ai-news`，负责完整的情报采集与分析流程 |
| 采集 Skill | `.opencode/skills/github-collect/SKILL.md` | `github-collect`，对应 `collect` 命令 |
| 分析 Skill | `.opencode/skills/ai-news-analysis/SKILL.md` | `ai-news-analysis`，对应 `analyze` 命令 |

在 OpenCode 中可以直接选择 `ai-news` Agent，或者在对话里显式加载 skill：

```text
使用 github-collect skill 采集最近 7 天的 AI 条目
使用 ai-news-analysis skill 分析最新的原始数据并生成日报
```

Skill 会按需自动发现，无需额外配置；`AGENTS.md` 则提供给所有在本仓库工作的编码 Agent 作为项目约定。

## 输出

`run` 或 `collect` + `analyze` 会生成：

```text
data/
├── raw/
│   └── ai-news-raw-20261211-223000.json    # 采集到的原始条目
├── reports/
│   ├── ai-news-20261211-223000.json        # 分析后的结构化结果
│   └── ai-news-20261211-223000.md          # 中文日报
└── state/
    └── seen.json                           # 历史去重状态（保留 30 天）
```

Markdown 日报包含：

- 数据窗口、数据源、条目数、生成时间；
- 按重要度排序的概览表；
- 每条目的：**标题、类型、主题、标签、发布时间、源地址、热度、摘要**。

分析 JSON 中每条记录形如：

```json
{
  "article": {
    "id": "repo:acme/ai-agent",
    "kind": "repo",
    "title": "acme/ai-agent",
    "url": "https://github.com/acme/ai-agent",
    "published_at": "2026-12-10T08:00:00Z",
    "description": "An LLM agent framework",
    "stars": 1234,
    "topics": ["llm", "agents"],
    "score": 8.6
  },
  "analysis": {
    "topic": "AI Agent 框架",
    "tags": ["llm", "agent", "framework"],
    "summary": "一个用于构建多智能体应用的轻量框架，支持工具调用与记忆管理。",
    "importance": 8,
    "generated_by": "llm"
  }
}
```

## 落盘校验 Hooks

写文件之前会经过两道校验，避免脏数据进入 `data/`：

| 阶段 | 触发时机 | 校验内容 |
|------|----------|----------|
| `collect` | 原始 JSON 落盘前 | 标题、来源仓库、链接、类型、发布时间、正文长度、重复条目 |
| `analyze` | 分析 JSON / Markdown 落盘前 | 摘要长度与空值、夸张用语、主题、标签、重要度 |

`collect` 阶段：

- **错误（不可修复即丢弃）**：缺少 `id` / 标题 / 来源仓库 / 链接，链接格式非法，类型不在 `repo,issue,discussion` 中，重复条目；
- **可修复**：来源仓库为空时从链接推导；
- **告警**：缺少或非法发布时间、标题超过 300 字、正文超过 20000 字符（截断）、负数热度指标（重置为 0）。

`analyze` 阶段：

- **摘要**：为空或少于 8 字 → 规则摘要兜底；超过 200 字 → 截断；命中夸张用语 → 先替换为中性表达，无法替换时整条改用规则摘要（`generated_by` 标记为 `rule`）；
- **夸张用语**：内置「遥遥领先、功能强大、最强、顶级、极致、完美、颠覆性、吊打、一键搞定、game-changing、revolutionary」等词表，可用 `AI_NEWS_BANNED_PHRASES` 追加；
- **其他字段**：主题为空 → 规则推导，超长截断；标签为空 → 规则推导，去重并限制 6 个；重要度越界 → 收敛到 1–10；
- **提示**：大模型摘要不含中文时给出告警，便于人工检查。

三种模式：

- `repair`（默认）：能修的自动修，修不好的条目丢弃，流程继续；
- `warn`：只记录问题，不修改数据；
- `strict`：出现错误级问题时直接终止，退出码 `2`，适合放进定时任务做质量闸门。

校验结果写入 JSON 的 `meta.validation`：

```json
{
  "validation": {
    "collect": {"checked": 30, "kept": 30, "dropped": 0, "repaired": 0, "errors": 0, "warnings": 0, "issues": []},
    "analyze": {"checked": 30, "kept": 30, "dropped": 0, "repaired": 2, "errors": 1, "warnings": 1, "issues": []}
  }
}
```

有修复、丢弃或告警时，Markdown 日报头部会显示一行「校验：修复 N 处 · 丢弃 N 条 · 告警 N 条」。

> 规则摘要来自原文摘录。如果原文本身含营销用语，兜底后仍可能保留，此时会额外告警，而不会为了“干净”篡改原文。

### 校验已有文件

`validate` 命令可以离线检查 `data/raw/` 或 `data/reports/` 里已有的 JSON，不会重新采集，也不会调用大模型：

```bash
# 自动识别内容：带 analysis 字段视为分析报告，否则视为原始数据
python -m ai_news_agent validate --input data/raw/ai-news-raw-20261212-103821.json
python -m ai_news_agent validate --input data/reports/ai-news-20261213-035739.json

# 修复副本：原始文件保持不变
python -m ai_news_agent validate --input data/reports/xxx.json --fix
```

- 默认使用 `warn` 模式，只报告不修改；有错误级问题时退出码为 `1`。
- `--fix` 等价于 `repair` 模式，修复结果写入同目录的 `<原名>.fixed.json`；分析报告还会同时生成 `<原名>.fixed.md`。
- `--hook-mode strict` 遇错立即终止，退出码为 `2`，适合接入 CI 或定时任务。

## 工作流程

```text
python -m ai_news_agent collect          python -m ai_news_agent analyze
          │                                        │
          ▼                                        │
   GitHub Search API                               │
   多组关键词查询（仓库 / Issue / Discussion）        │
          │                                        │
          ▼                                        │
   相关性过滤 → 去重 → 均衡选条 → 补充 README         │
          │                                        │
          ▼                                        │
   格式校验（hooks）→ 修复 / 丢弃                    │
          │                                        │
          ▼                                        ▼
   data/raw/*.json  ───────────────────→  历史去重（只分析新条目）
                                                   │
                                                   ▼
                                      LLM 批量分析 / 规则摘要兜底
                                                   │
                                                   ▼
                                       摘要校验（hooks）→ 修复 / 兜底
                                                   │
                                                   ▼
                                     data/reports/*.json + *.md
```

- `run` = `collect` + `analyze`；
- `collect` 只负责采集并保存原始 JSON；
- `analyze` 读取原始 JSON，生成分析结果与日报，可单独重复运行。

评分逻辑：

- 仓库：`log(1 + stars)`；
- Issue / Discussion：`1.6 · log(1 + reactions) + log(1 + comments)`；
- 再叠加 AI 关键词命中数，避免只按热度排序；
- 选条时按数据源均衡分配名额，避免高 Star 仓库挤占 Issue / 讨论的位置。

## 定时运行

macOS / Linux 的 cron：

```cron
0 9 * * * cd /Volumes/study/aigc && .venv/bin/python -m ai_news_agent run >> data/agent.log 2>&1
```

GitHub Actions 示例：

```yaml
name: ai-news
on:
  schedule:
    - cron: "0 1 * * *"
  workflow_dispatch:
jobs:
  run:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.11"
      - run: pip install -r requirements.txt
      - run: python -m ai_news_agent run
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
          LLM_API_KEY: ${{ secrets.LLM_API_KEY }}
          LLM_BASE_URL: ${{ vars.LLM_BASE_URL }}
          LLM_MODEL: ${{ vars.LLM_MODEL }}
      - uses: actions/upload-artifact@v4
        with:
          name: ai-news-report
          path: data/
```

## 测试

```bash
pip install -r requirements-dev.txt   # 开发依赖（ruff）
python -m unittest discover -s tests -v
.venv/bin/ruff check ai_news_agent tests
```

测试不访问网络，覆盖相关性过滤、字段映射、摘要截断、JSON 解析、Markdown 渲染、去重状态读写、落盘校验（字段缺失 / 重复 / 摘要超长 / 夸张用语 / 三种模式），以及本地模拟 OpenAI 接口（含不支持 `response_format` 的降级场景）。

## 已知限制与扩展方向

- GitHub Search 对“文章”语义覆盖有限，目前以仓库、Issue、Discussion 为主；如需真正的新闻文章，可增加 RSS 数据源适配器。
- 匿名访问搜索限流为 10 次/分钟、核心接口 60 次/小时，建议配置 `GITHUB_TOKEN`。
- 摘要质量取决于所选模型；接口不可用时会自动退回规则摘要，流程不会中断。
- 历史去重默认开启，同一天重复运行可能得到 0 条新结果，可加 `--no-dedupe` 重跑。
- 夸张用语词表是启发式的，技术语境中的正常用法也可能被替换；需要时用 `AI_NEWS_BANNED_PHRASES` 调整，或改用 `--hook-mode warn` 只观察不改写。
- 可扩展点：SQLite 存储、邮件/飞书推送、按主题分组日报、文章正文抓取。
