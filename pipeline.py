"""流水线核心：把「文章列表」变成「报告文件」，CLI 和 Web 服务共用。

main.py 和 webapp.py 都不应该自己拼提示词、自己写文件——否则两条路径迟早会
长出不同的行为（比如网页版忘记写 json 边车文件）。所以这里只暴露两个函数：
generate() 负责生成，save() 负责落盘。
"""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

import llm
import offline
import prompt as prompt_mod
import render
import report as report_mod
from collector import Article
from furigana import to_furigana_text

STEP_COLLECT = "采集"
STEP_PROCESS = "处理"
STEP_SAVE = "输出"


class ParseFailed(RuntimeError):
    def __init__(self, message: str, raw: str) -> None:
        super().__init__(message)
        self.raw = raw


def generate(
    articles: list[Article],
    cfg: llm.LLMConfig | None = None,
    no_llm: bool = False,
    on_event=None,
    retries: int = 1,
    prompt_builder=None,
):
    """返回 (Report, 模型名)。on_event(step, message) 用于把进度推给前端。"""
    emit = on_event or (lambda *_a, **_k: None)

    if no_llm or cfg is None:
        emit(STEP_PROCESS, "跳过模型调用，生成原文摘录版（无浓缩、无翻译）")
        return offline.build_local_report(articles), "本地摘录（未调用模型）"

    builder = prompt_builder or prompt_mod.build_user_prompt
    user_prompt = builder(articles)
    emit(STEP_PROCESS, f"调用 {cfg.provider}/{cfg.model}，输入约 {len(user_prompt)} 字")
    started = time.time()
    raw = llm.complete(cfg, prompt_mod.SYSTEM_PROMPT, user_prompt)
    emit(STEP_PROCESS, f"模型返回 {len(raw)} 字，用时 {time.time() - started:.1f}s")

    try:
        rep = report_mod.parse_model_output(raw)
    except report_mod.ParseError as exc:
        if retries <= 0:
            raise ParseFailed(f"模型输出无法解析（{exc}）", raw) from exc
        emit(STEP_PROCESS, f"格式不合规（{exc}），带上错误信息重试一次")
        repair = prompt_mod.REPAIR_PROMPT.format(error=str(exc))
        raw = llm.complete(
            cfg, prompt_mod.SYSTEM_PROMPT, user_prompt + "\n\n" + repair
        )
        try:
            rep = report_mod.parse_model_output(raw)
        except report_mod.ParseError as exc2:
            raise ParseFailed(f"重试后仍无法解析（{exc2}）", raw) from exc2

    rep.raw = raw
    return rep, cfg.model


def build_meta(articles: list[Article], model_name: str, source_label: str = "NHK Easy") -> dict:
    date = ""
    if articles:
        date = articles[0].published[:10] or ""
    return {
        "date": date or datetime.now().strftime("%Y-%m-%d"),
        "model": model_name,
        "source_label": source_label,
        "原文篇数": len(articles),
        "_sources": [(f"{source_label} · {a.title}", a.url) for a in articles],
    }


def save(
    rep,
    articles: list[Article],
    model_name: str,
    out_dir: Path,
    source_label: str = "NHK Easy",
) -> dict[str, Path]:
    """写 .html / .md / .json 三个文件，返回路径表。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d")
    ids = "-".join(a.news_id for a in articles) or "report"
    # 一条新闻一条 ID；超过两条时文件名会长到没法看，改成「日期 + 首条 + 篇数」
    if len(articles) > 2:
        stem = f"jpnews-{stamp}-{articles[0].news_id}-{len(articles)}篇"
    else:
        stem = f"jpnews-{stamp}-{ids}"
    base = out_dir / stem
    meta = build_meta(articles, model_name, source_label)

    html_path = base.with_suffix(".html")
    md_path = base.with_suffix(".md")
    json_path = base.with_suffix(".json")

    html_path.write_text(
        render.build_html(rep, meta=meta, sources=meta["_sources"]), encoding="utf-8"
    )
    md_path.write_text(
        report_mod.to_markdown(
            rep, {k: v for k, v in meta.items() if not k.startswith("_") and k != "source_label"}
        ),
        encoding="utf-8",
    )
    payload = {
        "title": rep.title,
        "date": meta["date"],
        "model": model_name,
        "source_label": source_label,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "chars": rep.chars,
        "sections": [
            {"ja": to_furigana_text(s.ja), "zh": s.zh} for s in rep.sections
        ],
        "vocab": [
            {"word": v.word, "read": v.read, "meaning": v.meaning, "example": v.example}
            for v in rep.vocab
        ],
        "sources": [{"title": t, "url": u} for t, u in meta["_sources"]],
        "files": {"html": html_path.name, "md": md_path.name},
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"html": html_path, "md": md_path, "json": json_path, "base": base, "meta": meta}


def load_sidecar(path: Path) -> dict | None:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
