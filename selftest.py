"""自检：python main.py --selftest（不联网、不调用 API）。"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass

import collector
import offline
import prompt as prompt_mod
import render
import report as report_mod
from furigana import Node, plain_text, render as render_nodes, split_furigana, to_furigana_text

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class TestFurigana(unittest.TestCase):
    def test_split_basic(self):
        nodes = split_furigana("地震（じしん）が起きた。")
        self.assertEqual([(n.text, n.read) for n in nodes], [("地震", "じしん"), ("が起きた。", None)])

    def test_ignore_non_kana_parenthesis(self):
        nodes = split_furigana("会議（注）で3人（にん）が話した。")
        self.assertEqual(nodes[0].text, "会議（注）で")
        self.assertTrue(any(n.read == "にん" for n in nodes))

    def test_number_prefix(self):
        nodes = split_furigana("1回（いっかい）に2冊（さつ）まで")
        self.assertEqual(nodes[0].text, "1回")
        self.assertEqual(nodes[0].read, "いっかい")

    def test_roundtrip(self):
        text = "東京（とうきょう）で会議（かいぎ）がある。"
        self.assertEqual(to_furigana_text(split_furigana(text)), text)

    def test_render_escapes_html(self):
        out = render_nodes([Node("<script>alert(1)</script>")])
        self.assertNotIn("<script>alert", out)
        self.assertIn("&lt;script&gt;", out)

    def test_render_ruby_and_mark(self):
        nodes = split_furigana("地震（じしん）の被害（ひがい）")
        out = render_nodes(nodes, vocab=["地震"])
        self.assertIn("<ruby>", out)
        self.assertIn('<mark class="kw">地震</mark>', out)
        self.assertIn("<rt>じしん</rt>", out)

    def test_mark_longest_first(self):
        nodes = [Node("電子書籍と書籍")]
        out = render_nodes(nodes, vocab=["書籍", "電子書籍"])
        self.assertEqual(out.count("<mark"), 2)
        self.assertIn('<mark class="kw">電子書籍</mark>', out)

    def test_mark_spans_ruby_boundary(self):
        # 「貸（か）し出（だ）し」被切成 3 个 Node，词表里的「貸し出し」仍要整词高亮
        nodes = split_furigana("貸（か）し出（だ）しを始めた")
        out = render_nodes(nodes, vocab=["貸し出し"])
        self.assertEqual(out.count('<mark class="kw">'), 4)
        self.assertIn("貸</mark>", out)


class TestCollector(unittest.TestCase):
    def setUp(self):
        self.items = collector.parse_news_list(
            json.loads((FIXTURES / "news-list.json").read_text(encoding="utf-8"))
        )

    def test_list_parsed(self):
        ids = [i.news_id for i in self.items]
        self.assertEqual(ids[0], "k1000000001")  # 按时间倒序
        self.assertEqual(len(ids), 3)
        self.assertEqual(len(set(ids)), len(ids))

    def test_title_ruby(self):
        item = self.items[0]
        self.assertIn("図書館", item.title_plain)

    def test_article_paragraphs(self):
        html = (FIXTURES / "k1000000001.html").read_text(encoding="utf-8")
        art = collector.parse_article_html(html, news_id="k1000000001")
        self.assertEqual(art.title, "図書館で電子書籍の貸し出し")
        self.assertGreaterEqual(len(art.paragraphs), 5)
        self.assertGreater(art.chars, 300)
        joined = plain_text([n for p in art.paragraphs for n in p])
        self.assertIn("電子書籍", joined)
        # 正文不能混入页脚版权
        self.assertNotIn("Copyright", joined)
        # 假名结构保住了
        self.assertTrue(any(n.is_ruby for p in art.paragraphs for n in p))

    def test_fallback_for_unknown_layout(self):
        html = (
            '<html><body><div class="x">'
            "<p><ruby>日本<rt>にほん</rt></ruby>のニュースです。</p>"
            "</div></body></html>"
        )
        art = collector.parse_article_html(html)
        self.assertEqual(len(art.paragraphs), 1)


class TestReport(unittest.TestCase):
    def test_demo_output(self):
        raw = (FIXTURES / "demo_model_output.txt").read_text(encoding="utf-8")
        rep = report_mod.parse_model_output(raw)
        self.assertEqual(rep.title, "図書館と駅で広がるデジタルの支援")
        self.assertEqual(len(rep.sections), 7)
        self.assertEqual(len(rep.vocab), 15)
        self.assertTrue(all(s.zh for s in rep.sections))
        self.assertGreater(rep.chars, 850)
        self.assertIn("検討", rep.vocab_words)
        self.assertEqual(rep.vocab[0].read, "けんとう")

    def test_tolerates_messy_format(self):
        raw = """```text
        ＃ＴＩＴＬＥ
        **テスト見出し**
        ##S
        **地震（じしん）**がありました。
        ##Z
        **发生了地震。**
        #V
        1. 地震（じしん） :: 地震 :: 地震がありました
        ```"""
        rep = report_mod.parse_model_output(raw)
        self.assertEqual(rep.sections[0].zh, "发生了地震。")
        self.assertEqual(rep.vocab[0].word, "地震")
        self.assertEqual(rep.vocab[0].read, "じしん")
        self.assertEqual(rep.vocab[0].meaning, "地震")

    def test_legacy_dash_separator(self):
        raw = "## 日文报告\n\n地震（じしん）です。\n---\n这是地震。\n"
        rep = report_mod.parse_model_output(raw)
        self.assertEqual(len(rep.sections), 1)
        self.assertEqual(rep.sections[0].zh, "这是地震。")

    def test_empty_raises(self):
        with self.assertRaises(report_mod.ParseError):
            report_mod.parse_model_output("抱歉，我无法完成。")

    def test_markdown_export(self):
        raw = (FIXTURES / "demo_model_output.txt").read_text(encoding="utf-8")
        md = report_mod.to_markdown(report_mod.parse_model_output(raw), {"date": "2026-12-10"})
        self.assertIn("## 核心词汇", md)
        self.assertIn("| 検討", md)


class TestPromptAndRender(unittest.TestCase):
    def setUp(self):
        self.art = collector.parse_article_html(
            (FIXTURES / "k1000000001.html").read_text(encoding="utf-8"),
            news_id="k1000000001",
        )

    def test_prompt_contains_ruby_and_article(self):
        text = prompt_mod.build_user_prompt([self.art, self.art])
        self.assertIn("記事1", text)
        self.assertIn("記事2", text)
        self.assertIn("（", text)
        self.assertIn("#S", text)
        self.assertLess(len(text), 20000)

    def test_html_report(self):
        raw = (FIXTURES / "demo_model_output.txt").read_text(encoding="utf-8")
        rep = report_mod.parse_model_output(raw)
        html = render.build_html(rep, meta={"date": "2026-12-10", "model": "demo"}, sources=[("NHK", "https://example.com")])
        self.assertIn("<!doctype html>", html)
        self.assertIn("<rt>", html)
        self.assertIn('<mark class="kw">検討</mark>', html)
        self.assertIn("核心词汇", html)
        self.assertNotIn("{{", html)
        self.assertGreater(html.count('class="sec"'), 3)

    def test_offline_report(self):
        rep = offline.build_local_report([self.art])
        self.assertTrue(rep.sections)
        self.assertTrue(rep.vocab)
        self.assertLessEqual(rep.chars, 1400)


class TestRss(unittest.TestCase):
    RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel>
  <item>
    <title>テスト見出し</title>
    <description>これはテスト用のリード文です。本文が続きます。</description>
    <link>https://news.web.nhk/newsweb/na/nd-20261210de00001</link>
    <pubDate>Thu, 10 Dec 2026 18:33:00 +0900</pubDate>
  </item>
  <item>
    <title>生僻字そ※合憲三さん</title>
    <description>※「そ」は石へんに夾</description>
    <link>https://news.web.nhk/newsweb/na/nd-20261210de00002</link>
    <pubDate>Thu, 10 Dec 2026 19:00:00 +0900</pubDate>
  </item>
</channel></rss>"""

    def test_parse(self):
        import nhk_rss

        items = nhk_rss.parse_rss(self.RSS)
        self.assertEqual(len(items), 1)  # ※ 条目标注无法还原，跳过
        self.assertEqual(items[0]["title"], "テスト見出し")
        self.assertEqual(items[0]["published"], "2026-12-10 18:33")
        self.assertTrue(items[0]["lead"].startswith("これはテスト"))

    def test_digest_prompt(self):
        import nhk_rss

        article = collector.Article(
            news_id="nd-1", title="テスト", paragraphs=[[Node("テストのリード文です。")]], url="https://x"
        )
        text = prompt_mod.build_digest_prompt([article])
        self.assertIn("1本", text)
        self.assertIn("#S", text)
        self.assertIn("テストのリード文です。", text)


