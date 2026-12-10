"""摘要版（公开站点用）：只放中文摘要 + 生词表 + 原文链接。

为什么单独做一版：完整报告是「日文改写 + 中文翻译」，那是 NHK 报道的演绎作品，
自己学没问题，公开挂到网上就涉及二次利用。摘要版只留三类内容——
事实性的中文摘要、单词表、以及带署名的原文链接——体积小、风险低、也能帮到别人。

数据模型刻意和精读报告分开，避免两条路径互相污染：
    Brief.items[i].zh   中文摘要（模型写，只准依据导语）
    Brief.items[i].url  原文链接（来自 RSS，不由模型生成）
    Brief.vocab         单词表（单词本身不构成作品）
"""

from __future__ import annotations

import html as htmllib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import llm
import prompt as prompt_mod
from collector import Article
from furigana import plain_text, split_furigana

SUMMARY_MIN, SUMMARY_MAX = 30, 90

# 主题分类：让模型自己判断（NHK 的 RSS 频道名和实际内容对不上，不能直接拿来用）
CATEGORIES = ["社会", "政治", "经济", "国际", "体育", "科学·文化", "生活", "其他"]
_CATEGORY_ALIASES = {
    "社会": "社会",
    "政治": "政治",
    "经济": "经济",
    "経済": "经济",
    "国际": "国际",
    "国際": "国际",
    "体育": "体育",
    "スポーツ": "体育",
    "科学·文化": "科学·文化",
    "科学文化": "科学·文化",
    "科学・文化": "科学·文化",
    "文化": "科学·文化",
    "生活": "生活",
    "暮らし": "生活",
    "其他": "其他",
    "その他": "其他",
}


class BriefError(RuntimeError):
    pass


@dataclass
class BriefItem:
    ja_title: str
    zh: str
    url: str
    published: str = ""
    category: str = ""


@dataclass
class VocabEntry:
    word: str
    read: str = ""
    meaning: str = ""


@dataclass
class Brief:
    title: str
    date: str
    items: list[BriefItem] = field(default_factory=list)
    vocab: list[VocabEntry] = field(default_factory=list)
    model: str = ""
    generated_at: str = ""

    def to_json(self) -> dict:
        return {
            "kind": "brief",
            "title": self.title,
            "date": self.date,
            "model": self.model,
            "generated_at": self.generated_at,
            "items": [
                {
                    "ja_title": i.ja_title,
                    "zh": i.zh,
                    "url": i.url,
                    "published": i.published,
                    "category": i.category,
                }
                for i in self.items
            ],
            "vocab": [
                {"word": v.word, "read": v.read, "meaning": v.meaning} for v in self.vocab
            ],
        }


SYSTEM = (
    "あなたは日本語ニュースを中国語話者の学習者に紹介する編集者です。"
    "与えられた見出しとリード文だけを根拠に、事実だけを短く中国語で要約します。"
    "推測・背景説明・評価を加えません。指定された書式以外は出力しません。"
)

TEMPLATE = """\
以下は NHK ニュースの見出しとリード文です（{n}本）。
中国語話者の日本語学習者向けに、各記事を1文の中国語要約にしてください。

【作業】
1. 記事ごとに、中国語（簡体字）で1文の要約を書く。長さは {smin}〜{smax} 字。
   見出しとリード文に書かれている事実だけを使い、背景・数値・人名・評価を補わない。
   記事の順番は変えない。1記事＝1行。
   さらに、各記事を次の分類から1つ選び、要約の前に〔分類〕の形で付ける：
   社会 / 政治 / 経済 / 国際 / 体育 / 科学·文化 / 生活 / その他
2. 全記事から、日本語学習者が覚えるべき単語を 12〜18 個選ぶ。
   見出し語は辞書形。読み（ひらがな）と中国語の意味を付ける。

【出力書式】これ以外は出力しない
#TITLE
（この日の学習メモの見出し。中国語で20字以内）
#B
〔社会〕（1本目の中国語要約）
#B
〔経済〕（2本目の中国語要約）
（記事の数だけ #B を繰り返す。〔〕の中は日本語で書く）
#V
（単語） :: （よみ） :: （中国語の意味）
（12〜18行）

【禁止事項】
- 日本語の本文を書き写さない。日本語の文を生成しない（単語表の見出し語を除く）。
- 箇条書き記号・番号・太字・Markdown見出し・絵文字を使わない。

【記事】
{articles}
"""


