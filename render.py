"""输出层：单文件 HTML 报告（黄色高亮 + 假名 + 分段译文）。

刻意做成「一个 .html 文件、零外部依赖」：双击就能看，能直接打印成 PDF，
也能扔进任何笔记软件当附件。样式用 <style> 内联，不引 CDN，断网也能读。
"""

from __future__ import annotations

import html as htmllib
from datetime import datetime

from furigana import render
from report import Report

CSS = """
:root{
  --bg:#f6f4ee; --paper:#fffdf8; --ink:#1f2328; --ink-soft:#5b6470;
  --line:#e2ddd1; --accent:#b0563a; --mark:#ffe66d; --mark-ink:#2b2410;
  --ruby:#8b9099; --zh-bg:#f2efe6;
  --font-ja:"Hiragino Mincho ProN","Yu Mincho","YuMincho","Noto Serif JP","Source Han Serif JP",serif;
  --font-zh:"PingFang SC","Microsoft YaHei","Noto Sans SC",system-ui,sans-serif;
}
@media (prefers-color-scheme: dark){
  :root{
    --bg:#15171b; --paper:#1c1f24; --ink:#e8eaed; --ink-soft:#a3abb6;
    --line:#2e333a; --accent:#e0836a; --mark:#c9a227; --mark-ink:#1a1400;
    --ruby:#8f9aa6; --zh-bg:#22262c;
  }
}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{
  margin:0; background:var(--bg); color:var(--ink);
  font-family:var(--font-zh); line-height:1.75;
  padding:40px 20px 72px;
}
.wrap{max-width:780px;margin:0 auto}

/* ---------- 页头 ---------- */
.kicker{
  margin:0 0 10px; font-size:12px; letter-spacing:.18em; text-transform:uppercase;
  color:var(--accent); font-weight:700;
}
h1.title{
  font-family:var(--font-ja); font-size:30px; line-height:1.4; margin:0 0 16px;
  font-weight:700; letter-spacing:.01em;
}
.meta{list-style:none;display:flex;flex-wrap:wrap;gap:8px;padding:0;margin:0 0 18px;font-size:12.5px}
.meta li{
  background:var(--paper); border:1px solid var(--line); border-radius:999px;
  padding:3px 11px; color:var(--ink-soft);
}
.meta li b{color:var(--ink);font-weight:600}
.meta a{color:var(--accent);text-decoration:none}
.meta a:hover{text-decoration:underline}

/* ---------- 工具条 ---------- */
.tools{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 30px}
.tools button{
  font:inherit;font-size:12.5px;cursor:pointer;color:var(--ink-soft);
  background:var(--paper);border:1px solid var(--line);border-radius:8px;
  padding:5px 12px;transition:.15s;
}
.tools button:hover{border-color:var(--accent);color:var(--accent)}
.tools button.on{background:var(--accent);border-color:var(--accent);color:#fff}

/* ---------- 正文 ---------- */
.sec{
  background:var(--paper); border:1px solid var(--line); border-radius:14px;
  padding:22px 24px; margin:0 0 16px;
  break-inside:avoid; page-break-inside:avoid;
}
.sec .ja{
  font-family:var(--font-ja); font-size:17px; line-height:2.05;
  margin:0; letter-spacing:.005em;
}
.sec .zh{
  margin:14px 0 0; padding:12px 14px; font-size:14px; color:var(--ink-soft);
  background:var(--zh-bg); border-left:3px solid var(--accent); border-radius:0 8px 8px 0;
  line-height:1.8;
}
.sec .zh:empty{display:none}

ruby{ruby-align:center}
rt{
  font-size:.48em; color:var(--ruby); font-weight:400; letter-spacing:-.01em;
  font-family:var(--font-zh);
}
.furi{font-size:.72em;color:var(--ruby)}
mark.kw{
  background:linear-gradient(180deg,transparent 8%,var(--mark) 8%,var(--mark) 92%,transparent 92%);
  color:var(--mark-ink); padding:0 1px; border-radius:2px; font-weight:600;
}
body.no-ruby rt{display:none}
body.no-mark mark.kw{background:none;color:inherit;padding:0;font-weight:inherit}

/* ---------- 词汇 ---------- */
.vocab{margin:34px 0 0}
.vocab h2{
  font-size:15px; letter-spacing:.12em; color:var(--accent); margin:0 0 14px;
  display:flex; align-items:center; gap:10px; font-weight:700;
}
.vocab h2::after{content:"";flex:1;height:1px;background:var(--line)}
.vocab h2 .count{
  font-size:12px;background:var(--accent);color:#fff;border-radius:999px;
  padding:1px 8px;letter-spacing:0;
}
.vocab ol{list-style:none;margin:0;padding:0;display:grid;gap:10px;
  grid-template-columns:repeat(auto-fill,minmax(330px,1fr))}
.v{
  background:var(--paper);border:1px solid var(--line);border-radius:12px;
  padding:14px 16px; break-inside:avoid;
}
.v-head{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}
.v-word{font-family:var(--font-ja);font-size:19px;font-weight:700}
.v-read{font-size:12.5px;color:var(--accent)}
.v-mean{font-size:13px;color:var(--ink)}
.v-ex{
  margin:9px 0 0;padding:8px 10px;font-family:var(--font-ja);font-size:13px;
  color:var(--ink-soft);background:var(--zh-bg);border-radius:8px;line-height:1.7;
}
.v-ex::before{content:"用例 ";font-size:11px;color:var(--accent);font-family:var(--font-zh)}
.v-ex mark.kw{font-weight:600}

footer{
  margin:36px 0 0;padding-top:16px;border-top:1px solid var(--line);
  font-size:12px;color:var(--ink-soft);line-height:1.9;
}
footer a{color:var(--accent)}

/* ---------- 打印 ---------- */
@media print{
  :root{--bg:#fff;--paper:#fff;--zh-bg:#f5f5f2;--ink:#000;--ink-soft:#444}
  body{padding:0}
  .tools{display:none}
  .sec,.v{border-color:#ccc;box-shadow:none}
  mark.kw{-webkit-print-color-adjust:exact;print-color-adjust:exact}
  @page{margin:16mm}
}
"""

