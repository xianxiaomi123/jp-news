"""假名（振り仮名）处理：解析、序列化、HTML 渲染与词汇高亮。

数据模型很简单：一段日文 = 一串 Node。
    Node("地震", "じしん")  -> 汉字词，带读音
    Node("が起きた。")      -> 普通文本

大模型输出、NHK 原始 HTML、纯文本三种入口都会先被归一化成 Node 列表，
这样渲染层不需要关心来源，也不会把 HTML 注入进来。

注音约定（与 NHK Easy 一致）：只标注汉字部分。
    電子書籍（でんししょせき） / 貸（か）し出（だ）し / 始（はじ）める / 静（しず）か
带送假名的词因此会被切成多个 Node，所以高亮必须在「纯文本层」做，
再把结果映射回 Node，否则「求める」「貸し出し」这类词永远标不上。
"""

from __future__ import annotations

import html as htmllib
import re
from dataclasses import dataclass

_KANJI_CHARS = "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff々〆"
_KANA_CHARS = "\u3041-\u3096\u30a1-\u30fa\u30fc\u30fd\u30fe"

KANJI_RE = re.compile(f"[{_KANJI_CHARS}]+")
KANA_RE = re.compile(f"[{_KANA_CHARS}]")

# 「漢字（かんじ）」内联注音：括号里必须是假名，因此「（注）」「（500人）」不会误配。
# 数字前缀用于「3,000冊（さつ）」；刻意不含「、」，否则「は、今月（こんげつ）」会把顿号吞进词里。
FURI_RE = re.compile(
    f"([0-9０-９,.，]*[{_KANJI_CHARS}]+)[（(]([{_KANA_CHARS}\\s]{{1,20}})[）)]"
)


@dataclass
class Node:
    """一段带可选读音的文本。read 为 None 表示普通文本。"""

    text: str
    read: str | None = None

    @property
    def is_ruby(self) -> bool:
        return self.read is not None


# ---------------------------------------------------------------- 解析


def split_furigana(text: str) -> list[Node]:
    """把「漢字（かんじ）」内联注音文本切成 Node 列表。"""
    nodes: list[Node] = []
    pos = 0
    for m in FURI_RE.finditer(text):
        if m.start() > pos:
            nodes.append(Node(text[pos : m.start()]))
        reading = m.group(2).strip()
        nodes.append(Node(m.group(1), reading or None))
        pos = m.end()
    if pos < len(text):
        nodes.append(Node(text[pos:]))
    return [n for n in nodes if n.text]


def to_furigana_text(nodes: list[Node]) -> str:
    """Node 列表 -> 「漢字（かんじ）」内联注音文本（喂给模型、导出 Markdown 用）。"""
    return "".join(f"{n.text}（{n.read}）" if n.read else n.text for n in nodes)


def plain_text(nodes: list[Node]) -> str:
    """去掉读音后的纯文本。"""
    return "".join(n.text for n in nodes)


def char_count(nodes: list[Node]) -> int:
    return len(re.sub(r"\s", "", plain_text(nodes)))


def has_kana(text: str) -> bool:
    return bool(KANA_RE.search(text))


def normalize_paragraph(nodes: list[Node]) -> list[Node]:
    """合并相邻文本节点、压平空白、去掉段首段尾空白。"""
    merged: list[Node] = []
    for n in nodes:
        if not n.is_ruby:
            n = Node(re.sub(r"[ \t\u3000]+", " ", n.text))
        if merged and not merged[-1].is_ruby and not n.is_ruby:
            merged[-1] = Node(merged[-1].text + n.text)
        else:
            merged.append(n)
    while merged and not merged[0].is_ruby:
        stripped = merged[0].text.lstrip()
        if stripped:
            merged[0] = Node(stripped)
            break
        merged.pop(0)
    while merged and not merged[-1].is_ruby:
        stripped = merged[-1].text.rstrip()
        if stripped:
            merged[-1] = Node(stripped)
            break
        merged.pop()
    return [n for n in merged if n.text]


# ---------------------------------------------------------------- 渲染


def _match_ranges(text: str, words: list[str]) -> list[tuple[int, int]]:
    """在纯文本上找词表命中（长词优先，不重叠）。"""
    ranges: list[tuple[int, int]] = []
    i, n = 0, len(text)
    while i < n:
        hit = next((w for w in words if text.startswith(w, i)), None)
        if hit:
            ranges.append((i, i + len(hit)))
            i += len(hit)
        else:
            i += 1
    return ranges


def render(
    nodes: list[Node],
    vocab: list[str] | tuple[str, ...] = (),
    ruby: bool = True,
    newline: str = "<br>",
) -> str:
    """Node 列表 -> 安全 HTML（可选 <ruby> 注音与 <mark> 高亮）。"""
    words = sorted({w for w in vocab if w}, key=len, reverse=True)

    # 1. 展平成「纯文本 + 每个字符属于哪个 Node」
    owner: list[int] = []
    chars: list[str] = []
    for idx, node in enumerate(nodes):
        for ch in node.text:
            chars.append(ch)
            owner.append(idx)
    flat = "".join(chars)

    marked = [False] * len(flat)
    if words:
        for start, end in _match_ranges(flat, words):
            for k in range(start, end):
                marked[k] = True

    # 2. 把标记按 Node 汇总
    flags: dict[int, list[bool]] = {}
    for k, idx in enumerate(owner):
        flags.setdefault(idx, []).append(marked[k])

    # 3. 逐 Node 输出
    out: list[str] = []
    for idx, node in enumerate(nodes):
        if node.text == "\n":
            out.append(newline)
            continue
        node_flags = flags.get(idx, [False] * len(node.text))
        covered = any(node_flags)

        if node.is_ruby:
            inner = htmllib.escape(node.text)
            if covered:
                inner = f'<mark class="kw">{inner}</mark>'
            if ruby:
                out.append(f"<ruby>{inner}<rt>{htmllib.escape(node.read or '')}</rt></ruby>")
            else:
                out.append(f'{inner}<span class="furi">（{htmllib.escape(node.read or "")}）</span>')
            continue

        if not covered:
            out.append(htmllib.escape(node.text))
            continue

        buf: list[str] = []
        in_mark = False
        for ch, flag in zip(node.text, node_flags):
            if ch == "\n":
                if in_mark:
                    buf.append("</mark>")
                    in_mark = False
                buf.append(newline)
                continue
            if flag and not in_mark:
                buf.append('<mark class="kw">')
                in_mark = True
            elif not flag and in_mark:
                buf.append("</mark>")
                in_mark = False
            buf.append(htmllib.escape(ch))
        if in_mark:
            buf.append("</mark>")
        out.append("".join(buf))
    html_out = "".join(out)
    if words:
        # 相邻的 <mark> 合并，避免一个词被切成多段时出现缝隙
        html_out = html_out.replace('</mark><mark class="kw">', "")
    return html_out
