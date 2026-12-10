"""第二个采集源：NHK 新闻 RSS（www3 的 Easy 站被墙时的替代方案）。

为什么是 RSS：`www3.nhk.or.jp`（NHK Easy）在很多网络里直接连不上，而
`www.nhk.or.jp/rss/news/cat0.xml` 是可访问的，给的是**当天真实新闻**的标题 +
100–200 字导语。单条导语太短，但一次取 6–7 条正好凑成 1000 字上下的日报，
而且内容全部来自原文，不需要模型编。

拿到的每个条目都转成和 Easy 一样的 Article，所以后面的
prompt / 解析 / 渲染 / 网页版都不需要改。
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

import collector
from furigana import Node

BASE = "https://www.nhk.or.jp/rss/news"
# 主要 / 社会 / 科学文化 / 政治 / 経済 / 国際 / スポーツ / 暮らし
FEEDS = {
    "main": f"{BASE}/cat0.xml",
    "society": f"{BASE}/cat1.xml",
    "culture": f"{BASE}/cat2.xml",
    "politics": f"{BASE}/cat3.xml",
    "economy": f"{BASE}/cat4.xml",
    "world": f"{BASE}/cat5.xml",
    "sports": f"{BASE}/cat6.xml",
    "life": f"{BASE}/cat7.xml",
}
# 页面上分组用的顺序与中文名
CATEGORIES = [
    ("main", "主要"),
    ("society", "社会"),
    ("politics", "政治"),
    ("economy", "经济"),
    ("world", "国际"),
    ("sports", "体育"),
    ("culture", "科学・文化"),
    ("life", "生活"),
]
CATEGORY_LABEL = dict(CATEGORIES)
UA = collector.USER_AGENT


def resolve_feeds(value: str) -> tuple[str, ...]:
    value = (value or "main").strip()
    if value in ("all", "auto", "*"):
        return tuple(key for key, _ in CATEGORIES)
    return tuple(f.strip() for f in value.split(",") if f.strip())


def _clean(text: str) -> str:
    text = (text or "").strip()
    text = re.sub(r"\s+", " ", text)
    # NHK 用 ※ 标注难字说明，例如「そ※合憲三さん」+「※「そ」は石へんに夾」
    text = re.sub(r"※「[^」]{1,4}」は[^。]{0,20}。?", "", text)
    text = text.replace("※", "").strip()
    # RSS 的导语常在句子中间被截断（以「…」结尾）。截断处补不出事实，
    # 所以直接回退到最后一个句号，避免报告里出现「…中央銀行で…」这种半句。
    text = re.sub(r"[…\.]{2,}\s*$", "", text).strip()
    if text and text[-1] not in "。！？":
        cut = max(text.rfind("。"), text.rfind("！"), text.rfind("？"))
        if cut >= 40:
            text = text[: cut + 1]
    return text


def _slug(link: str) -> str:
    m = re.search(r"(nd-[0-9a-z]+)", link or "")
    if m:
        return m.group(1)
    return re.sub(r"\W+", "", (link or "").rsplit("/", 1)[-1]) or "rss"


def parse_rss(xml_text: str) -> list[dict]:
    root = ET.fromstring(xml_text)
    items = []
    for node in root.iter("item"):
        title = _clean(node.findtext("title") or "")
        desc = _clean(node.findtext("description") or "")
        link = (node.findtext("link") or "").strip()
        pub = node.findtext("pubDate") or ""
        published = ""
        if pub:
            try:
                published = parsedate_to_datetime(pub).strftime("%Y-%m-%d %H:%M")
            except (TypeError, ValueError):
                published = ""
        if not title:
            continue
        # NHK 在标题里用「※」标注生僻字（如「そ※合憲三」+「※「そ」は石へんに夾」），
        # 拿不到那个字就写不对人名，这种条目直接跳过，避免报告里出现错名字。
        if "※" in (node.findtext("title") or "") or "※" in (node.findtext("description") or ""):
            continue
        items.append({"title": title, "lead": desc, "link": link, "published": published})
    return items


def fetch_feed(feed: str = "main", timeout: int = 12) -> list[dict]:
    url = FEEDS.get(feed, feed)
    return parse_rss(collector.fetch(url, timeout=timeout, retries=1))


def _to_article(feed: str, entry: dict) -> collector.Article:
    # 频道名只用来做取稿的轮转，不当作主题：NHK 的 RSS 频道里混着别类新闻，
    # 主题交给模型在摘要时判断（见 brief.py）。
    return collector.Article(
        news_id=_slug(entry["link"]),
        title=entry["title"],
        paragraphs=[[Node(entry["lead"])]],
        published=entry["published"],
        url=entry["link"],
    )


def fetch_latest(limit: int = 6, feeds: tuple[str, ...] = ("main",), timeout: int = 12):
    """取若干条新闻，转成 Article 列表（每条一个导语段落，带上频道名）。"""
    seen: set[str] = set()
    articles = []
    for feed in feeds:
        try:
            entries = fetch_feed(feed, timeout=timeout)
        except Exception:  # noqa: BLE001 - 单个 feed 挂了不影响其它
            continue
        for entry in entries:
            slug = _slug(entry["link"])
            if slug in seen or not entry["lead"]:
                continue
            seen.add(slug)
            articles.append(_to_article(feed, entry))
            if len(articles) >= limit:
                return articles
    return articles


def fetch_balanced(
    count: int = 8,
    feeds: tuple[str, ...] = (),
    timeout: int = 12,
    per_feed: int = 3,
) -> list[collector.Article]:
    """按频道轮转取稿：每个频道最多取 per_feed 条，再轮流补到 count 条。

    这样 6 条不会全来自「主要」，社会/经济/国际/体育都能露面，
    页面上的分组才有意义。
    """
    feeds = feeds or tuple(key for key, _ in CATEGORIES)
    pools: dict[str, list[dict]] = {}
    seen: set[str] = set()
    for feed in feeds:
        try:
            entries = fetch_feed(feed, timeout=timeout)
        except Exception:  # noqa: BLE001
            continue
        bucket: list[dict] = []
        for entry in entries:
            slug = _slug(entry["link"])
            if not entry["lead"] or slug in seen:
                continue
            seen.add(slug)
            bucket.append(entry)
            if len(bucket) >= per_feed:
                break
        if bucket:
            pools[feed] = bucket

    picked: list[tuple[str, dict]] = []
    while len(picked) < count and any(pools.values()):
        for feed in feeds:
            bucket = pools.get(feed)
            if not bucket:
                continue
            picked.append((feed, bucket.pop(0)))
            if len(picked) >= count:
                break
    return [_to_article(feed, entry) for feed, entry in picked]


def sort_by_category(articles: list[collector.Article]) -> list[collector.Article]:
    """按「主要 → 社会 → 政治 → …」的顺序重排，同组内保持 RSS 顺序。"""
    order = {label: idx for idx, (_, label) in enumerate(CATEGORIES)}
    return sorted(articles, key=lambda a: order.get(a.category, 99))
