"""把 out/ 里的学习卡导出成一个可以直接托管的静态站（GitHub Pages / Vercel / 对象存储）。

站点只放学习卡（lesson-*）：中文摘要 + 单词 + 语法讲解 + 原创例句 + 小题。
新闻只保留标题引用和原文链接，其余内容都是原创，商业化时不用担心转载问题。

    python export_static.py            # -> dist/
    python export_static.py --with-briefs   # 旧的摘要版也一起导出（归档用）
"""

from __future__ import annotations

import argparse
import html as htmllib
import json
import shutil
from collections import OrderedDict
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"

CSS = """
:root{
  --bg:#f4f1e9;--paper:#fffdf7;--ink:#1d2126;--ink-2:#5b6470;--ink-3:#8c938f;
  --line:#e2dccb;--accent:#b0563a;
  --sans:"Inter","PingFang SC","Microsoft YaHei",system-ui,sans-serif;
  --serif:"Hiragino Mincho ProN","Yu Mincho","Noto Serif JP",serif;
}
@media (prefers-color-scheme: dark){
  :root{--bg:#14161a;--paper:#1d2126;--ink:#e9ecef;--ink-2:#a7b0ba;--ink-3:#7d868f;
    --line:#2d333a;--accent:#e0836a;}
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:var(--sans);line-height:1.6;
  padding:48px 20px 64px;-webkit-font-smoothing:antialiased}
.wrap{max-width:800px;margin:0 auto}
.kicker{margin:0 0 8px;font-size:11px;letter-spacing:.2em;text-transform:uppercase;
  color:var(--accent);font-weight:700}
h1{font-family:var(--serif);font-size:30px;margin:0 0 10px;letter-spacing:.01em}
.lead{margin:0 0 8px;color:var(--ink-2);font-size:13.5px}
.tags{display:flex;gap:8px;flex-wrap:wrap;margin:16px 0 26px;font-size:11.5px;color:var(--ink-3)}
.tags span{border:1px solid var(--line);background:var(--paper);border-radius:999px;padding:2px 10px}

.hot{margin:0 0 30px;background:var(--paper);border:1px solid var(--line);border-radius:14px;
  padding:18px 20px}
.hot h2{margin:0 0 14px;font-size:12px;letter-spacing:.16em;color:var(--accent);font-weight:700;
  display:flex;align-items:center;gap:9px}
.hot h2 span{font-family:var(--mono,monospace);font-size:10.5px;color:var(--ink-3);
  border:1px solid var(--line);border-radius:999px;padding:0 6px;letter-spacing:0}
.hot-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(165px,1fr));gap:10px 14px}
.hot-word{border-bottom:1px dashed var(--line);padding-bottom:7px}
.hot-word b{font-family:var(--serif);font-size:15.5px;font-weight:700;margin-right:6px}
.hot-word i{font-style:normal;font-size:11px;color:var(--accent)}
.hot-word small{display:block;font-size:11.5px;color:var(--ink-3);margin-top:2px}

.list{display:grid;gap:11px}
.card{display:block;text-decoration:none;color:inherit;background:var(--paper);
  border:1px solid var(--line);border-radius:14px;padding:16px 18px;
  transition:border-color .15s,transform .15s,box-shadow .15s}
.card:hover{border-color:#d3cbb7;transform:translateY(-1px);
  box-shadow:0 1px 2px rgba(30,26,18,.05),0 12px 28px -20px rgba(30,26,18,.5)}
.card h2{font-family:var(--serif);font-size:18px;margin:0 0 7px;line-height:1.5}
.card p{margin:0;font-size:12.5px;color:var(--ink-2);overflow:hidden;
  display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}
.meta{display:flex;gap:7px;flex-wrap:wrap;margin-top:9px;font-size:11px;color:var(--ink-3)}
.meta .cat{border:1px solid var(--line);border-radius:999px;padding:0 8px}
h3.sec{margin:34px 0 12px;font-size:12px;letter-spacing:.16em;color:var(--ink-3);
  font-weight:700;display:flex;align-items:center;gap:9px}
h3.sec::after{content:"";flex:1;height:1px;background:var(--line)}
.small-list{display:flex;flex-wrap:wrap;gap:8px}
.small-list a{font-size:12px;color:var(--ink-2);background:var(--paper);
  border:1px solid var(--line);border-radius:999px;padding:3px 11px;text-decoration:none}
.small-list a:hover{border-color:var(--accent);color:var(--accent)}
.foot{margin-top:32px;padding-top:14px;border-top:1px solid var(--line);
  font-size:11.5px;color:var(--ink-3);line-height:1.9}
.foot a{color:var(--accent)}
.empty{border:1px dashed var(--line);border-radius:14px;padding:40px;text-align:center;
  color:var(--ink-3);font-size:13px}
"""

COPYRIGHT = (
    "语法讲解、例句与练习题为本站原创；新闻标题引用自 NHK 并附原文链接，摘要仅陈述事实。"
)


