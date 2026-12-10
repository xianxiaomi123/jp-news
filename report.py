"""处理层的输出模型与解析器。

模型被要求输出一种「行首标记」格式，而不是 Markdown：

    #TITLE
    見出し
    #S
    日文段落
    #Z
    中文译文
    #V
    単語 :: よみ :: 释义 :: 用例

原因很实际：Markdown 里段落、译文、词汇混排时，靠 `---` 或空行切分极易被模型
的排版小习惯破坏；行首标记即使模型加了粗体、缩进、全角井号，也能稳健切分，
切不出来时还能带着错误信息重试一次。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from furigana import Node, char_count, split_furigana


class ParseError(ValueError):
    pass


@dataclass
class Section:
    ja: list[Node]
    zh: str

    @property
    def chars(self) -> int:
        return char_count(self.ja)


@dataclass
class Vocab:
    word: str
    read: str = ""
    meaning: str = ""
    example: str = ""


@dataclass
class Report:
    title: str
    sections: list[Section] = field(default_factory=list)
    vocab: list[Vocab] = field(default_factory=list)
    raw: str = ""

    @property
    def chars(self) -> int:
        return sum(s.chars for s in self.sections)

    @property
    def vocab_words(self) -> list[str]:
        return [v.word for v in self.vocab if v.word]


_HEADER_RE = re.compile(
    r"^\s*[#＃]{0,3}\s*(TITLE|VOCAB|S|Z|V|P|T)(?=\s|[:：]|$)\s*[:：]?\s*(.*)$"
)
_FENCE_RE = re.compile(r"^\s*```")
# 全角英数字 -> 半角：模型偶尔输出「＃ＴＩＴＬＥ」「＃Ｓ」
_FULLWIDTH = str.maketrans(
    {chr(c): chr(c - 0xFEE0) for c in range(0xFF01, 0xFF5F)} | {"\u3000": " "}
)
_MD_EMPHASIS_RE = re.compile(r"\*\*|__|`")


def _strip_md(text: str) -> str:
    return _MD_EMPHASIS_RE.sub("", text).strip()


def _clean(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^\*{1,3}|\*{1,3}$", "", text).strip()
    text = re.sub(r"^【|】$", "", text).strip()
    return text


def _is_kana(text: str) -> bool:
    return bool(text) and all(
        "\u3041" <= ch <= "\u3096" or "\u30a1" <= ch <= "\u30fa" or ch in "ー・　 "
        for ch in text
    )


def _split_vocab_line(line: str) -> Vocab | None:
    line = _clean(line)
    if not line:
        return None
    # 去掉行首编号「1. 」「1) 」「・」
    line = re.sub(r"^\s*(?:\d{1,2}\s*[.、)）]|[・\-*])\s*", "", line)
    parts = [p.strip() for p in re.split(r"\s*(?:::|｜|\t|\|)\s*", line) if p.strip()]
    if not parts:
        return None

    head = parts[0]
    read = ""
    m = re.match(r"^(.+?)[（(]([\u3041-\u3096\u30a1-\u30fa\u30fcー]+)[）)]$", head)
    if m:
        head, read = m.group(1).strip(), m.group(2).strip()
        parts = parts[1:]
    else:
        parts = parts[1:]
        if parts and _is_kana(parts[0]) and len(parts) >= 2:
            read = parts.pop(0)

    meaning = parts[0] if parts else ""
    if not read and meaning:
        m2 = re.match(r"^[（(]([\u3041-\u3096\u30a1-\u30fa\u30fcー]+)[）)]\s*(.*)$", meaning)
        if m2:
            read, meaning = m2.group(1), m2.group(2)

    example = " :: ".join(parts[1:]) if len(parts) > 1 else ""
    return Vocab(
        word=_clean(head),
        read=read,
        meaning=_clean(meaning),
        example=_clean(example),
    )


def parse_model_output(text: str) -> Report:
    """解析模型输出。容忍代码围栏、全角井号、缩进、多余空行。"""
    lines = [ln for ln in text.splitlines() if not _FENCE_RE.match(ln)]

    title = ""
    sections: list[Section] = []
    vocab: list[Vocab] = []
    mode: str | None = None
    ja_buf: list[str] = []
    zh_buf: list[str] = []
    seen_header = False

    def flush_section() -> None:
        nonlocal ja_buf, zh_buf
        ja = "".join(x.strip() for x in ja_buf).strip()
        zh = "\n".join(x.strip() for x in zh_buf if x.strip()).strip()
        if ja:
            sections.append(Section(ja=split_furigana(ja), zh=zh))
        ja_buf, zh_buf = [], []

    for raw_line in lines:
        line = raw_line.rstrip()
        probe = line.translate(_FULLWIDTH)
        m = _HEADER_RE.match(probe)
        if m and len(line) <= 60:
            tag = m.group(1)
            rest = line[m.start(2) : m.end(2)]
            seen_header = True
            if tag in ("S", "P"):
                flush_section()
                mode = "ja"
                if rest:
                    ja_buf.append(rest)
            elif tag in ("Z", "T"):
                mode = "zh"
                if rest:
                    zh_buf.append(rest)
            elif tag == "TITLE":
                mode = "title"
                title = title or _clean(rest)
            else:  # V / VOCAB
                flush_section()
                mode = "vocab"
                if rest:
                    v = _split_vocab_line(rest)
                    if v:
                        vocab.append(v)
            continue

        stripped = line.strip()
        if not stripped:
            if mode == "zh" and zh_buf:
                zh_buf.append("")
            continue

        if mode == "title" and not title:
            title = _clean(stripped)
        elif mode == "ja":
            ja_buf.append(_strip_md(stripped))
        elif mode == "zh":
            zh_buf.append(_strip_md(stripped))
        elif mode == "vocab":
            v = _split_vocab_line(stripped)
            if v:
                vocab.append(v)

    flush_section()

    # 容错：没有 #S 标记时，尝试按「---」分隔的旧版 Markdown 输出
    if not sections and "---" in text:
        blocks = [b.strip() for b in re.split(r"^\s*-{3,}\s*$", text, flags=re.M) if b.strip()]
        for i in range(0, len(blocks) - 1, 2):
            ja_block, zh_block = blocks[i], blocks[i + 1]
            ja_block = "\n".join(
                ln for ln in ja_block.splitlines() if not ln.strip().startswith(("#", "##", "1."))
            ).strip()
            if ja_block:
                sections.append(Section(ja=split_furigana(ja_block), zh=zh_block))

    if not sections:
        raise ParseError("模型输出里没有找到任何段落标记（#S / #Z）")
    sections = [s for s in sections if s.ja]
    if not sections:
        raise ParseError("段落标记存在，但日文内容为空")

    return Report(title=_clean_title(title), sections=sections, vocab=vocab, raw=text)


def _clean_title(title: str) -> str:
    """标题里不该出现注音：模型偶尔写「個人情報漏（じょうほう）えい」，这里剥掉。"""
    from furigana import plain_text

    cleaned = plain_text(split_furigana(title or "")).strip()
    return cleaned or "（无标题）"


def to_markdown(report: Report, meta: dict | None = None) -> str:
    """同时导出一份 Markdown，方便丢进 Obsidian / Anki。"""
    from furigana import to_furigana_text

    out = [f"# {report.title}", ""]
    if meta:
        out.append("　".join(f"{k}：{v}" for k, v in meta.items()))
        out.append("")
    for s in report.sections:
        out.append(to_furigana_text(s.ja))
        out.append("")
        if s.zh:
            out.append(f"> {s.zh}")
            out.append("")
    if report.vocab:
        out.append("## 核心词汇")
        out.append("")
        out.append("| 词形 | 读音 | 释义 | 原文 |")
        out.append("| --- | --- | --- | --- |")
        for v in report.vocab:
            example = v.example.replace("|", "\\|")
            out.append(f"| {v.word} | {v.read} | {v.meaning} | {example} |")
    return "\n".join(out) + "\n"