class TestBrief(unittest.TestCase):
    MODEL_OUT = """#TITLE
测试摘要
#B
第一件事的中文摘要，只依据导语写成。
#B
第二件事的中文摘要，同样只依据导语。
#V
地震 :: じしん :: 地震
#V
津波（つなみ） :: 海啸
"""

    def setUp(self):
        import collector

        self.articles = [
            collector.Article(news_id="n1", title="地震がありました", paragraphs=[[Node("地震です。")]], url="https://example.com/1", published="2026-12-10 10:00"),
            collector.Article(news_id="n2", title="津波に注意", paragraphs=[[Node("津波です。")]], url="https://example.com/2", published="2026-12-10 11:00"),
        ]

    def test_parse_pairs_summaries_with_articles(self):
        import brief

        b = brief.parse(self.MODEL_OUT, self.articles, "test-model")
        self.assertEqual(len(b.items), 2)
        self.assertEqual(b.items[0].zh, "第一件事的中文摘要，只依据导语写成。")
        self.assertEqual(b.items[1].url, "https://example.com/2")
        self.assertEqual(b.vocab[0].word, "地震")
        self.assertEqual(b.vocab[1].read, "つなみ")

    def test_render_has_links_and_no_body(self):
        import brief

        b = brief.parse(self.MODEL_OUT, self.articles, "test-model")
        html = brief.render_html(b)
        self.assertIn("NHK 原文", html)
        self.assertIn("https://example.com/1", html)
        self.assertIn("今日の単語", html)
        self.assertNotIn("地震です。", html)  # 不复制原文正文
        self.assertIn("著作权归 NHK", html)

    def test_category_prefix(self):
        import brief

        out = """#TITLE
测试
#B
〔社会〕第一件事。
#B
〔经济〕第二件事。
#B
〔不存在的分类〕第三件事。
"""
        arts = self.articles + [
            collector.Article(news_id="n3", title="三", paragraphs=[[Node("三。")]], url="https://example.com/3")
        ]
        b = brief.parse(out, arts, "m")
        self.assertEqual([i.category for i in b.items], ["社会", "经济", "其他"])
        self.assertEqual(b.items[0].zh, "第一件事。")

    def test_offline_brief(self):
        import brief

        b = brief.offline(self.articles)
        self.assertEqual(len(b.items), 2)
        self.assertTrue(all(i.zh == "" for i in b.items))
        self.assertEqual(b.vocab, [])


