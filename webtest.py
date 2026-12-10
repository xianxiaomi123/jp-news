"""针对网页版接口的端到端自检（需先启动 webapp.py）。

用法：python webtest.py --port 8765
只依赖标准库：urllib。
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:8765"


def get(path: str) -> tuple[int, str]:
    with urllib.request.urlopen(BASE + path, timeout=30) as resp:
        return resp.status, resp.read().decode("utf-8")


def post(path: str, payload: dict) -> tuple[int, str]:
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.status, resp.read().decode("utf-8")


def main() -> int:
    ok = True

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + (f"  {detail}" if detail and not cond else ""))
        ok = ok and cond

    status, html = get("/")
    check("GET / 返回页面", status == 200 and "<title>jp-news" in html)
    check("页面引用样式与脚本", "/web/styles.css" in html and "/web/app.js" in html)

    status, body = get("/web/styles.css")
    check("GET 静态 CSS", status == 200 and "--accent" in body)

    status, body = get("/api/status")
    data = json.loads(body)
    check("GET /api/status", status == 200 and "provider" in data and "has_key" in data)

    status, body = get("/api/news?demo=1")
    news = json.loads(body)
    check("GET /api/news?demo=1", status == 200 and news["demo"] and len(news["dates"]) >= 1)
    ids = [i["id"] for i in news["dates"][0]["items"]]
    check("演示列表有文章", len(ids) >= 2, str(ids))

    status, body = post("/api/generate", {"ids": ids, "demo": True, "mode": "llm"})
    job = json.loads(body)["job"]
    job_id = job["id"]

    result = None
    for _ in range(60):
        time.sleep(0.5)
        status, body = get(f"/api/job/{job_id}")
        job = json.loads(body)
        if job["status"] != "running":
            break
    check("任务完成", job["status"] == "done", json.dumps(job, ensure_ascii=False)[:300])
    if job["status"] == "done":
        result = job["result"]
        check("结果含统计", result["chars"] > 500 and result["sections"] >= 4 and result["vocab"] >= 10)
        check("结果含日志", len(job["log"]) >= 3)

        status, html = get(result["html"])
        check("报告 HTML 可访问", status == 200 and "<ruby>" in html and "核心词汇" in html)
        check("报告有黄色高亮", '<mark class="kw">' in html)

        status, md = get(result["md"])
        check("Markdown 可下载", status == 200 and "## 核心词汇" in md)

        status, csv_text = get(result["csv"])
        check("CSV 导出", status == 200 and csv_text.startswith("\ufeff") and "単語" in csv_text)

    status, body = get("/api/reports")
    reports = json.loads(body)["reports"]
    check("GET /api/reports", status == 200 and any(r["base"] for r in reports))

    status, body = get("/api/report/" + reports[0]["base"])
    check("GET /api/report/<base>", status == 200 and "vocab" in json.loads(body))

    try:
        get("/../webapp.py")
        traversal_blocked = True
    except urllib.error.HTTPError as exc:
        traversal_blocked = exc.code in (400, 404)
    check("路径穿越被拦截", traversal_blocked)

    status, body = post("/api/generate", {"ids": [], "demo": True, "mode": "llm"})
    check("演示模式允许空选择（用全部样例）", status == 200)

    print("\n全部通过 ✓" if ok else "\n有失败项 ✗")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
