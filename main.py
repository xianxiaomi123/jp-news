"""jp-news：日语新闻精读流水线（采集 → 浓缩改写 → 假名标注 → 翻译 → 词汇）。

常用命令
    python main.py --demo                 # 离线演示：用内置样例跑通全流程
    python main.py                        # 抓今天最新的 2 篇，调模型生成报告
    python main.py --count 3 --date 2026-12-10
    python main.py --list                 # 只列出今天有哪些新闻（不花钱）
    python main.py --no-llm               # 不调模型，只出原文摘录版
    python main.py --serve                # 启动本地网页版（推荐）
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
if str(HERE) not in sys.path:  # 允许从任意目录执行 python path\to\main.py
    sys.path.insert(0, str(HERE))

import collector  # noqa: E402
import llm  # noqa: E402
import pipeline  # noqa: E402
import prompt as prompt_mod  # noqa: E402
import report as report_mod  # noqa: E402

for _stream in (sys.stdout, sys.stderr):  # Windows 控制台默认 GBK，日文会乱码
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass

DEFAULT_OUT = HERE / "out"


# ---------------------------------------------------------------- 工具


def die(message: str, code: int = 2) -> "None":
    print(f"\n[错误] {message}\n", file=sys.stderr)
    raise SystemExit(code)


def info(message: str) -> None:
    print(message, flush=True)


def log_step(step: str, message: str) -> None:
    info(f"  · {message}")


# ---------------------------------------------------------------- 采集


def pick_items(items, date: str | None, news_id: str | None, count: int):
    if news_id:
        chosen = [i for i in items if i.news_id == news_id]
        if not chosen:
            die(f"列表里没有 ID 为 {news_id} 的新闻。用 --list 看看有哪些。")
        return chosen
    if date:
        chosen = [i for i in items if i.date == date]
        if not chosen:
            dates = sorted({i.date for i in items if i.date}, reverse=True)[:5]
            die(f"{date} 没有新闻。可用日期：{', '.join(dates) or '（无）'}")
    else:
        chosen = items
    return chosen[:count]


def load_fixture_article(news_id: str) -> collector.Article:
    path = FIXTURES / f"{news_id}.html"
    if not path.exists():
        die(f"缺少演示样例文件：{path.name}")
    return collector.parse_article_html(
        path.read_text(encoding="utf-8"),
        news_id=news_id,
        url=collector.article_url(news_id),
    )


def demo_articles() -> list[collector.Article]:
    raw = json.loads((FIXTURES / "news-list.json").read_text(encoding="utf-8"))
    items = collector.parse_news_list(raw)
    chosen = [i for i in items if i.news_id in ("k1000000001", "k1000000002")]
    if not chosen:
        die("演示列表解析失败。")
    return [load_fixture_article(i.news_id) for i in chosen]


def save_failed_output(text: str) -> Path:
    saved = DEFAULT_OUT / "failed-output.txt"
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(text, encoding="utf-8")
    return saved


# ---------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="jp-news",
        description="NHK Easy 日语新闻精读流水线",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--source", choices=("easy", "rss"), default="easy",
                   help="新闻源：easy=NHK NEWS WEB EASY（默认），rss=NHK 新闻 RSS（Easy 被墙时用）")
    p.add_argument("--feeds", default="auto",
                   help="配合 --source rss：main,society,world… 或 all/auto（摘要版默认全部频道）")
    p.add_argument("--demo", action="store_true", help="离线演示：用内置样例，不联网")
    p.add_argument("--from-file", action="append", metavar="HTML", help="用本地保存的页面代替联网抓取（可重复）")
    p.add_argument("--model-output", metavar="TXT", help="用已有稿件代替 API 调用（离线/自己写稿）")
    p.add_argument("--brief", action="store_true", help="只出摘要版（中文摘要 + 词表 + 原文链接），适合公开站点")
    p.add_argument("--lesson", action="store_true", help="原创学习卡（摘要 + 词汇 + 语法 + 原创例句 + 小题）")
    p.add_argument("--check", action="store_true", help="环境体检：DNS / 连接 / API key")
    p.add_argument("--date", help="指定日期 YYYY-MM-DD（默认抓最新）")
    p.add_argument("--id", dest="news_id", help="指定新闻 ID")
    p.add_argument("--count", type=int, default=None,
                   help="处理条数（精读默认 2；摘要版默认 8，按频道轮流取）")
    p.add_argument("--no-llm", action="store_true", help="不调用大模型，只出原文摘录版")
    p.add_argument("--list", action="store_true", help="只列出新闻标题，不生成报告")
    p.add_argument("--out", default=str(DEFAULT_OUT), help="输出目录（默认 ./out）")
    p.add_argument("--config", default=str(HERE / "config.toml"), help="配置文件路径")
    p.add_argument("--open", action="store_true", help="生成后用浏览器打开")
    p.add_argument("--show-raw", action="store_true", help="打印模型原始输出")
    p.add_argument("--selftest", action="store_true", help="运行内置自检")
    p.add_argument("--serve", action="store_true", help="启动本地网页版（默认 http://127.0.0.1:8765）")
    p.add_argument("--port", type=int, default=8765, help="网页版端口（配合 --serve）")
    return p


def cmd_list(items) -> None:
    if not items:
        info("列表为空：可能是站点结构变了，或当天还没更新。")
        return
    by_date: dict[str, list] = {}
    for it in items:
        by_date.setdefault(it.date or "（未知）", []).append(it)
    for date in sorted(by_date, reverse=True)[:5]:
        info(f"\n{date}")
        for it in by_date[date]:
            info(f"  {it.news_id}  {it.title}")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.check:
        import doctor

        return doctor.main([])

    if args.serve:
        import webapp

        return webapp.main(["--port", str(args.port), "--open"])

    if args.selftest:
        import selftest

        return selftest.run()

    out_dir = Path(args.out)
    started = time.time()

    info("① 采集")
    prompt_builder = None
    source_label = "NHK Easy"
    if args.from_file:
        info(f"  · 读取本地页面 {len(args.from_file)} 个")
        articles = []
        for raw in args.from_file:
            path = Path(raw)
            if not path.exists():
                die(f"找不到文件：{path}")
            art = collector.parse_article_html(
                path.read_text(encoding="utf-8", errors="replace"),
                news_id=path.stem,
                url=f"file:///{path.as_posix().lstrip('/')}",
            )
            info(f"  · {path.name}：{art.title or '（无标题）'}（{art.chars} 字）")
            if not art.paragraphs:
                info("    ! 没解析出正文：这个页面可能不是文章页，或被保存成了「仅 HTML」以外的格式")
                continue
            articles.append(art)
        if not articles:
            die("一个文件都没解析出正文")
    elif args.demo:
        info("  · 演示模式：读取内置样例 fixtures/（不联网）")
        articles = demo_articles()
    elif args.source == "rss":
        import nhk_rss

        count = args.count or (6 if args.lesson else 8 if args.brief else 2)
        feeds = nhk_rss.resolve_feeds(
            "all" if ((args.brief or args.lesson) and args.feeds == "auto") else args.feeds
        )
        info(f"  · NHK 新闻 RSS：{', '.join(feeds)}")
        try:
            if args.brief or args.lesson:
                articles = nhk_rss.fetch_balanced(count=count, feeds=feeds)
            else:
                articles = nhk_rss.fetch_latest(limit=count, feeds=feeds)
        except Exception as exc:  # noqa: BLE001
            die(f"读取 NHK RSS 失败：{exc}")
        prompt_builder = prompt_mod.build_digest_prompt
        source_label = "NHK"
        if not articles:
            die("RSS 里没有可用的条目（可能都是生僻字条目标注，或被限流）")
        for art in articles:
            info(f"  · {art.title[:42]}（{art.chars} 字）")
    else:
        try:
            items = collector.fetch_news_list()
            info(f"  · 拿到 {len(items)} 条新闻")
        except collector.FetchError as exc:
            die(f"拉取新闻列表失败：{exc}\n  提示：先确认网络，再试 `--demo` 看流程是否正常。")
        if args.list:
            cmd_list(items)
            return 0
        chosen = pick_items(items, args.date, args.news_id, args.count or 2)
        articles = []
        for it in chosen:
            info(f"  · {it.news_id} {it.title}")
            try:
                articles.append(collector.fetch_article(it.news_id))
            except collector.FetchError as exc:
                info(f"    ! 跳过：{exc}")
        if not articles:
            die("一篇都没抓到，检查网络或稍后再试。")

    info(f"② 处理（共 {sum(a.chars for a in articles)} 字原文）")

    if args.lesson:
        import lesson as lesson_mod

        cfg = None
        if not args.no_llm:
            try:
                cfg = llm.load_config(args.config)
            except llm.LLMError as exc:
                die(str(exc))
            if not cfg.api_key:
                info("  · 没有 API key：只生成标题清单")
                cfg = None
        les = lesson_mod.generate(articles, cfg, on_event=lambda msg: log_step("学习卡", msg))
        paths = lesson_mod.save(les, out_dir)
        info("③ 输出")
        info(f"  · {paths['html']}")
        info(f"  · {paths['json']}")
        info(
            f"\n完成：{len(les.items)} 张卡 / {les.word_count} 个词 / {les.quiz_count} 道题 / {les.date}"
        )
        return 0

    if args.brief:
        import brief as brief_mod

        cfg = None
        if not args.no_llm:
            try:
                cfg = llm.load_config(args.config)
            except llm.LLMError as exc:
                die(str(exc))
            if not cfg.api_key:
                info("  · 没有 API key：只生成标题清单，不写摘要、不选词")
                cfg = None
        br = brief_mod.generate(articles, cfg, on_event=lambda msg: log_step("摘要", msg))
        paths = brief_mod.save(br, out_dir)
        info("③ 输出")
        info(f"  · {paths['html']}")
        info(f"  · {paths['json']}")
        info(f"\n完成：{len(br.items)} 条摘要 / {len(br.vocab)} 个词 / {br.date}")
        return 0

    if args.model_output:
        path = Path(args.model_output)
        if not path.exists():
            die(f"找不到稿件文件：{path}")
        info(f"  · 使用本地稿件 {path.name}（不调用 API）")
        rep = report_mod.parse_model_output(path.read_text(encoding="utf-8"))
        model_name = f"本地稿件（{path.name}）"
    elif args.demo and not args.no_llm:
        info("  · 演示模式：读取模拟的模型输出（未调用 API）")
        raw = (FIXTURES / "demo_model_output.txt").read_text(encoding="utf-8")
        rep = report_mod.parse_model_output(raw)
        model_name = "演示数据（未调用 API）"
    else:
        cfg = None
        if not args.no_llm:
            try:
                cfg = llm.load_config(args.config)
            except llm.LLMError as exc:
                die(str(exc))
            if not cfg.api_key:
                die(
                    "没有配置 API key。\n"
                    "  · 设置环境变量（PowerShell）：$env:DEEPSEEK_API_KEY=\"sk-...\"\n"
                    "  · 或复制 config.example.toml 为 config.toml 并填写 api_key\n"
                    "  · 想先看排版：加 --no-llm 或 --demo"
                )
            info(f"  · {cfg!r}")
        try:
            rep, model_name = pipeline.generate(
                articles,
                cfg,
                no_llm=args.no_llm,
                on_event=log_step,
                prompt_builder=prompt_builder,
            )
        except llm.LLMError as exc:
            die(f"模型调用失败：{exc}")
        except pipeline.ParseFailed as exc:
            saved = save_failed_output(exc.raw)
            die(f"{exc}。原始输出已存到 {saved}", 3)

    if args.show_raw and rep.raw:
        print("\n----- 模型原始输出 -----")
        print(rep.raw)

    info("③ 输出")
    paths = pipeline.save(rep, articles, model_name, out_dir, source_label=source_label)
    for key in ("html", "md", "json"):
        info(f"  · {paths[key]}")
    info(
        f"\n完成：{rep.chars} 字日文 / {len(rep.sections)} 段 / {len(rep.vocab)} 个词，"
        f"耗时 {time.time() - started:.1f}s"
    )

    if args.open:
        webbrowser.open(paths["html"].as_uri())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