class TestLesson(unittest.TestCase):
    MODEL = """#TITLE
测试学习卡
#ITEM
〔社会〕地震がありました
#SUM
发生了地震，部分地区停电。
#W
地震 :: じしん :: 地震
#W
津波 :: つなみ :: 海啸
#G
〜とき :: 名詞+のとき :: 表示“……的时候” :: N4
#E
学生のとき、よく図書館へ行きました。 :: 学生时代常去图书馆。
#E
雨のときは、家で勉強します。 :: 下雨的时候在家学习。
#Q
「〜とき」の使い方として正しいものはどれか :: 子供のとき、よく泳いだ :: 子供のとき、よく泳ぐだった :: 子供のとき、よく泳いでいる :: 表示“小时候”
"""

    def setUp(self):
        from collector import Article

        self.arts = [
            Article(
                news_id="n1",
                title="地震がありました",
                paragraphs=[[Node("地震がありました。")]],
                url="https://example.com/1",
                published="2026-12-10 10:00",
            )
        ]

    def test_parse(self):
        import lesson

        les = lesson.parse(self.MODEL, self.arts, "m")
        self.assertEqual(len(les.items), 1)
        item = les.items[0]
        self.assertEqual(item.category, "社会")
        self.assertEqual(item.url, "https://example.com/1")
        self.assertEqual(len(item.words), 2)
        self.assertEqual(item.grammar.level, "N4")
        self.assertEqual(len(item.examples), 2)
        self.assertIsNotNone(item.quiz)
        self.assertEqual(les.word_count, 2)
        self.assertEqual(les.quiz_count, 1)

    def test_copied_example_dropped(self):
        import lesson
        from collector import Article

        long_art = Article(
            news_id="n1",
            title="地震",
            paragraphs=[[Node("長野県で行われた私的な訓練に参加したあと死亡しました。")]],
            url="https://example.com/1",
            published="2026-12-10 10:00",
        )
        copied = self.MODEL.replace(
            "学生のとき、よく図書館へ行きました。 :: 学生时代常去图书馆。",
            "長野県で行われた私的な訓練に参加したあと死亡しました。 :: 参加后死亡。",
        )
        les = lesson.parse(copied, [long_art], "m")
        self.assertEqual(len(les.items[0].examples), 1)  # 与导语重合的那条被丢掉

    def test_japanese_summary_dropped(self):
        import lesson

        jp = self.MODEL.replace("发生了地震，部分地区停电。", "地震がありました。")
        les = lesson.parse(jp, self.arts, "m")
        self.assertEqual(les.items[0].summary, "")

    def test_render_safe(self):
        import lesson

        les = lesson.parse(self.MODEL, self.arts, "m")
        html = lesson.render_html(les)
        self.assertIn("〜とき", html)
        self.assertIn("看答案与解析", html)
        self.assertIn("https://example.com/1", html)
        self.assertNotIn("地震がありました。", html)  # 不复制原文正文


def run() -> int:
    suite = unittest.TestLoader().loadTestsFromModule(__import__(__name__))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print("\n自检通过 ✓" if result.wasSuccessful() else "\n自检失败 ✗")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(run())
