"""本地网页版：把 jp-news 流水线包成一个单页应用。

只依赖标准库：http.server + threading + json。设计上刻意做小：
- 只监听 127.0.0.1，不对外网开放（没有鉴权，不适合暴露到公网）
- 任务在后台线程跑，前端轮询 /api/job/<id>，长耗时（模型调用 30–60 秒）不会卡住页面
- 设置（provider / model / key）存在本地 .webapp-settings.json；勾选「记住」才落盘
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import socket
import sys
import threading
import time
import uuid
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import collector  # noqa: E402
import doctor  # noqa: E402
import llm  # noqa: E402
import nhk_rss  # noqa: E402
import pipeline  # noqa: E402
import prompt as prompt_mod  # noqa: E402
import report as report_mod  # noqa: E402

WEB_DIR = HERE / "web"
OUT_DIR = HERE / "out"
FIXTURES = HERE / "fixtures"
SETTINGS_FILE = HERE / ".webapp-settings.json"
DEMO_IDS = ("k1000000001", "k1000000002")
NEWS_TTL = 600  # 列表缓存 10 分钟，避免反复请求 NHK

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass


# ---------------------------------------------------------------- 设置


def load_settings() -> dict:
    data = {"provider": "", "model": "", "api_key": "", "base_url": "", "remember": False}
    try:
        stored = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        if isinstance(stored, dict):
            data.update({k: stored.get(k, data[k]) for k in data})
    except (OSError, json.JSONDecodeError):
        pass
    return data


def save_settings(settings: dict) -> None:
    payload = {
        "provider": settings.get("provider", ""),
        "model": settings.get("model", ""),
        "base_url": settings.get("base_url", ""),
        "api_key": settings.get("api_key", "") if settings.get("remember") else "",
        "remember": bool(settings.get("remember")),
    }
    SETTINGS_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def resolve_config(settings: dict) -> llm.LLMConfig:
    base = llm.load_config(str(HERE / "config.toml"))
    provider = (settings.get("provider") or base.provider).strip()
    provider = llm.ALIASES.get(provider, provider)
    model = (settings.get("model") or "").strip()
    if not model:
        model = base.model if provider == base.provider else None
    key = llm.clean_key(settings.get("api_key")) or base.api_key
    base_url = (settings.get("base_url") or "").strip().rstrip("/") or None
    if base_url is None and provider == base.provider:
        base_url = base.base_url  # config.toml / 环境变量里的自定义网关
    return llm.LLMConfig(
        provider=provider,
        model=model,
        api_key=key,
        base_url=base_url,
        temperature=base.temperature,
        max_tokens=base.max_tokens,
        timeout=base.timeout,
    )


# ---------------------------------------------------------------- 状态


class State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.jobs: dict[str, dict] = {}
        self.settings = load_settings()
        self.news = {"ts": 0.0, "items": [], "error": ""}
        self.rss = {"ts": 0.0, "items": [], "error": ""}

    # --- NHK 新闻 RSS（Easy 站被墙时的替代源）
    def get_rss(self, force: bool = False) -> tuple[list, str]:
        with self.lock:
            fresh = time.time() - self.rss["ts"] < NEWS_TTL
            if fresh and not force:
                return self.rss["items"], self.rss["error"]
        try:
            items = nhk_rss.fetch_latest(limit=10, feeds=("main",), timeout=12)
            with self.lock:
                self.rss = {"ts": time.time(), "items": items, "error": ""}
            return items, ""
        except Exception as exc:  # noqa: BLE001
            message = f"{type(exc).__name__}: {exc}"
            with self.lock:
                self.rss = {"ts": time.time(), "items": [], "error": message}
            return [], message

    # --- 新闻列表（带缓存）
    def get_news(self, force: bool = False) -> tuple[list, str]:
        with self.lock:
            fresh = time.time() - self.news["ts"] < NEWS_TTL
            if fresh and not force:
                return self.news["items"], self.news["error"]
        try:
            # 网页版等不了太久：超时 + 少重试，失败就让前端给出提示
            items = collector.fetch_news_list(timeout=12, retries=1)
            with self.lock:
                self.news = {"ts": time.time(), "items": items, "error": ""}
            return items, ""
        except Exception as exc:  # noqa: BLE001 - 网络错误种类多，统一转成提示
            message = f"{type(exc).__name__}: {exc}"
            with self.lock:
                self.news = {"ts": time.time(), "items": [], "error": message}
            return [], message

    # --- 任务
    def new_job(self) -> dict:
        job = {
            "id": uuid.uuid4().hex[:12],
            "status": "running",
            "step": pipeline.STEP_COLLECT,
            "pct": 0.02,
            "log": [],
            "result": None,
            "error": "",
            "started": time.time(),
        }
        with self.lock:
            self.jobs[job["id"]] = job
        return job

    def push(self, job: dict, step: str, message: str, pct: float | None = None) -> None:
        with self.lock:
            job["step"] = step
            job["log"].append({"t": round(time.time() - job["started"], 1), "step": step, "msg": message})
            if pct is not None:
                job["pct"] = pct

    def finish(self, job: dict, **kw) -> None:
        with self.lock:
            job.update(kw)
            if job["status"] == "running":
                job["status"] = "done"
            job["pct"] = 1.0

    def fail(self, job: dict, message: str) -> None:
        with self.lock:
            job["status"] = "error"
            job["error"] = message
            job["pct"] = 1.0
            job["log"].append({"t": round(time.time() - job["started"], 1), "step": job["step"], "msg": f"× {message}"})


STATE = State()


# ---------------------------------------------------------------- 采集封装


def demo_articles() -> list[collector.Article]:
    raw = json.loads((FIXTURES / "news-list.json").read_text(encoding="utf-8"))
    items = collector.parse_news_list(raw)
    chosen = [i for i in items if i.news_id in DEMO_IDS]
    out = []
    for item in chosen:
        path = FIXTURES / f"{item.news_id}.html"
        out.append(
            collector.parse_article_html(
                path.read_text(encoding="utf-8"),
                news_id=item.news_id,
                url=collector.article_url(item.news_id),
            )
        )
    return out


def run_job(job: dict, ids: list[str], demo: bool, mode: str, source: str = "easy") -> None:
    try:
        STATE.push(job, pipeline.STEP_COLLECT, "开始采集", 0.05)
        prompt_builder = None
        source_label = "NHK Easy"
        if demo:
            articles = demo_articles()
            articles = [a for a in articles if not ids or a.news_id in ids]
            STATE.push(job, pipeline.STEP_COLLECT, f"演示模式：读取 {len(articles)} 篇内置样例", 0.25)
        elif source == "rss":
            STATE.push(job, pipeline.STEP_COLLECT, "读取 NHK 新闻 RSS", 0.15)
            fetched = nhk_rss.fetch_latest(limit=10, feeds=("main",), timeout=12)
            articles = [a for a in fetched if not ids or a.news_id in ids]
            prompt_builder = prompt_mod.build_digest_prompt
            source_label = "NHK"
            STATE.push(
                job, pipeline.STEP_COLLECT,
                f"拿到 {len(articles)} 条，共 {sum(a.chars for a in articles)} 字导语", 0.3,
            )
        else:
            if not ids:
                raise ValueError("没有选择任何新闻")
            articles = []
            for nid in ids:
                STATE.push(job, pipeline.STEP_COLLECT, f"抓取 {nid} …", 0.1)
                articles.append(collector.fetch_article(nid))
            STATE.push(job, pipeline.STEP_COLLECT, f"抓到 {len(articles)} 篇，共 {sum(a.chars for a in articles)} 字", 0.3)

        if not articles:
            raise ValueError("没有可处理的文章")

        if demo and mode == "llm":
            STATE.push(job, pipeline.STEP_PROCESS, "演示模式：读取模拟的模型输出（不调用 API）", 0.5)
            raw = (FIXTURES / "demo_model_output.txt").read_text(encoding="utf-8")
            rep = report_mod.parse_model_output(raw)
            model_name = "演示数据（未调用 API）"
        else:
            cfg = None
            if mode == "llm":
                cfg = resolve_config(STATE.settings)
                if not cfg.api_key:
                    raise ValueError(
                        "没有配置 API key：去「设置」里填写，或改用「只出原文摘录」"
                    )
            STATE.push(job, pipeline.STEP_PROCESS, f"处理中（{cfg.model if cfg else '本地摘录'}）", 0.45)
            rep, model_name = pipeline.generate(
                articles,
                cfg,
                no_llm=(mode != "llm"),
                on_event=lambda step, msg: STATE.push(job, step, msg),
                prompt_builder=prompt_builder,
            )

        STATE.push(job, pipeline.STEP_SAVE, "写入报告文件", 0.85)
        paths = pipeline.save(rep, articles, model_name, OUT_DIR, source_label=source_label)
        result = {
            "title": rep.title,
            "chars": rep.chars,
            "sections": len(rep.sections),
            "vocab": len(rep.vocab),
            "model": model_name,
            "date": paths["meta"]["date"],
            "base": paths["base"].name,
            "html": f"/reports/{paths['html'].name}",
            "md": f"/reports/{paths['md'].name}",
            "csv": f"/api/export/{paths['base'].name}.csv",
            "sources": [{"title": t, "url": u} for t, u in paths["meta"]["_sources"]],
        }
        STATE.finish(job, status="done", result=result)
    except Exception as exc:  # noqa: BLE001 - 任务里任何异常都要变成可读信息
        STATE.fail(job, f"{type(exc).__name__}: {exc}")


# ---------------------------------------------------------------- 报告库


def _safe_name(name: str) -> str | None:
    name = unquote(name)
    if not re.fullmatch(r"[\w.\-]+", name):
        return None
    return name


def list_reports() -> list[dict]:
    reports = []
    if not OUT_DIR.exists():
        return reports
    for path in OUT_DIR.glob("jpnews-*.json"):
        data = pipeline.load_sidecar(path) or {}
        html = path.with_suffix(".html")
        reports.append(
            {
                "base": path.stem,
                "title": data.get("title") or path.stem,
                "date": data.get("date") or "",
                "chars": data.get("chars") or 0,
                "vocab": len(data.get("vocab") or []),
                "sections": len(data.get("sections") or []),
                "model": data.get("model") or "",
                "generated_at": data.get("generated_at") or "",
                "html": f"/reports/{html.name}" if html.exists() else "",
                "md": f"/reports/{path.with_suffix('.md').name}"
                if path.with_suffix(".md").exists()
                else "",
                "csv": f"/api/export/{path.stem}.csv",
            }
        )
    reports.sort(key=lambda r: r.get("generated_at") or r["base"], reverse=True)
    return reports


def build_csv(base: str) -> str:
    name = _safe_name(base)
    if not name:
        raise ValueError("非法的文件名")
    data = pipeline.load_sidecar(OUT_DIR / f"{name}.json")
    if not data:
        raise FileNotFoundError("找不到该报告的数据文件")
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(["単語", "よみ", "意味", "例文"])
    for v in data.get("vocab") or []:
        writer.writerow([v.get("word", ""), v.get("read", ""), v.get("meaning", ""), v.get("example", "")])
    return "\ufeff" + buf.getvalue()  # BOM：Excel 直接打开不乱码


# ---------------------------------------------------------------- HTTP


CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
}


class Handler(BaseHTTPRequestHandler):
    server_version = "jp-news-web/1.0"

    # --- 小工具
    def _json(self, payload, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _bytes(self, body: bytes, ctype: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path: Path, download: str | None = None) -> None:
        if not path.is_file():
            self._json({"error": "文件不存在"}, 404)
            return
        ctype = CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream")
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{download}"')
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"请求体不是合法 JSON：{exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    def log_message(self, fmt: str, *args) -> None:  # 静音：终端只留自己的输出
        pass

    # --- 路由
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/":
                self._file(WEB_DIR / "index.html")
            elif path.startswith("/web/"):
                name = _safe_name(path[len("/web/") :])
                if not name:
                    self._json({"error": "非法的资源名"}, 400)
                    return
                self._file(WEB_DIR / name)
            elif path.startswith("/reports/"):
                name = _safe_name(path[len("/reports/") :])
                if not name:
                    self._json({"error": "非法的文件名"}, 400)
                    return
                self._file(OUT_DIR / name)
            elif path == "/api/status":
                self._json(self.api_status())
            elif path == "/api/news":
                qs = parse_qs(parsed.query)
                demo = qs.get("demo", ["0"])[0] in ("1", "true")
                force = qs.get("refresh", ["0"])[0] in ("1", "true")
                source = qs.get("source", ["easy"])[0]
                self._json(self.api_news(demo, force, source))
            elif path.startswith("/api/job/"):
                job_id = path[len("/api/job/") :]
                with STATE.lock:
                    job = STATE.jobs.get(job_id)
                    payload = json.loads(json.dumps(job)) if job else None
                if not payload:
                    self._json({"error": "任务不存在"}, 404)
                else:
                    self._json(payload)
            elif path == "/api/reports":
                self._json({"reports": list_reports()})
            elif path == "/api/doctor":
                results = doctor.run_checks(check_api=False, timeout=8.0)
                ok, summary = doctor.verdict(results)
                self._json({"ok": ok, "summary": summary, "checks": results})
            elif path.startswith("/api/report/"):
                base = _safe_name(path[len("/api/report/") :])
                data = pipeline.load_sidecar(OUT_DIR / f"{base}.json") if base else None
                if not data:
                    self._json({"error": "找不到报告"}, 404)
                else:
                    self._json(data)
            elif path.startswith("/api/export/"):
                base = _safe_name(path[len("/api/export/") :].removesuffix(".csv"))
                if not base:
                    self._json({"error": "非法的文件名"}, 400)
                    return
                try:
                    text = build_csv(base)
                except FileNotFoundError:
                    self._json({"error": "找不到该报告"}, 404)
                    return
                except ValueError as exc:
                    self._json({"error": str(exc)}, 400)
                    return
                body = text.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header(
                    "Content-Disposition", f'attachment; filename="{base}-vocab.csv"'
                )
                self.end_headers()
                self.wfile.write(body)
            elif path == "/favicon.ico":
                self._bytes(b"", "image/x-icon")
            else:
                self._json({"error": "未知路径"}, 404)
        except BrokenPipeError:
            pass
        except Exception as exc:  # noqa: BLE001
            self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            if path == "/api/generate":
                self._json(self.api_generate(self._read_json()))
            elif path == "/api/settings":
                self._json(self.api_save_settings(self._read_json()))
            else:
                self._json({"error": "未知接口"}, 404)
        except ValueError as exc:
            self._json({"error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    # --- 接口实现
    def api_status(self) -> dict:
        try:
            cfg = resolve_config(STATE.settings)
            provider, model, has_key = cfg.provider, cfg.model, bool(cfg.api_key)
            base_url = cfg.base_url
        except Exception:  # noqa: BLE001
            provider, model, has_key, base_url = "unknown", "", False, ""
        return {
            "provider": provider,
            "model": model,
            "has_key": has_key,
            "base_url": base_url,
            "remember": bool(STATE.settings.get("remember")),
            "out_dir": str(OUT_DIR),
            "demo_ready": all((FIXTURES / f"{i}.html").exists() for i in DEMO_IDS),
        }

    def api_news(self, demo: bool, force: bool, source: str = "easy") -> dict:
        if demo:
            try:
                raw = json.loads((FIXTURES / "news-list.json").read_text(encoding="utf-8"))
                items = [i for i in collector.parse_news_list(raw) if i.news_id in DEMO_IDS]
            except Exception as exc:  # noqa: BLE001
                return {"demo": True, "dates": [], "error": f"演示数据读取失败：{exc}"}
            grouped: dict[str, list] = {}
            for item in items:
                grouped.setdefault(item.date or "未知日期", []).append(
                    {"id": item.news_id, "title": item.title, "time": item.published, "url": ""}
                )
            return {
                "demo": True,
                "source": "demo",
                "dates": [
                    {"date": date, "items": grouped[date]}
                    for date in sorted(grouped, reverse=True)
                ],
            }

        if source == "rss":
            items, error = STATE.get_rss(force=force)
            grouped = {}
            for art in items:
                key = (art.published or "")[:10] or "未知日期"
                grouped.setdefault(key, []).append(
                    {"id": art.news_id, "title": art.title, "time": art.published, "url": art.url}
                )
            return {
                "demo": False,
                "source": "rss",
                "error": error,
                "dates": [{"date": d, "items": grouped[d]} for d in sorted(grouped, reverse=True)],
            }

        items, error = STATE.get_news(force=force)
        grouped: dict[str, list] = {}
        for it in items:
            grouped.setdefault(it.date or "未知日期", []).append(
                {"id": it.news_id, "title": it.title, "time": it.published, "url": it.url}
            )
        dates = [
            {"date": d, "items": grouped[d]}
            for d in sorted(grouped, reverse=True)
        ]
        return {"demo": False, "source": "easy", "dates": dates, "error": error}

    def api_generate(self, body: dict) -> dict:
        ids = [str(x) for x in (body.get("ids") or [])][:10]
        demo = bool(body.get("demo"))
        mode = body.get("mode") if body.get("mode") in ("llm", "local") else "llm"
        source = body.get("source") if body.get("source") in ("easy", "rss") else "easy"
        if mode == "llm" and not demo:
            try:
                has_key = bool(resolve_config(STATE.settings).api_key)
            except llm.LLMError as exc:
                raise ValueError(str(exc)) from exc
            if not has_key:
                raise ValueError("没有配置 API key：去「设置」填写，或把模式改成「只出原文摘录」")
        if not demo and not ids:
            raise ValueError("请先选择至少一篇新闻")
        job = STATE.new_job()
        threading.Thread(
            target=run_job, args=(job, ids, demo, mode, source), daemon=True
        ).start()
        return {"job": {"id": job["id"]}}

    def api_save_settings(self, body: dict) -> dict:
        settings = dict(STATE.settings)
        for key in ("provider", "model", "api_key", "base_url"):
            if key in body:
                settings[key] = str(body.get(key) or "").strip()
        if "base_url" in body and settings["base_url"]:
            if not settings["base_url"].startswith(("http://", "https://")):
                raise ValueError("接口地址要以 http:// 或 https:// 开头（DeepSeek 官方留空即可）")
        if "api_key" in body and settings["api_key"]:
            cleaned = llm.clean_key(settings["api_key"])
            if not cleaned:
                raise ValueError(
                    "这个 key 看起来不像真的（太短、带空格，或误把文件名填进来了）。"
                    "DeepSeek 的 key 形如 sk-xxxxxxxxxxxx。"
                )
            settings["api_key"] = cleaned
        settings["remember"] = bool(body.get("remember", settings.get("remember")))
        try:
            resolve_config(settings)  # 校验 provider 合法
        except llm.LLMError as exc:
            raise ValueError(str(exc)) from exc
        STATE.settings = settings
        if settings["remember"]:
            save_settings(settings)
        else:
            # 不记住 key：把磁盘上的旧 key 清掉，避免「以为没存其实存了」
            save_settings({**settings, "api_key": ""})
        cfg = resolve_config(settings)
        return {
            "ok": True,
            "provider": cfg.provider,
            "model": cfg.model,
            "has_key": bool(cfg.api_key),
            "remember": settings["remember"],
        }


def _port_in_use(host: str, port: int) -> bool:
    """Windows 下 allow_reuse_address 会让两个进程绑同一个端口，所以先探一下再决定。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex((host, port)) == 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jp-news-web", description="jp-news 本地网页版")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--no-open", action="store_true", help="启动后不自动打开浏览器")
    args = parser.parse_args(argv)

    if not (WEB_DIR / "index.html").exists():
        print(f"缺少前端文件：{WEB_DIR / 'index.html'}", file=sys.stderr)
        return 2

    for port in range(args.port, args.port + 10):
        if _port_in_use(args.host, port):
            continue
        try:
            httpd = ThreadingHTTPServer((args.host, port), Handler)
            break
        except OSError:
            continue
    else:
        print(f"端口 {args.port}–{args.port + 9} 都被占用，换一个 --port", file=sys.stderr)
        return 2

    url = f"http://{args.host}:{port}/"
    print(f"jp-news 网页版已启动：{url}")
    print("按 Ctrl+C 停止。")
    if not args.no_open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