def build_prompt(articles: list[Article]) -> str:
    blocks = []
    for i, art in enumerate(articles, 1):
        category = f"【カテゴリ：{art.category}】\n" if art.category else ""
        body = plain_text([n for p in art.paragraphs for n in p])
        blocks.append(f"--- 記事{i} ---\n{category}【{art.title}】\n{body}")
    return TEMPLATE.format(
        n=len(articles),
        smin=SUMMARY_MIN,
        smax=SUMMARY_MAX,
        articles="\n\n".join(blocks),
    )


def _clean(text: str) -> str:
    text = re.sub(r"^\s*[#＃]{0,3}\s*(TITLE|B|V)\s*[:：]?\s*", "", text)
    text = re.sub(r"\*\*|__|`", "", text).strip()
    return text


def _split_category(text: str) -> tuple[str, str]:
    m = re.match(r"^\s*[〔\[【（(]\s*([^〕\]】）)]{1,8}?)\s*[〕\]】）)]\s*", text)
    if m:
        label = _CATEGORY_ALIASES.get(m.group(1).strip(), "")
        if label:
            return label, text[m.end() :].strip()
    return "", text


def parse(text: str, articles: list[Article], model: str) -> Brief:
    title = ""
    summaries: list[tuple[str, str]] = []
    vocab: list[VocabEntry] = []
    mode = None

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("```"):
            continue
        probe = line.translate(str.maketrans({chr(c): chr(c - 0xFEE0) for c in range(0xFF01, 0xFF5F)}))
        head = re.match(r"^[#＃]{0,3}\s*(TITLE|B|V)\s*[:：]?\s*(.*)$", probe)
        if head:
            mode = head.group(1)
            rest = line[len(line) - len(head.group(2)) :] if head.group(2) else ""
            if mode == "TITLE" and rest:
                title = _clean(rest)
            elif mode == "B" and rest:
                summaries.append(_split_category(_clean(rest)))
            elif mode == "V" and rest:
                entry = _vocab(rest)
                if entry:
                    vocab.append(entry)
            continue
        if mode == "TITLE" and not title:
            title = _clean(line)
        elif mode == "B":
            summaries.append(_split_category(_clean(line)))
        elif mode == "V":
            entry = _vocab(line)
            if entry:
                vocab.append(entry)

    if not summaries:
        raise BriefError("模型输出里没有任何摘要行（#B）")

    items = []
    for idx, art in enumerate(articles):
        category, zh = summaries[idx] if idx < len(summaries) else ("", "")
        items.append(
            BriefItem(
                ja_title=plain_text(split_furigana(art.title)),
                zh=zh,
                url=art.url,
                published=art.published,
                category=category or art.category or "其他",
            )
        )
    if not title:
        title = f"{items[0].published[:10] or datetime.now():%Y-%m-%d} のニュース"
    return Brief(
        title=title,
        date=(articles[0].published or "")[:10] or datetime.now().strftime("%Y-%m-%d"),
        items=items,
        vocab=vocab,
        model=model,
        generated_at=datetime.now().isoformat(timespec="seconds"),
    )


def _vocab(line: str) -> VocabEntry | None:
    parts = [p.strip() for p in re.split(r"\s*(?:::|｜|\t|\|)\s*", _clean(line)) if p.strip()]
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
        if parts and re.fullmatch(r"[\u3041-\u3096\u30a1-\u30fa\u30fcー]{2,}", parts[0]):
            read = parts.pop(0)
    meaning = parts[0] if parts else ""
    return VocabEntry(word=_clean(head), read=read, meaning=_clean(meaning))


