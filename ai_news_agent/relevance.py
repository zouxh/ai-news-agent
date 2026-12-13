"""AI 相关性判断：用关键词模式过滤搜索 API 带来的噪声。"""

from __future__ import annotations

import re

# 覆盖面优先，避免 "AI/ML" 类词被漏掉；后续会用词边界控制误匹配。
AI_TERMS: tuple[str, ...] = (
    "ai",
    "artificial intelligence",
    "machine learning",
    "deep learning",
    "llm",
    "large language model",
    "gpt",
    "chatgpt",
    "openai",
    "anthropic",
    "claude",
    "gemini",
    "llama",
    "mistral",
    "qwen",
    "deepseek",
    "transformer",
    "diffusion",
    "stable diffusion",
    "midjourney",
    "sora",
    "agent",
    "multi-agent",
    "rag",
    "retrieval augmented generation",
    "mcp",
    "model context protocol",
    "aigc",
    "generative ai",
    "genai",
    "copilot",
    "embedding",
    "fine-tuning",
    "inference",
    "neural network",
    "computer vision",
    "nlp",
    "multi-modal",
    "multimodal",
    "人工智能",
    "大模型",
    "机器学习",
    "深度学习",
    "智能体",
    "生成式",
    "多模态",
    "神经网络",
    "自然语言处理",
    "开源模型",
)


def _term_pattern(term: str) -> str:
    """为单个关键词生成带边界的正则片段。"""
    if re.search(r"[\u4e00-\u9fff]", term):
        return re.escape(term)
    # 英文词组内部允许任意空白，例如 "large language model"。
    body = r"\s+".join(re.escape(part) for part in term.split())
    return rf"\b{body}s?\b"


AI_PATTERN = re.compile("|".join(_term_pattern(term) for term in AI_TERMS), re.IGNORECASE)


def ai_match_terms(text: str) -> list[str]:
    """返回文本中命中的 AI 关键词（去重、保持出现顺序）。"""
    if not text:
        return []
    seen: set[str] = set()
    matches: list[str] = []
    for match in AI_PATTERN.finditer(text):
        term = match.group(0).lower()
        if term not in seen:
            seen.add(term)
            matches.append(term)
    return matches


def ai_relevance_score(text: str) -> int:
    """命中的不同关键词数量，用于排序与规则兜底。"""
    return len(ai_match_terms(text))


def is_ai_related(text: str, min_hits: int = 1) -> bool:
    """文本是否与 AI 相关。"""
    if not text:
        return False
    hits = 0
    for _ in AI_PATTERN.finditer(text):
        hits += 1
        if hits >= min_hits:
            return True
    return False
