"""原创讲解版（Lesson）：每天几张小卡，每张 = 中文摘要 + 单词 + 语法点 + 原创例句 + 3 选 1 小题。

为什么另起一版：摘要版仍然是「对 NHK 报道的复述」，一旦收费就是商业性使用。
这一版里，新闻只保留**标题引用 + 链接 + 一句中文事实摘要**，其余全部是原创的教学内容
（语法讲解、自己造的例句、自制题目）。这样既能卖，也不会踩到转载的红线。

另外加了一道机器检查：例句如果和原文导语有 ≥10 个字的连续重合，直接丢掉——
模型偶尔会「顺手把原文抄进例句」，这里不能只靠提示词约束。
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

SUMMARY_MIN, SUMMARY_MAX = 25, 60
LEVELS = ("N5", "N4", "N3", "N2", "N1")
CATEGORIES = ["社会", "政治", "经济", "国际", "体育", "科学·文化", "生活", "其他"]
_CATEGORY_ALIASES = {
    "社会": "社会", "政治": "政治", "经济": "经济", "経済": "经济",
    "国际": "国际", "国際": "国际", "体育": "体育", "スポーツ": "体育",
    "科学·文化": "科学·文化", "科学文化": "科学·文化", "科学・文化": "科学·文化",
    "文化": "科学·文化", "生活": "生活", "暮らし": "生活", "其他": "其他", "その他": "其他",
}


class LessonError(RuntimeError):
    pass


@dataclass
class Word:
    word: str
    read: str = ""
    meaning: str = ""


@dataclass
class Example:
    ja: str
    zh: str = ""


@dataclass
class Grammar:
    name: str
    connect: str = ""
    note: str = ""
    level: str = ""


@dataclass
class Quiz:
    question: str
    correct: str
    wrongs: list[str] = field(default_factory=list)
    explanation: str = ""


@dataclass
class LessonItem:
    category: str
    title: str
    url: str = ""
    summary: str = ""
    words: list[Word] = field(default_factory=list)
    grammar: Grammar | None = None
    examples: list[Example] = field(default_factory=list)
    quiz: Quiz | None = None
    dropped_examples: int = 0


@dataclass
class Lesson:
    title: str
    date: str
    items: list[LessonItem] = field(default_factory=list)
    model: str = ""
    generated_at: str = ""

    @property
    def word_count(self) -> int:
        return sum(len(i.words) for i in self.items)

    @property
    def quiz_count(self) -> int:
        return sum(1 for i in self.items if i.quiz)

    def to_json(self) -> dict:
        return {
            "kind": "lesson",
            "title": self.title,
            "date": self.date,
            "model": self.model,
            "generated_at": self.generated_at,
            "items": [
                {
                    "category": i.category,
                    "title": i.title,
                    "url": i.url,
                    "summary": i.summary,
                    "words": [{"word": w.word, "read": w.read, "meaning": w.meaning} for w in i.words],
                    "grammar": (
                        {
                            "name": i.grammar.name,
                            "connect": i.grammar.connect,
                            "note": i.grammar.note,
                            "level": i.grammar.level,
                        }
                        if i.grammar
                        else None
                    ),
                    "examples": [{"ja": e.ja, "zh": e.zh} for e in i.examples],
                    "quiz": (
                        {
                            "question": i.quiz.question,
                            "correct": i.quiz.correct,
                            "wrongs": i.quiz.wrongs,
                            "explanation": i.quiz.explanation,
                        }
                        if i.quiz
                        else None
                    ),
                }
                for i in self.items
            ],
        }


SYSTEM = (
    "あなたは日本語教師です。中国語話者の学習者向けに、短い学習カードを作ります。"
    "例文と問題は自分で新しく作り、記事の文を写しません。指定された書式だけを出力します。"
)

TEMPLATE = """\
以下は NHK ニュースの見出しとリード文です（{n}本）。
これを材料に、日本語学習者向けの学習カードを作ってください。記事ごとに1枚です。

【各カードに作るもの】
1. 中国語（簡体字）で1文の要約（{smin}〜{smax}字）。**必ず中国語で書く。日本語で書いてはいけない。**
   見出しとリード文にある事実だけ。評価・背景・推測を足さない。