def offline(articles: list[Article]) -> Brief:
    """没有模型时：只列标题和链接，不写摘要、不选词。"""
    items = [
        BriefItem(
            ja_title=plain_text(split_furigana(a.title)),
            zh="",
            url=a.url,
            published=a.published,
            category=a.category,
        )
        for a in articles
    ]
    return Brief(
        title="今日のニュース",
        date=(articles[0].published or "")[:10] if articles else "",
        items=items,
        vocab=[],
        model="（未调用模型）",
        generated_at=datetime.now().isoformat(timespec="seconds"),
    )


def generate(articles: list[Article], cfg: llm.LLMConfig | None, on_event=None) -> Brief:
    if cfg is None or not cfg.api_key:
        return offline(articles)
    emit = on_event or (lambda *_a, **_k: None)
    prompt = build_prompt(articles)
    emit(f"调用 {cfg.provider}/{cfg.model}，输入约 {len(prompt)} 字")
    raw = llm.complete(cfg, SYSTEM, prompt)
    emit(f"模型返回 {len(raw)} 字")
    try:
        return parse(raw, articles, cfg.model)
    except BriefError:
        emit("格式不对，重试一次")
        repair = prompt_mod.REPAIR_PROMPT.format(error="摘要行必须以 #B 开头，词表行以 #V 开头")
        raw = llm.complete(cfg, SYSTEM, prompt + "\n\n" + repair)
        return parse(raw, articles, cfg.model)


# ---------------------------------------------------------------- 渲染

CSS = """
:root{--bg:#f4f1e9;--paper:#fffdf7;--ink:#1d2126;--ink-2:#5b6470;--ink-3:#8c938f;
 --line:#e2dccb;--accent:#b0563a;
 --sans:"Inter","PingFang SC","Microsoft YaHei",system-ui,sans-serif;
 --serif:"Hiragino Mincho ProN","Yu Mincho","Noto Serif JP",serif}
@media (prefers-color-scheme: dark){:root{--bg:#14161a;--paper:#1d2126;--ink:#e9ecef;
 --ink-2:#a7b0ba;--ink-3:#7d868f;--line:#2d333a;--accent:#e0836a}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:var(--sans);line-height:1.75;
 padding:44px 20px 60px;-webkit-font-smoothing:antialiased}
.wrap{max-width:720px;margin:0 auto}
.kicker{margin:0 0 8px;font-size:11px;letter-spacing:.2em;text-transform:uppercase;
 color:var(--accent);font-weight:700}
h1{font-family:var(--serif);font-size:27px;margin:0 0 12px;line-height:1.45}
.meta{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 26px;font-size:11.5px;color:var(--ink-3)}
.meta span{border:1px solid var(--line);background:var(--paper);border-radius:999px;padding:2px 10px}
.item{background:var(--paper);border:1px solid var(--line);border-radius:13px;
 padding:16px 18px;margin-bottom:10px;break-inside:avoid}
.item h3{font-family:var(--serif);font-size:15.5px;line-height:1.6;margin:0 0 7px;font-weight:700}
.item p{margin:0;font-size:13.5px;color:var(--ink-2)}
.item .src{display:inline-block;margin-top:9px;font-size:11.5px;color:var(--accent);
 text-decoration:none}
.item .src:hover{text-decoration:underline}
.group{margin-bottom:26px}
.group>h2{display:flex;align-items:center;gap:9px;margin:0 0 11px;font-size:12.5px;
 letter-spacing:.16em;color:var(--ink-3);font-weight:700}
.group>h2::before{content:"";width:5px;height:5px;border-radius:50%;background:var(--accent)}
.group>h2::after{content:"";flex:1;height:1px;background:var(--line)}
.group .count{font-family:var(--mono,monospace);font-size:10.5px;color:var(--ink-3);
 border:1px solid var(--line);border-radius:999px;padding:0 6px;letter-spacing:0}
.vocab{margin-top:30px}
.vocab h2{font-size:13px;letter-spacing:.14em;color:var(--accent);margin:0 0 12px;
 display:flex;align-items:center;gap:10px;font-weight:700}
.vocab h2::after{content:"";flex:1;height:1px;background:var(--line)}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:8px 6px;border-bottom:1px solid var(--line)}
th{font-size:11px;letter-spacing:.08em;color:var(--ink-3);font-weight:600}
td.w{font-family:var(--serif);font-size:15px;width:34%}
td.r{color:var(--accent);font-size:12.5px;width:22%}
footer{margin-top:30px;padding-top:14px;border-top:1px solid var(--line);
 font-size:11.5px;color:var(--ink-3);line-height:1.9}
footer a{color:var(--accent)}
@media print{body{padding:0}.item{break-inside:avoid}}
"""


