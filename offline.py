"""降级路径：不调用大模型也能出一份报告骨架。

用途有两个：
1. 先看看排版和采集是否正常，再决定要不要花 API 的钱；
2. API 挂掉/额度用完时，当天仍有一份可读的原文摘录，不至于断更。

局限也很直接：没有浓缩、没有翻译、没有选词，只有原文 + 一个粗略的词表。
"""

from __future__ import annotations

from collections import Counter

from collector import Article
from furigana import Node, char_count, plain_text
from report import Report, Section, Vocab

PLACEHOLDER_ZH = "（离线模式：这一段的中文翻译由大模型生成，此处为占位。）"


def build_local_report(
    articles: list[Article], char_budget: int = 1000, max_sections: int = 6
) -> Report:
    sections: list[Section] = []
    total = 0
    for art in articles:
        for para in art.paragraphs:
            if len(sections) >= max_sections:
                break
            if total >= char_budget and sections:
                break
            sections.append(Section(ja=para, zh=PLACEHOLDER_ZH))
            total += char_count(para)
        if len(sections) >= max_sections or total >= char_budget:
            break

    title = articles[0].title if articles else "无标题"
    if len(articles) > 1:
        title = f"{title} ほか{len(articles) - 1}本"

    return Report(title=title, sections=sections, vocab=_extract_vocab(articles), raw="")


def _extract_vocab(articles: list[Article], limit: int = 14) -> list[Vocab]:
    """粗暴选词：统计带读音的汉字词出现次数（≥2 字），取高频。

    只用于占位，真正的选词交给模型。
    """
    counter: Counter[str] = Counter()
    context: dict[str, str] = {}
    for art in articles:
        for para in art.paragraphs:
            text = plain_text(para)
            for node in para:
                if not node.is_ruby or len(node.text) < 2:
                    continue
                if node.text.isdigit():
                    continue
                counter[node.text] += 1
                if node.text not in context:
                    idx = text.find(node.text)
                    if idx >= 0:
                        start = max(0, idx - 8)
                        context[node.text] = text[start : idx + len(node.text) + 8].strip()
    words = [w for w, n in counter.most_common(limit * 2) if len(w) >= 2][:limit]
    return [
        Vocab(word=w, read="", meaning="（待模型补全）", example=context.get(w, ""))
        for w in words
    ]
