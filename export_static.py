"""把 out/ 里的摘要版导出成一个可以直接托管的静态站（GitHub Pages / Vercel / 对象存储）。

公开站只放摘要版：中文摘要 + 生词表 + 原文链接，不复制 NHK 报道正文。
想连完整精读报告一起导出（只在自己机器/私有仓库用），加 --with-reports。

    python export_static.py                              # -> dist/
    python export_static.py --cname jpnews.example.com   # 配自定义域名（写 CNAME / canonical / sitemap）
    python export_static.py --with-reports --title "每日日语精读"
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

/* 本周热词 */
.hot{margin:0 0 30px;background:var(--paper);border:1px solid var(--line);border-radius:14px;
  padding:18px 20px}
.hot h2{margin:0 0 14px;font-size:12px;letter-spacing:.16em;color:var(--accent);font-weight:700;
  display:flex;align-items:center;gap:9px}
.hot h2 span{font-family:var(--mono,monospace);font-size:10.5px;color:var(--ink-3);
  border:1px solid var(--line);border-radius:999px;padding:0 6px;letter-spacing:0}
.hot-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:10px 14px}
.hot-word{border-bottom:1px dashed var(--line);padding-bottom:7px}
.hot-word b{font-family:var(--serif);font-size:15.5px;font-weight:700;margin-right:6px}
.hot-word i{font-style:normal;font-size:11px;color:var(--accent)}
.hot-word small{display:block;font-size:11.5px;color:var(--ink-3);margin-top:2px}

/* 每日卡片 */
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
.foot{margin-top:32px;padding-top:14px;border-top:1px solid var(--line);
  font-size:11.5px;color:var(--ink-3);line-height:1.9}
.foot a{color:var(--accent)}
.empty{border:1px dashed var(--line);border-radius:14px;padding:40px;text-align:center;
  color:var(--ink-3);font-size:13px}
"""

COPYRIGHT = (
    "中文摘要由大模型根据 NHK 公开新闻的标题与导语生成，仅供学习参考；"
    "报道原文的著作权归 NHK 所有，请通过各条目的链接阅读原文。"
)


