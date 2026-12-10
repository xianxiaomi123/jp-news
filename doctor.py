"""环境体检：先把「抓不到新闻」的原因定位清楚，再谈抓新闻。

依次检查：Python 版本 → DNS 解析 → TCP 443 → HTTPS 拿到列表 → 解析出条目
→ API key → 输出目录可写。任何一步失败，都会给出下一步该做什么。

    python main.py --check
    python doctor.py --api        # 额外用最小请求验证 key 是否可用
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import collector  # noqa: E402
import llm  # noqa: E402

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass

HOST = "www3.nhk.or.jp"
# 这些 IP 段不是 NHK，出现即说明 DNS 被改写（常见于无外网/受限网络）
SUSPICIOUS = ("31.13.", "108.160.", "199.59.", "157.240.", "185.60.", "66.220.", "69.63.")


def check_python() -> dict:
    ok = sys.version_info >= (3, 11)
    return {
        "id": "python",
        "label": "Python 版本",
        "ok": ok,
        "detail": f"{sys.version.split()[0]}（需要 3.11+）",
        "hint": "" if ok else "升级到 Python 3.11 或更新版本：tomllib 是 3.11 起自带的",
    }


def check_dns(host: str = HOST) -> dict:
    started = time.time()
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        ips = sorted({i[4][0] for i in infos})
    except socket.gaierror as exc:
        return {
            "id": "dns",
            "label": "DNS 解析",
            "ok": False,
            "detail": f"{host} 解析失败：{exc}",
            "hint": "检查网络连接；公司/学校网络可能需要代理",
        }
    suspicious = [ip for ip in ips if ip.startswith(SUSPICIOUS)]
    return {
        "id": "dns",
        "label": "DNS 解析",
        "ok": not suspicious,
        "detail": f"{host} → {', '.join(ips[:4])}（{int((time.time() - started) * 1000)}ms）",
        "hint": "解析到了不相关的 IP（典型 DNS 改写）：本机大概率没有真正的出网权限"
        if suspicious
        else "",
    }


def check_tcp(host: str = HOST, port: int = 443, timeout: float = 5.0) -> dict:
    started = time.time()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            pass
        return {
            "id": "tcp",
            "label": f"TCP {port}",
            "ok": True,
            "detail": f"连接成功（{int((time.time() - started) * 1000)}ms）",
            "hint": "",
        }
    except OSError as exc:
        return {
            "id": "tcp",
            "label": f"TCP {port}",
            "ok": False,
            "detail": f"连接失败：{type(exc).__name__}: {exc}",
            "hint": "防火墙/代理拦住了 443；如果公司网需要代理，先设置 HTTPS_PROXY",
        }


def check_https(url: str = collector.LIST_URL, timeout: float = 10.0) -> tuple[dict, bytes]:
    started = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": collector.USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(2_000_000)
            code = resp.status
        ms = int((time.time() - started) * 1000)
        return (
            {
                "id": "https",
                "label": "HTTPS 取列表",
                "ok": True,
                "detail": f"HTTP {code}，{len(body) / 1024:.0f} KB（{ms}ms）",
                "hint": "",
            },
            body,
        )
    except urllib.error.HTTPError as exc:
        return (
            {
                "id": "https",
                "label": "HTTPS 取列表",
                "ok": False,
                "detail": f"HTTP {exc.code}：{exc.reason}",
                "hint": "站点可能在维护，或改了地址；过一会儿再试",
            },
            b"",
        )
    except Exception as exc:  # noqa: BLE001 - 需要把各种网络异常都展示出来
        return (
            {
                "id": "https",
                "label": "HTTPS 取列表",
                "ok": False,
                "detail": f"{type(exc).__name__}: {exc}",
                "hint": "TCP 通但 TLS/HTTP 被打断，通常就是「没有真正的外网」："
                "换个网络（手机热点）或关掉公司代理再试",
            },
            b"",
        )


def check_parse(body: bytes) -> dict:
    if not body:
        return {
            "id": "parse",
            "label": "解析新闻列表",
            "ok": False,
            "detail": "没有拿到内容，跳过",
            "hint": "",
        }
    try:
        items = collector.parse_news_list(json.loads(body.decode("utf-8", errors="replace")))
    except Exception as exc:  # noqa: BLE001
        return {
            "id": "parse",
            "label": "解析新闻列表",
            "ok": False,
            "detail": f"{type(exc).__name__}: {exc}",
            "hint": "NHK 可能改了结构；把这段报错发我，改 collector.parse_news_list 即可",
        }
    dates = sorted({i.date for i in items if i.date}, reverse=True)[:2]
    return {
        "id": "parse",
        "label": "解析新闻列表",
        "ok": bool(items),
        "detail": f"{len(items)} 条新闻，最新日期：{', '.join(dates) or '—'}",
        "hint": "" if items else "列表是空的：当天可能还没更新",
    }


def check_key(check_api: bool = False) -> dict:
    try:
        cfg = llm.load_config(str(HERE / "config.toml"))
    except llm.LLMError as exc:
        return {
            "id": "key",
            "label": "API key",
            "ok": False,
            "detail": str(exc),
            "hint": "修正 config.toml 里的 provider",
        }
    if not cfg.api_key:
        return {
            "id": "key",
            "label": "API key",
            "ok": False,
            "detail": f"{cfg.provider}/{cfg.model}：未配置",
            "hint": "设置环境变量（如 DEEPSEEK_API_KEY）或在网页版「设置」里填写；"
            "没有 key 也能用 --no-llm / 演示数据",
        }
    if not check_api:
        return {
            "id": "key",
            "label": "API key",
            "ok": True,
            "detail": f"{cfg.provider}/{cfg.model}：已配置（未校验）",
            "hint": "加 --api 可以真的发一次请求校验",
        }

    started = time.time()
    headers = {"Authorization": f"Bearer {cfg.api_key}"}
    url = f"{cfg.base_url}/models"
    if cfg.provider == "anthropic":
        headers = {"x-api-key": cfg.api_key, "anthropic-version": "2023-06-01"}
        url = f"{cfg.base_url}/v1/models"
    try:
        with urllib.request.urlopen(
            urllib.request.Request(url, headers=headers), timeout=15
        ) as resp:
            resp.read(2000)
        return {
            "id": "key",
            "label": "API key 校验",
            "ok": True,
            "detail": f"{cfg.provider}/{cfg.model}：可用（{int((time.time() - started) * 1000)}ms）",
            "hint": "",
        }
    except urllib.error.HTTPError as exc:
        return {
            "id": "key",
            "label": "API key 校验",
            "ok": False,
            "detail": f"HTTP {exc.code}：{exc.read()[:200].decode('utf-8', 'replace')}",
            "hint": "401/403 多半是 key 不对；429 是额度/频率限制",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "id": "key",
            "label": "API key 校验",
            "ok": False,
            "detail": f"{type(exc).__name__}: {exc}",
            "hint": "连不上模型服务：同样检查出网/代理",
        }


def check_outdir() -> dict:
    out = HERE / "out"
    try:
        out.mkdir(parents=True, exist_ok=True)
        probe = out / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return {"id": "out", "label": "输出目录可写", "ok": True, "detail": str(out), "hint": ""}
    except OSError as exc:
        return {
            "id": "out",
            "label": "输出目录可写",
            "ok": False,
            "detail": f"{out}：{exc}",
            "hint": "把项目放到有写权限的目录，或改 --out",
        }


def run_checks(check_api: bool = False, timeout: float = 10.0) -> list[dict]:
    """返回检查结果列表；供 CLI 和网页版共用。"""
    results = [check_python(), check_dns()]
    tcp = check_tcp(timeout=min(timeout, 5.0))
    results.append(tcp)
    https, body = check_https(timeout=timeout)
    results.append(https)
    results.append(check_parse(body))
    results.append(check_key(check_api))
    results.append(check_outdir())
    return results


def verdict(results: list[dict]) -> tuple[bool, str]:
    by_id = {r["id"]: r for r in results}
    if by_id["https"]["ok"] and by_id["parse"]["ok"]:
        if by_id["key"]["ok"]:
            return True, "一切正常：可以抓真实新闻并调用模型生成报告。"
        return True, "网络正常，但还没配置 API key：可以先跑 --no-llm 出原文摘录版。"
    if not by_id["dns"]["ok"]:
        return False, (
            "DNS 被改写到不相关的地址（常见于没有真正出网的网络/代理），"
            "换网络（手机热点）或关掉代理后重试。"
        )
    if not by_id["tcp"]["ok"] and not by_id["https"]["ok"]:
        return False, (
            "连 443 端口都失败：这台机器目前没有出网，或被防火墙/代理拦住。"
            "换网络后重试。"
        )
    if by_id["tcp"]["ok"] and not by_id["https"]["ok"]:
        return False, (
            "TCP 能连、TLS/HTTP 被打断——典型的「没有真正外网」或被中间设备拦截，"
            "换网络后重试。"
        )
    return False, "连不上 NHK：先确认这台机器能否用浏览器打开 https://www3.nhk.or.jp/news/easy/"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="doctor", description="jp-news 环境体检")
    parser.add_argument("--api", action="store_true", help="额外验证 API key 是否可用")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    results = run_checks(check_api=args.api)
    ok, summary = verdict(results)

    if args.json:
        print(json.dumps({"ok": ok, "summary": summary, "checks": results}, ensure_ascii=False, indent=2))
        return 0 if ok else 1

    print("jp-news 环境体检\n" + "─" * 52)
    for item in results:
        mark = "✓" if item["ok"] else "×"
        print(f" {mark} {item['label']}：{item['detail']}")
        if not item["ok"] and item["hint"]:
            print(f"    → {item['hint']}")
    print("─" * 52)
    print(("结论：" + summary))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