def _load(out_dir: Path, kind: str) -> list[dict]:
    rows = []
    for path in sorted(out_dir.glob(f"{kind}-*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        html_path = path.with_suffix(".html")
        if not html_path.exists():
            continue
        rows.append({"data": data, "html": html_path.name, "date": data.get("date") or ""})
    rows.sort(key=lambda r: r["date"], reverse=True)
    return rows


def load_lessons(out_dir: Path) -> list[dict]:
    lessons = []
    for row in _load(out_dir, "lesson"):
        data = row["data"]
        words = [w for item in data.get("items", []) for w in item.get("words", [])]
        lessons.append(
            {
                "date": row["date"],
                "title": data.get("title") or "日语每日学习卡",
                "html": row["html"],
                "items": data.get("items", []),
                "words": words,
                "quizzes": sum(1 for i in data.get("items", []) if i.get("quiz")),
                "model": data.get("model") or "",
            }
        )
    return lessons


def load_briefs(out_dir: Path) -> list[dict]:
    briefs = []
    for row in _load(out_dir, "brief"):
        data = row["data"]
        briefs.append(
            {
                "date": row["date"],
                "title": data.get("title") or "新闻摘要",
                "html": row["html"],
                "items": data.get("items", []),
                "words": data.get("vocab", []),
            }
        )
    return briefs


def weekly_hot(sources: list[dict], days: int = 7, limit: int = 12) -> list[dict]:
    """本周热词：近 N 天里出现天数最多的词。"""
    cutoff = (date.today() - timedelta(days=days - 1)).isoformat()
    stats: "OrderedDict[str, dict]" = OrderedDict()
    for src in sources:
        if src["date"] < cutoff:
            continue
        for word in src["words"]:
            name = (word.get("word") or "").strip()
            if not name:
                continue
            rec = stats.setdefault(
                name,
                {
                    "word": name,
                    "read": word.get("read", ""),
                    "meaning": word.get("meaning", ""),
                    "days": set(),
                },
            )
            rec["days"].add(src["date"])
    ranked = sorted(stats.values(), key=lambda r: (-len(r["days"]), r["word"]))
    return [{**r, "count": len(r["days"])} for r in ranked[:limit]]


def build_index(lessons: list[dict], briefs: list[dict], hot: list[dict], title: str) -> str:
    esc = htmllib.escape

    hot_html = ""
    if hot:
        words = "".join(
            f'<div class="hot-word"><b>{esc(w["word"])}</b><i>{esc(w["read"])}</i>'
            f'<small>{esc(w["meaning"])}・出现 {w["count"]} 天</small></div>'
            for w in hot
        )
        hot_html = (
            '<section class="hot"><h2>本周热词 <span>近 7 天 '
            f"{len(hot)} 个</span></h2><div class=\"hot-grid\">{words}</div></section>"
        )

    cards = []
    for lesson in lessons:
        first = next((i for i in lesson["items"] if i.get("summary")), {})
        cats = "".join(
            f'<span class="cat">{esc(c)}</span>'
            for c in OrderedDict.fromkeys(i.get("category") for i in lesson["items"] if i.get("category"))
        )
        cards.append(
            f'<a class="card" href="{esc(lesson["html"])}">'
            f'<h2>{esc(lesson["date"])} ・ {esc(lesson["title"])}</h2>'
            f'<p>{esc(first.get("summary", ""))}</p>'
            f'<div class="meta">{cats}<span>{len(lesson["items"])} 张卡</span>'
            f'<span>{len(lesson["words"])} 个词</span>'
            f'<span>{lesson["quizzes"]} 道题</span></div></a>'
        )
    body = "".join(cards) or (
        '<div class="empty">还没有内容。<br>'
        "跑一次 <code>python main.py --source rss --lesson</code> 再导出。</div>"
    )

    brief_html = ""
    if briefs:
        links = "".join(
            f'<a href="{esc(b["html"])}">{esc(b["date"])} ・ {esc(b["title"])}</a>' for b in briefs
        )
        brief_html = f'<h3 class="sec">新闻摘要（归档）</h3><div class="small-list">{links}</div>'

    updated = datetime.now().strftime("%Y-%m-%d %H:%M")
    return (
        '<!doctype html>\n<html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{esc(title)}</title><style>{CSS}</style></head><body><div class=\"wrap\">"
        '<p class="kicker">daily reading</p>'
        f"<h1>{esc(title)}</h1>"
        '<p class="lead">每天几张学习卡：中文摘要 + 单词 + 语法讲解 + 原创例句 + 3 选 1 小题。'
        "语法和例句是原创的，新闻只留标题和原文链接。</p>"
        f'<div class="tags"><span>更新 {esc(updated)}</span>'
        f"<span>{len(lessons)} 天</span><span>NHK 新闻取材</span></div>"
        f"{hot_html}"
        f'<div class="list">{body}</div>'
        f"{brief_html}"
        f'<div class="foot">{esc(COPYRIGHT)}</div>'
        "</div></body></html>\n"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="导出静态站点")
    parser.add_argument("--out", default=str(HERE / "dist"), help="输出目录（默认 dist/）")
    parser.add_argument("--title", default="每日日语精读", help="站点标题")
    parser.add_argument("--with-briefs", action="store_true", help="旧的摘要版也一起导出（归档）")
    args = parser.parse_args()

    out_dir = Path(args.out)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)

    lessons = load_lessons(OUT)
    for lesson in lessons:
        shutil.copy2(OUT / lesson["html"], out_dir / lesson["html"])

    briefs = load_briefs(OUT) if args.with_briefs else []
    for brief in briefs:
        shutil.copy2(OUT / brief["html"], out_dir / brief["html"])

    hot = weekly_hot(
        [{"date": l["date"], "words": l["words"]} for l in lessons]
        + [{"date": b["date"], "words": b["words"]} for b in briefs]
    )
    (out_dir / "index.html").write_text(
        build_index(lessons, briefs, hot, args.title), encoding="utf-8"
    )

    print(
        f"已导出 {len(lessons)} 天学习卡"
        + (f"、{len(briefs)} 篇旧摘要" if briefs else "")
        + f"、热词 {len(hot)} 个 → {out_dir}"
    )
    print(f"本地预览：start {out_dir / 'index.html'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