def render_html(brief: Brief, site_title: str = "每日日语精读") -> str:
    esc = htmllib.escape

    # 分组：按固定主题顺序排，模型给出什么顺序都不影响版面
    order = {name: idx for idx, name in enumerate(CATEGORIES)}
    groups: dict[str, list[BriefItem]] = {}
    for it in brief.items:
        groups.setdefault(it.category or "其他", []).append(it)
    groups = dict(sorted(groups.items(), key=lambda kv: order.get(kv[0], 99)))

    blocks = []
    for name, items in groups.items():
        cards = []
        for it in items:
            zh = it.zh or "（未生成摘要）"
            cards.append(
                '<article class="item">'
                f"<h3>{esc(it.ja_title)}</h3>"
                f"<p>{esc(zh)}</p>"
                + (
                    f'<a class="src" href="{esc(it.url)}" target="_blank" rel="noopener">'
                    "NHK 原文 →</a>"
                    if it.url
                    else ""
                )
                + "</article>"
            )
        blocks.append(
            f'<section class="group"><h2>{esc(name)}'
            f'<span class="count">{len(items)}</span></h2>{"".join(cards)}</section>'
        )
    body = "".join(blocks)

    vocab_html = ""
    if brief.vocab:
        rows = "".join(
            f"<tr><td class=\"w\">{esc(v.word)}</td><td class=\"r\">{esc(v.read)}</td>"
            f"<td>{esc(v.meaning)}</td></tr>"
            for v in brief.vocab
        )
        vocab_html = (
            '<section class="vocab"><h2>今日の単語</h2><table>'
            "<thead><tr><th>单词</th><th>读音</th><th>释义</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></section>"
        )

    return (
        "<!doctype html>\n<html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{esc(brief.title)} ・ {esc(site_title)}</title>"
        f"<style>{CSS}</style></head><body><div class=\"wrap\">"
        f'<p class="kicker">{esc(site_title)}</p>'
        f"<h1>{esc(brief.title)}</h1>"
        f'<div class="meta"><span>{esc(brief.date)}</span>'
        f"<span>{len(brief.items)} 条新闻</span>"
        f"<span>{len(brief.vocab)} 个词</span>"
        f"<span>{esc(brief.model)}</span></div>"
        + body
        + vocab_html
        + "<footer>中文摘要由大模型根据 NHK 公开新闻的标题与导语生成，仅供学习参考；"
        "报道原文的著作权归 NHK 所有，请点上面的链接阅读原文。"
        '<br><a href="index.html">← 返回目录</a></footer>'
        "</div></body></html>\n"
    )


def save(brief: Brief, out_dir: Path) -> dict[str, Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = brief.date or datetime.now().strftime("%Y-%m-%d")
    base = out_dir / f"brief-{stamp}"
    html_path = base.with_suffix(".html")
    json_path = base.with_suffix(".json")
    html_path.write_text(render_html(brief), encoding="utf-8")
    json_path.write_text(json.dumps(brief.to_json(), ensure_ascii=False, indent=2), encoding="utf-8")
    return {"html": html_path, "json": json_path, "base": base}