JS = """
document.querySelectorAll('button[data-toggle]').forEach(function(btn){
  btn.addEventListener('click', function(){
    var key = btn.dataset.toggle;
    var off = document.body.classList.toggle('no-' + key);
    btn.classList.toggle('on', !off);
  });
});
"""


def _esc(text: str) -> str:
    return htmllib.escape(text).replace("\n", "<br>")


def build_html(
    report: Report,
    meta: dict | None = None,
    sources: list[tuple[str, str]] | None = None,
    generated_at: str | None = None,
) -> str:
    meta = meta or {}
    sources = sources or []
    generated_at = generated_at or datetime.now().strftime("%Y-%m-%d %H:%M")
    vocab_words = report.vocab_words
    source_label = str(meta.get("source_label") or "NHK NEWS WEB EASY")

    chips = [
        f"<li><b>{htmllib.escape(meta.get('date', generated_at[:10]))}</b> 新闻</li>",
        f"<li>日文 <b>{report.chars}</b> 字</li>",
        f"<li><b>{len(report.sections)}</b> 段</li>",
        f"<li>词汇 <b>{len(report.vocab)}</b> 个</li>",
    ]
    if meta.get("model"):
        chips.append(f"<li>{htmllib.escape(str(meta['model']))}</li>")
    for name, url in sources:
        chips.append(
            f'<li><a href="{htmllib.escape(url)}" target="_blank" rel="noopener">'
            f"{htmllib.escape(name)}</a></li>"
        )

    body = []
    for sec in report.sections:
        ja_html = render(sec.ja, vocab_words, ruby=True)
        body.append(
            '<section class="sec">'
            f'<p class="ja">{ja_html}</p>'
            f'<p class="zh">{_esc(sec.zh)}</p>'
            "</section>"
        )

    vocab_html = ""
    if report.vocab:
        cards = []
        for v in report.vocab:
            example = render_example(v)
            cards.append(
                '<li class="v">'
                '<div class="v-head">'
                f'<span class="v-word">{htmllib.escape(v.word)}</span>'
                f'<span class="v-read">{htmllib.escape(v.read)}</span>'
                f'<span class="v-mean">{htmllib.escape(v.meaning)}</span>'
                "</div>"
                f'<p class="v-ex">{example}</p>'
                "</li>"
            )
        vocab_html = (
            '<section class="vocab">'
            f'<h2>核心词汇 <span class="count">{len(report.vocab)}</span></h2>'
            f"<ol>{''.join(cards)}</ol>"
            "</section>"
        )

    foot = (
        "<footer>"
        f"生成时间 {htmllib.escape(generated_at)}　·　由 jp-news 流水线自动生成<br>"
        "日文、假名与译文均由大模型产出，请以原文为准；黄色为本文核心词汇。"
        "</footer>"
    )

    return (
        "<!doctype html>\n"
        '<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{htmllib.escape(report.title)} ・ 日语精读</title>\n"
        f"<style>{CSS}</style>\n</head>\n<body>\n<div class=\"wrap\">\n"
        '<header>\n<p class="kicker">'
        f"{htmllib.escape(source_label)} ・ 日语精读报告</p>\n"
        f'<h1 class="title">{htmllib.escape(report.title)}</h1>\n'
        f'<ul class="meta">{"".join(chips)}</ul>\n'
        '<div class="tools">'
        '<button data-toggle="ruby" class="on">假名 開</button>'
        '<button data-toggle="mark" class="on">高亮 開</button>'
        '<button onclick="window.print()">打印 / 存 PDF</button>'
        "</div>\n</header>\n<main>\n"
        + "\n".join(body)
        + "\n</main>\n"
        + vocab_html
        + "\n"
        + foot
        + "\n</div>\n"
        f"<script>{JS}</script>\n</body>\n</html>\n"
    )


def render_example(v) -> str:
    """词汇例句：原文片段里把词形本身高亮。"""
    text = v.example or ""
    if not text:
        return ""
    if v.word and v.word in text:
        before, _, after = text.partition(v.word)
        return (
            htmllib.escape(before)
            + f'<mark class="kw">{htmllib.escape(v.word)}</mark>'
            + htmllib.escape(after)
        )
    return htmllib.escape(text)