def load_briefs(out_dir: Path) -> list[dict]:
    briefs = []
    for path in out_dir.glob("brief-*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        html_path = path.with_suffix(".html")
        if not html_path.exists():
            continue
        briefs.append(
            {
                "date": data.get("date") or path.stem.replace("brief-", ""),
                "title": data.get("title") or "今日のニュース",
                "items": data.get("items") or [],
                "vocab": data.get("vocab") or [],
                "model": data.get("model") or "",
                "html": html_path.name,
            }
        )
    briefs.sort(key=lambda b: b["date"], reverse=True)
    return briefs


def weekly_hot(briefs: list[dict], days: int = 7, limit: int = 12) -> list[dict]:
    """本周热词：近 N 天里出现天数最多的词，同天数按最早出现时间。"""
    cutoff = (date.today() - timedelta(days=days - 1)).isoformat()
    stats: "OrderedDict[str, dict]" = OrderedDict()
    for b in briefs:
        if b["date"] < cutoff:
            continue
        for v in b["vocab"]:
            word = (v.get("word") or "").strip()
            if not word:
                continue
            rec = stats.setdefault(
                word,
                {"word": word, "read": v.get("read", ""), "meaning": v.get("meaning", ""), "days": set()},
            )
            rec["days"].add(b["date"])
            if not rec["read"]:
                rec["read"] = v.get("read", "")
            if not rec["meaning"]:
                rec["meaning"] = v.get("meaning", "")
    ranked = sorted(stats.values(), key=lambda r: (-len(r["days"]), r["word"]))
    return [{**r, "count": len(r["days"])} for r in ranked[:limit]]


def canonical_head(base_url: str, title: str, path: str) -> str:
    esc = htmllib.escape
    url = base_url.rstrip("/") + "/" + path.lstrip("/")
    return (
        f'<link rel="canonical" href="{esc(url)}">'
        f'<meta property="og:title" content="{esc(title)}">'
        '<meta property="og:type" content="website">'
        f'<meta property="og:url" content="{esc(url)}">'
        '<meta name="twitter:card" content="summary">'
    )


def build_index(briefs: list[dict], title: str, hot: list[dict], site_url: str = "") -> str:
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
    for b in briefs:
        preview = next((i.get("zh") for i in b["items"] if i.get("zh")), "")
        cats = "".join(
            f'<span class="cat">{esc(c)}</span>'
            for c in OrderedDict.fromkeys(i.get("category") for i in b["items"] if i.get("category"))
        )
        cards.append(
            f'<a class="card" href="{esc(b["html"])}">'
            f'<h2>{esc(b["date"])} ・ {esc(b["title"])}</h2>'
            f"<p>{esc(preview)}</p>"
            f'<div class="meta">{cats}<span>{len(b["items"])} 条</span>'
            f"<span>{len(b['vocab'])} 个词</span></div></a>"
        )
    body = "".join(cards) or (
        '<div class="empty">还没有内容。<br>'
        "跑一次 <code>python main.py --source rss --brief</code> 再导出。</div>"
    )
    updated = datetime.now().strftime("%Y-%m-%d %H:%M")
    head_extra = canonical_head(site_url, title, "") if site_url else ""
    return (
        '<!doctype html>\n<html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{esc(title)}</title>{head_extra}<style>{CSS}</style></head><body>"
        '<div class="wrap">'
        '<p class="kicker">daily reading</p>'
        f"<h1>{esc(title)}</h1>"
        '<p class="lead">每天几条 NHK 新闻的中文摘要 + 当日生词表，按主题分组，附原文链接。'
        "想精读请点链接回原文，假名和逐段翻译用本地版。</p>"
        f'<div class="tags"><span>更新 {esc(updated)}</span>'
        f"<span>{len(briefs)} 天</span><span>NHK 新闻摘要</span></div>"
        f"{hot_html}"
        f'<div class="list">{body}</div>'
        f'<div class="foot">{esc(COPYRIGHT)}</div>'
        "</div></body></html>\n"
    )


def build_sitemap(briefs: list[dict], site_url: str) -> str:
    base = site_url.rstrip("/")
    urls = [f"{base}/"] + [f"{base}/{b['html']}" for b in briefs]
    stamp = date.today().isoformat()
    items = "".join(
        f"<url><loc>{htmllib.escape(u)}</loc><lastmod>{stamp}</lastmod></url>" for u in urls
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemap.org/schemas/sitemap/0.9">'
        f"{items}</urlset>"
    ).replace("sitemap.org", "sitemaps.org")


def main() -> int:
    parser = argparse.ArgumentParser(description="导出静态站点")
    parser.add_argument("--out", default=str(HERE / "dist"), help="输出目录（默认 dist/）")
    parser.add_argument("--title", default="每日日语精读", help="站点标题")
    parser.add_argument("--cname", default="", help="自定义域名，如 jpnews.example.com（写 CNAME / canonical / sitemap）")
    parser.add_argument("--base-url", default="", help="只想生成 canonical/sitemap 而不配域名时用，如 https://user.github.io/jp-news")
    parser.add_argument("--with-reports", action="store_true", help="连完整精读报告一起导出（私有使用）")
    args = parser.parse_args()

    out_dir = Path(args.out)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)

    briefs = load_briefs(OUT)
    site_url = ""
    if args.cname.strip():
        site_url = f"https://{args.cname.strip()}"
    elif args.base_url.strip():
        site_url = args.base_url.strip().rstrip("/")

    for b in briefs:
        target = out_dir / b["html"]
        shutil.copy2(OUT / b["html"], target)
        if site_url:
            html = target.read_text(encoding="utf-8")
            head = canonical_head(site_url, f"{b['date']} ・ {b['title']}", b["html"])
            target.write_text(html.replace("</head>", head + "</head>", 1), encoding="utf-8")

    count_reports = 0
    if args.with_reports:
        reports_dir = out_dir / "reports"
        reports_dir.mkdir()
        for html in OUT.glob("jpnews-*.html"):
            shutil.copy2(html, reports_dir / html.name)
            md = html.with_suffix(".md")
            if md.exists():
                shutil.copy2(md, reports_dir / md.name)
            count_reports += 1

    hot = weekly_hot(briefs)
    (out_dir / "index.html").write_text(build_index(briefs, args.title, hot, site_url), encoding="utf-8")

    if site_url:
        if args.cname.strip():
            (out_dir / "CNAME").write_text(args.cname.strip() + "\n", encoding="utf-8")
        (out_dir / "sitemap.xml").write_text(build_sitemap(briefs, site_url), encoding="utf-8")
        (out_dir / "robots.txt").write_text(
            f"User-agent: *\nAllow: /\nSitemap: {site_url}/sitemap.xml\n", encoding="utf-8"
        )

    print(
        f"已导出 {len(briefs)} 篇摘要"
        + (f"、{count_reports} 篇精读报告" if count_reports else "")
        + f"、热词 {len(hot)} 个 → {out_dir}"
    )
    if args.cname.strip():
        print(f"域名：{args.cname.strip()}（已写 CNAME / sitemap.xml / robots.txt）")
    elif site_url:
        print(f"站点地址：{site_url}（已写 sitemap.xml / robots.txt，未写 CNAME）")
    print(f"本地预览：start {out_dir / 'index.html'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