2. 重要な日本語単語を 3〜5 個。見出し語（辞書形）・読み（ひらがな）・中国語の意味。
3. その記事に関係する文法項目を1つ。「文法名 :: 接続 :: 中国語の説明 :: JLPTレベル(N5〜N1)」。
4. その文法を使った例文を2つ。**必ず自分で新しく作る**。記事の文を写したり、語順だけ変えたりしない。
   場面は学習者に身近なもの（学校・アルバイト・旅行・買い物）にする。
   「日本語例文 :: 中国語訳」の形。
5. 3択の確認問題を1つ。**文法か単語の使い方**を問う問題にする。記事の文をそのまま問題文にしない。
   「問題文 :: 正解 :: 誤答1 :: 誤答2 :: 中国語の解説」。
   例：「〜と称する」の使い方として正しいものはどれか :: 彼は自分の会社を「研究所」と称している :: 彼は自分の会社を「研究所」と称しているところだ :: 彼は自分の会社を「研究所」と称される :: 「称する」は「言う」より改まった言い方で、自分の側の名称を述べるときに使う。

【出力書式】これ以外は出力しない
#TITLE
（中国語のタイトル。20字以内）
#ITEM
〔社会〕（記事の見出しをそのまま引用）
#SUM
（中国語の要約）
#W
（単語） :: （よみ） :: （中国語の意味）
（3〜5行）
#G
（文法名） :: （接続） :: （中国語の説明） :: （N3）
#E
（例文） :: （中国語訳）
#E
（例文2） :: （中国語訳）
#Q
（問題文） :: （正解） :: （誤答1） :: （誤答2） :: （解説）
（記事の数だけ #ITEM 〜 #Q を繰り返す）

【禁止事項】
- 記事の本文を写さない。例文にリード文の表現をそのまま長く使わない。
- 日本語で長い説明文を書かない（学習カードなので簡潔に）。
- 箇条書き記号・番号・太字・Markdown見出し・絵文字を使わない。

