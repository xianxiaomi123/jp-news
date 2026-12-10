"""采集层：NHK NEWS WEB EASY。

NHK Easy 提供两份现成数据：
  1. news-list.json  —— 按日期列出当天所有新闻（标题、ID、时间）
  2. {news_id}.html  —— 正文，汉字全部包在 <ruby>漢字<rt>かんじ</rt></ruby> 里

正因为原文自带假名，处理层只需要「浓缩 + 翻译」，不必让模型从零猜读音，
准确率高得多。本模块只依赖标准库（urllib + html.parser）。
"""

from __future__ import annotations

import gzip
import json
import re
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from html.parser import HTMLParser

from furigana import Node, char_count, normalize_paragraph, plain_text, to_furigana_text

BASE_URL = "https://www3.nhk.or.jp/news/easy"
LIST_URL = f"{BASE_URL}/news-list.json"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 jp-news-pipeline/1.0"
)

VOID_TAGS = {"br", "img", "hr", "meta", "link", "input", "source", "area", "col"}


class FetchError(RuntimeError):
    pass


# ---------------------------------------------------------------- HTTP


def fetch(url: str, timeout: int = 25, retries: int = 3) -> str:
    """带重试的 GET，返回解码后的文本。"""
    last: Exception | None = None
    for attempt in range(retries):
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
                "Accept-Language": "ja,en;q=0.8",
                "Accept-Encoding": "gzip",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                charset = "utf-8"
                ctype = resp.headers.get("Content-Type", "")
                m = re.search(r"charset=([\w-]+)", ctype, re.I)
                if m:
                    charset = m.group(1)
                return raw.decode(charset, errors="replace")
        except (urllib.error.HTTPError, urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
            last = exc
            if attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
    raise FetchError(f"请求失败：{url}（{type(last).__name__}: {last}）")


# ---------------------------------------------------------------- 列表


@dataclass
class NewsItem:
    news_id: str
    title: str
    published: str = ""
    title_ruby: str = ""

    @property
    def url(self) -> str:
        return article_url(self.news_id)

    @property
    def date(self) -> str:
        return self.published[:10]

    @property
    def title_plain(self) -> str:
        return plain_text(split_ruby_text(self.title_ruby)) if self.title_ruby else self.title


def split_ruby_text(text: str) -> list[Node]:
    """NHK 的 title_with_ruby 用 <ruby> 标记，复用 HTML 解析。"""
    if not text:
        return []
    nodes, _ = parse_fragment(text)
    return nodes


def article_url(news_id: str) -> str:
    return f"{BASE_URL}/{news_id}/{news_id}.html"


def _add_item(out: list[NewsItem], entry: dict, date: str = "") -> None:
    news_id = entry.get("news_id") or entry.get("id")
    if not news_id:
        return
    if entry.get("news_web_easy") is False:
        return
    out.append(
        NewsItem(
            news_id=str(news_id),
            title=(entry.get("title") or "").strip(),
            title_ruby=(entry.get("title_with_ruby") or "").strip(),
            published=(entry.get("news_prearranged_time") or date or "").strip(),
        )
    )


def parse_news_list(raw: object) -> list[NewsItem]:
    """news-list.json 结构偶有调整，这里做宽松归一化。

    见过两种形态：
        [{"2026-12-10": [ {...}, ... ]}, ...]
        {"2026-12-10": [ ... ]}
    两种都能吃，重复 ID 只留一条，按时间倒序。
    """
    items: list[NewsItem] = []

    def walk(node: object, date: str = "") -> None:
        if isinstance(node, list):
            for child in node:
                walk(child, date)
        elif isinstance(node, dict):
            if node.get("news_id") or node.get("id"):
                _add_item(items, node, date)
                return
            for key, value in node.items():
                walk(value, key if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(key)) else date)

    walk(raw)

    seen: set[str] = set()
    unique = []
    for it in items:
        if it.news_id in seen:
            continue
        seen.add(it.news_id)
        unique.append(it)
    unique.sort(key=lambda x: x.published, reverse=True)
    return unique


def fetch_news_list(timeout: int = 25, retries: int = 3) -> list[NewsItem]:
    payload = json.loads(fetch(LIST_URL, timeout=timeout, retries=retries))
    return parse_news_list(payload)


# ---------------------------------------------------------------- 正文


@dataclass
class Article:
    news_id: str
    title: str
    paragraphs: list[list[Node]] = field(default_factory=list)
    published: str = ""
    url: str = ""
    category: str = ""

    @property
    def chars(self) -> int:
        return sum(char_count(p) for p in self.paragraphs)

    def prompt_text(self) -> str:
        body = "\n".join(to_furigana_text(p) for p in self.paragraphs if p)
        return f"【{self.title}】\n{body}"