【記事】
{articles}
"""


def build_prompt(articles: list[Article]) -> str:
    blocks = []
    for i, art in enumerate(articles, 1):
        lead = plain_text([n for p in art.paragraphs for n in p])
        blocks.append(f"--- 記事{i} ---\n【{art.title}】\n{lead}")
    return TEMPLATE.format(n=len(articles), smin=SUMMARY_MIN, smax=SUMMARY_MAX, articles="\n\n".join(blocks))


def _split(text: str, sep: str = "::") -> list[str]:
    return [p.strip() for p in re.split(rf"\s*{re.escape(sep)}\s*", text) if p.strip()]


def _clean(text: str) -> str:
    text = re.sub(r"\*\*|__|`", "", text).strip()
    return text.strip("（）() ")


_CATEGORY_RE = re.compile(r"^\s*[〔\[【（(]\s*([^〕\]】）)]{1,8}?)\s*[〕\]】）)]\s*")


def _split_category(text: str) -> tuple[str, str]:
    m = _CATEGORY_RE.match(text)
    if m:
        label = _CATEGORY_ALIASES.get(m.group(1).strip(), "")
        if label:
            return label, text[m.end() :].strip()
    return "", text


def longest_common(a: str, b: str) -> int:
    if not a or not b:
        return 0
    prev = [0] * (len(b) + 1)
    best = 0
    for ch in a:
        cur = [0] * (len(b) + 1)
        for j, other in enumerate(b, 1):
            if ch == other:
                cur[j] = prev[j - 1] + 1
                best = max(best, cur[j])
        prev = cur
    return best


def _kana_ratio(text: str) -> float:
    if not text:
        return 0.0
    kana = sum(1 for ch in text if "\u3041" <= ch <= "\u3096" or "\u30a1" <= ch <= "\u30fa")
    return kana / len(text)


def parse(text: str, articles: list[Article], model: str, max_overlap: int = 10) -> Lesson:
    title = ""
    items: list[LessonItem] = []
    current: LessonItem | None = None
    mode: str | None = None

    def ensure() -> LessonItem:
        nonlocal current
        if current is None:
            current = LessonItem(category="其他", title="")
            items.append(current)
        return current

    def apply(tag: str, payload: str) -> None:
        """把一行内容按当前标签塞进当前卡片；格式不对就忽略，不制造脏数据。"""
        nonlocal title, current
        payload = payload.strip()
        if not payload:
            return
        if tag == "TITLE":
            title = _clean(payload)
            return
        if tag == "ITEM":
            category, ja_title = _split_category(_clean(payload))
            current = LessonItem(category=category or "其他", title=plain_text(split_furigana(ja_title)))
            items.append(current)
            return
        if tag == "SUM":
            item = ensure()
            item.summary = (item.summary + " " + _clean(payload)).strip()
            return
        parts = _split(_clean(payload))
        if tag == "W" and len(parts) >= 2:
            ensure().words.append(
                Word(parts[0], parts[1], parts[2] if len(parts) > 2 else "")
            )
        elif tag == "G" and len(parts) >= 2:
            level = next((p.upper() for p in parts if p.upper() in LEVELS), "")
            rest = [p for p in parts if p.upper() not in LEVELS]
            ensure().grammar = Grammar(
                name=rest[0] if rest else "",
                connect=rest[1] if len(rest) > 1 else "",
                note=rest[2] if len(rest) > 2 else "",
                level=level,
            )
        elif tag == "E" and len(parts) >= 2:
            ensure().examples.append(Example(parts[0], parts[1]))
        elif tag == "Q" and len(parts) >= 4:
            ensure().quiz = Quiz(
                question=parts[0],
                correct=parts[1],
                wrongs=parts[2:4],
                explanation=parts[4] if len(parts) > 4 else "",
            )

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("```"):
            continue
        head = re.match(r"^[#＃]{0,3}\s*(TITLE|ITEM|SUM|W|G|E|Q)\s*[:：]?\s*(.*)$", line)
        if head:
            mode = head.group(1)
            apply(mode, head.group(2))
            continue
        # 标签单独占一行、内容在下一行，是模型很常见的写法
        if mode:
            apply(mode, line)

    if not items:
        raise LessonError("模型输出里没有 #ITEM")

    # 标题、分类、来源链接按顺序对齐；例句/题目做原文重合检查
    for idx, item in enumerate(items):
        art = articles[idx] if idx < len(articles) else None
        if art is None:
            continue
        item.url = art.url
        item.title = item.title or plain_text(split_furigana(art.title))
        lead = plain_text([n for p in art.paragraphs for n in p])

        # 摘要必须是中文：日文摘要等于把原文搬上来，宁可不显示
        if _kana_ratio(item.summary) > 0.25:
            item.dropped_examples += 0  # 记录在同一处，便于统计
            item.summary = ""

        kept = []
        for ex in item.examples:
            if longest_common(ex.ja, lead) >= max_overlap:
                item.dropped_examples += 1
                continue
            kept.append(ex)
        item.examples = kept

        if item.quiz and longest_common(item.quiz.question, lead) >= max_overlap:
            item.quiz = None
            item.dropped_examples += 1

    return Lesson(
        title=title or "日语每日学习卡",
        date=(articles[0].published or "")[:10] if articles else "",
        items=items,
        model=model,
        generated_at=datetime.now().isoformat(timespec="seconds"),
    )


def offline(articles: list[Article]) -> Lesson:
    items = [
        LessonItem(
            category="其他",
            title=plain_text(split_furigana(a.title)),
            url=a.url,
            summary="（未调用模型：只列出标题和链接）",
        )
        for a in articles
    ]
    return Lesson(
        title="日语每日学习卡",
        date=(articles[0].published or "")[:10] if articles else "",
        items=items,
        model="（未调用模型）",
        generated_at=datetime.now().isoformat(timespec="seconds"),
    )


def generate(articles: list[Article], cfg: llm.LLMConfig | None, on_event=None) -> Lesson:
    if cfg is None or not cfg.api_key:
        return offline(articles)
    emit = on_event or (lambda *_a, **_k: None)
    prompt = build_prompt(articles)
    emit(f"调用 {cfg.provider}/{cfg.model}，输入约 {len(prompt)} 字")
    raw = llm.complete(cfg, SYSTEM, prompt)
    emit(f"模型返回 {len(raw)} 字")
    try:
        lesson = parse(raw, articles, cfg.model)
    except LessonError:
        emit("格式不对，重试一次")
        fix = prompt_mod.REPAIR_PROMPT.format(error="每张卡必须以 #ITEM 开头，依次是 #SUM/#W/#G/#E/#Q")
        raw = llm.complete(cfg, SYSTEM, prompt + "\n\n" + fix)
        lesson = parse(raw, articles, cfg.model)
    if lesson.items and lesson.items[0].dropped_examples:
        emit(f"有 {sum(i.dropped_examples for i in lesson.items)} 条例句与原文重合，已丢弃")
    return lesson


CSS = """
:root{--bg:#f4f1e9;--paper:#fffdf7;--ink:#1d2126;--ink-2:#5b6470;--ink-3:#8c938f;
 --line:#e2dccb;--accent:#b0563a;--ok:#3f7d58;--soft:#f2efe6;
 --sans:"Inter","PingFang SC","Microsoft YaHei",system-ui,sans-serif;
 --serif:"Hiragino Mincho ProN","Yu Mincho","Noto Serif JP",serif}
@media (prefers-color-scheme: dark){:root{--bg:#14161a;--paper:#1d2126;--ink:#e9ecef;
 --ink-2:#a7b0ba;--ink-3:#7d868f;--line:#2d333a;--accent:#e0836a;--ok:#7dc08f;--soft:#22262c}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:var(--sans);line-height:1.7;
 padding:44px 20px 64px;-webkit-font-smoothing:antialiased}
.wrap{max-width:760px;margin:0 auto}
.kicker{margin:0 0 8px;font-size:11px;letter-spacing:.2em;text-transform:uppercase;color:var(--accent);font-weight:700}
h1{font-family:var(--serif);font-size:27px;margin:0 0 12px;line-height:1.45}
.meta{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 26px;font-size:11.5px;color:var(--ink-3)}
.meta span{border:1px solid var(--line);background:var(--paper);border-radius:999px;padding:2px 10px}
.card{background:var(--paper);border:1px solid var(--line);border-radius:14px;
 padding:18px 20px;margin-bottom:14px;break-inside:avoid}
.cat{display:inline-block;font-size:10.5px;letter-spacing:.12em;color:var(--accent);
 border:1px solid var(--line);border-radius:999px;padding:1px 8px;margin-bottom:8px}
.card h2{font-family:var(--serif);font-size:16px;line-height:1.55;margin:0 0 8px;font-weight:700}
.card h2 a{color:inherit;text-decoration:none;border-bottom:1px dashed var(--line)}
.card h2 a:hover{border-bottom-color:var(--accent)}
.sum{margin:0 0 14px;font-size:13.5px;color:var(--ink-2)}
.words{display:flex;flex-wrap:wrap;gap:7px;margin:0 0 14px;padding:0;list-style:none}
.words li{border:1px solid var(--line);border-radius:9px;padding:5px 10px;font-size:12px;
 background:var(--soft);line-height:1.4}
.words b{font-family:var(--serif);font-size:14px;margin-right:5px}
.words i{font-style:normal;color:var(--accent);font-size:10.5px;margin-right:5px}
.words span{color:var(--ink-2)}
.gram{border-left:3px solid var(--accent);background:var(--soft);border-radius:0 9px 9px 0;
 padding:10px 12px;font-size:12.5px;margin:0 0 12px}
.gram b{font-family:var(--serif);font-size:14px}
.gram .lv{font-size:10px;border:1px solid var(--line);border-radius:999px;padding:0 6px;
 margin-left:6px;color:var(--ink-3);vertical-align:1px}
.gram p{margin:4px 0 0;color:var(--ink-2)}
.ex{margin:0 0 6px;font-size:13px}
.ex .ja{font-family:var(--serif);font-size:14.5px}
.ex .zh{color:var(--ink-3);font-size:11.5px}
.quiz{border-top:1px dashed var(--line);margin-top:12px;padding-top:10px;font-size:13px}
.quiz .q{font-family:var(--serif);margin:0 0 8px}
.quiz ol{margin:0;padding-left:20px;color:var(--ink-2);font-size:12.5px}
.quiz details{margin-top:8px;font-size:12px;color:var(--ink-2)}
.quiz summary{cursor:pointer;color:var(--accent);font-size:11.5px}
.quiz .ans{margin-top:6px}
.quiz .ans b{color:var(--ok)}
footer{margin-top:30px;padding-top:14px;border-top:1px solid var(--line);font-size:11.5px;
 color:var(--ink-3);line-height:1.9}
footer a{color:var(--accent)}
"""


def render_html(lesson: Lesson, site_title: str = "日语每日学习卡") -> str:
    esc = htmllib.escape
    cards = []
    for item in lesson.items:
        words = "".join(
            f'<li><b>{esc(w.word)}</b><i>{esc(w.read)}</i><span>{esc(w.meaning)}</span></li>'
            for w in item.words
        )
        words_html = f'<ul class="words">{words}</ul>' if words else ""

        gram_html = ""
        if item.grammar and item.grammar.name:
            lv = f'<span class="lv">{esc(item.grammar.level)}</span>' if item.grammar.level else ""
            gram_html = (
                '<div class="gram">'
                f"<b>{esc(item.grammar.name)}</b>{lv}"
                + (f"<p>接续：{esc(item.grammar.connect)}</p>" if item.grammar.connect else "")
                + (f"<p>{esc(item.grammar.note)}</p>" if item.grammar.note else "")
                + "</div>"
            )

        ex_html = "".join(
            f'<p class="ex"><span class="ja">{esc(e.ja)}</span>'
            f'<br><span class="zh">{esc(e.zh)}</span></p>'
            for e in item.examples
        )

        quiz_html = ""
        if item.quiz and item.quiz.question:
            options = "".join(f"<li>{esc(o)}</li>" for o in [item.quiz.correct, *item.quiz.wrongs])
            quiz_html = (
                '<div class="quiz">'
                f'<p class="q">{esc(item.quiz.question)}</p>'
                f"<ol>{options}</ol>"
                "<details><summary>看答案与解析</summary>"
                f'<div class="ans">正确答案：<b>{esc(item.quiz.correct)}</b>'
                + (f"<br>{esc(item.quiz.explanation)}" if item.quiz.explanation else "")
                + "</div></details></div>"
            )

        title_html = (
            f'<a href="{esc(item.url)}" target="_blank" rel="noopener">{esc(item.title)}</a>'
            if item.url
            else esc(item.title)
        )
        cards.append(
            '<article class="card">'
            f'<span class="cat">{esc(item.category)}</span>'
            f"<h2>{title_html}</h2>"
            + (f'<p class="sum">{esc(item.summary)}</p>' if item.summary else "")
            + words_html
            + gram_html
            + ex_html
            + quiz_html
            + "</article>"
        )

    return (
        '<!doctype html>\n<html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{esc(lesson.title)} ・ {esc(site_title)}</title>"
        f"<style>{CSS}</style></head><body><div class=\"wrap\">"
        f'<p class="kicker">{esc(site_title)}</p>'
        f"<h1>{esc(lesson.title)}</h1>"
        f'<div class="meta"><span>{esc(lesson.date)}</span>'
        f"<span>{len(lesson.items)} 张卡</span>"
        f"<span>{lesson.word_count} 个词</span>"
        f"<span>{lesson.quiz_count} 道题</span></div>"
        + "".join(cards)
        + "<footer>语法讲解、例句与练习题为本站原创；新闻标题引用自 NHK 并附原文链接，"
        "摘要仅陈述事实。若发现例题与原文雷同，请点原文核对。<br>"
        '<a href="index.html">← 返回目录</a></footer>'
        "</div></body></html>\n"
    )


def save(lesson: Lesson, out_dir: Path) -> dict[str, Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = lesson.date or datetime.now().strftime("%Y-%m-%d")
    base = out_dir / f"lesson-{stamp}"
    html_path = base.with_suffix(".html")
    json_path = base.with_suffix(".json")
    html_path.write_text(render_html(lesson), encoding="utf-8")
    json_path.write_text(json.dumps(lesson.to_json(), ensure_ascii=False, indent=2), encoding="utf-8")
    return {"html": html_path, "json": json_path, "base": base}