class _ArticleParser(HTMLParser):
    """从 NHK Easy 页面里抠出标题与正文段落（保留 ruby 结构）。"""

    def __init__(self, mode: str = "body") -> None:
        super().__init__(convert_charrefs=True)
        self.mode = mode
        self.in_body = False
        self.body_depth = 0
        self.title_parts: list[str] = []
        self._title_depth = 0
        self.paragraphs: list[list[Node]] = []
        self._buf: list[Node] = []
        self._p_depth = 0
        self._ruby: list[list[str]] = []
        self._in_rt = False

    # --- 内部工具
    def _flush(self) -> None:
        if self._buf:
            para = normalize_paragraph(self._buf)
            if para:
                self.paragraphs.append(para)
        self._buf = []

    def _push_text(self, data: str) -> None:
        if self._ruby:
            self._ruby[-1][1 if self._in_rt else 0] += data
            return
        self._buf.append(Node(data))

    # --- HTMLParser 回调
    def handle_starttag(self, tag: str, attrs) -> None:
        a = {k: (v or "") for k, v in attrs}
        classes = a.get("class", "")

        if not self.title_parts and (
            tag in ("h1", "h2") or ("title" in classes and tag in ("div", "p", "span"))
        ):
            self._title_depth = 1

        if tag == "ruby":
            self._ruby.append(["", ""])
            self._in_rt = False
            return
        if tag == "rt":
            self._in_rt = True
            return

        if a.get("id") == "js-news-body" or "news-body" in classes:
            self.in_body = True
            self.body_depth = 1
            return

        if self.in_body:
            if tag == "p":
                self._p_depth += 1
                if self._p_depth == 1:
                    self._flush()
                return
            if tag == "br":
                self._push_text("\n")
                return
            if tag not in VOID_TAGS:
                self.body_depth += 1
            return

        # 兜底模式：整页所有 <p> 都当正文候选，后面再过滤
        if self.mode == "all" and tag == "p":
            self._p_depth += 1
            if self._p_depth == 1:
                self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag == "rt":
            self._in_rt = False
            return
        if tag == "ruby" and self._ruby:
            base, read = self._ruby.pop()
            self._in_rt = False
            base, read = base.strip(), read.strip()
            if base:
                self._buf.append(Node(base, read or None))
            return

        if self._title_depth and tag in ("h1", "h2", "div", "p", "span"):
            self._title_depth = 0

        if tag == "p" and self._p_depth:
            self._p_depth -= 1
            if self._p_depth == 0:
                self._flush()
            return

        if self.in_body and tag not in VOID_TAGS:
            self.body_depth -= 1
            if self.body_depth <= 0:
                self._flush()
                self.in_body = False

    def handle_data(self, data: str) -> None:
        if self._title_depth:
            self.title_parts.append(data)
            return
        if not data.strip() and not self._buf:
            return
        if self.in_body or (self.mode == "all" and self._p_depth):
            self._push_text(data)

    def close(self) -> None:  # noqa: A003 - HTMLParser API
        super().close()
        self._flush()


def parse_fragment(fragment: str) -> tuple[list[Node], str]:
    """解析一段 HTML 片段，返回 (Node 列表, 纯文本)。"""
    parser = _ArticleParser(mode="all")
    parser.in_body = True
    parser.body_depth = 1
    parser.feed(fragment)
    parser.close()
    nodes: list[Node] = []
    for para in parser.paragraphs:
        nodes.extend(para)
    return nodes, plain_text(nodes)


def _looks_like_body(paras: list[list[Node]]) -> bool:
    for para in paras:
        text = plain_text(para)
        if any(n.is_ruby for n in para) and len(text) >= 8:
            return True
    return False


def parse_article_html(html_text: str, news_id: str = "", url: str = "") -> Article:
    parser = _ArticleParser(mode="body")
    parser.feed(html_text)
    parser.close()

    if not _looks_like_body(parser.paragraphs):
        # 页面改版时退回「全页 <p>」扫描，只要带假名就算正文
        parser = _ArticleParser(mode="all")
        parser.feed(html_text)
        parser.close()
        paras = [
            p
            for p in parser.paragraphs
            if len(plain_text(p)) >= 10 and any(n.is_ruby for n in p)
        ]
        parser.paragraphs = paras

    title = re.sub(r"\s+", " ", "".join(parser.title_parts)).strip()
    paragraphs = [p for p in parser.paragraphs if plain_text(p).strip()]

    published = ""
    m = re.search(r"(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日", html_text)
    if m:
        published = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"

    return Article(
        news_id=news_id,
        title=title,
        paragraphs=paragraphs,
        published=published,
        url=url or article_url(news_id),
    )


def fetch_article(news_id: str, timeout: int = 25) -> Article:
    url = article_url(news_id)
    return parse_article_html(fetch(url, timeout=timeout), news_id=news_id, url=url)
