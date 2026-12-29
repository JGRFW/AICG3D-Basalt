"""上下文占用与读取占比：从 Basalt 内核的 /slots 与 /metrics 读取实时数据。

内核控制台的两组指标：
- 上下文占用：槽位当前持有的上下文 token（ctx_used）÷ 上下文上限（n_ctx）
- 读取占比：提示词的未命中缓存部分（prompt_tokens - reused）÷ prompt_tokens；
  正在 prefill 时额外给出 prefill_done ÷ prompt_tokens 的读取进度。
"""
from __future__ import annotations

import json
import urllib.request

from .net import build_local_opener


def _int(v, default: int = 0) -> int:
    try:
        if isinstance(v, bool):
            return default
        if v is None:
            return default
        return int(v)
    except (TypeError, ValueError):
        return default


def _pct(part: float, whole: float):
    if not whole or whole <= 0:
        return None
    return round(max(0.0, min(100.0, part / whole * 100.0)), 1)


def summarize(slots, metrics: dict | None = None, fallback_context=None) -> dict:
    """把内核 /slots（列表）与 /metrics（字典）归纳成界面可直接展示的一组数字。"""
    slots = [s for s in (slots or []) if isinstance(s, dict)]
    if not slots:
        return {"available": False, "reason": "no_slots"}
    metrics = metrics if isinstance(metrics, dict) else {}

    active = [s for s in slots if s.get("is_processing") or s.get("state") in ("prefill", "decoding")]
    pick = active[0] if active else max(slots, key=lambda s: _int(s.get("ctx_used")))
    engine = metrics.get("engine") if isinstance(metrics.get("engine"), dict) else {}
    n_ctx = _int(pick.get("n_ctx")) or _int(engine.get("max_context")) or _int(fallback_context)
    used = max(0, _int(pick.get("ctx_used")))
    state = str(pick.get("state") or ("decoding" if pick.get("is_processing") else "idle"))

    prompt = max(0, _int(pick.get("prompt_tokens")))
    reused_raw = pick.get("reused")
    prefill_done = max(0, _int(pick.get("prefill_done")))
    output = max(0, _int(pick.get("generated")))
    req_source = "current"

    if prompt <= 0:
        reqs = metrics.get("requests") if isinstance(metrics.get("requests"), list) else []
        last = next((r for r in reqs if isinstance(r, dict) and r.get("slot") == pick.get("id")), None)
        if last is None:
            last = next((r for r in reqs if isinstance(r, dict)), None)
        if last:
            prompt = max(0, _int(last.get("prompt_tokens")))
            reused_raw = last.get("reused")
            output = max(0, _int(last.get("output_tokens")))
            prefill_done = prompt
            req_source = "last"

    reused = None
    if reused_raw is not None and prompt > 0:
        reused = max(0, min(_int(reused_raw), prompt))
    cached = reused or 0
    read = max(0, prompt - cached)

    prefill_pct = None
    if state == "prefill" and prompt > 0:
        prefill_pct = _pct(min(prefill_done, prompt), prompt)

    totals = metrics.get("totals") if isinstance(metrics.get("totals"), dict) else {}
    return {
        "available": True,
        "reason": "",
        "slot": _int(pick.get("id")),
        "slots": len(slots),
        "n_ctx": n_ctx,
        "used": used,
        "free": max(0, n_ctx - used) if n_ctx > 0 else None,
        "pct": _pct(used, n_ctx),
        "state": state,
        "processing": bool(pick.get("is_processing")),
        "prefill": {"done": prefill_done if state == "prefill" else 0, "total": prompt, "pct": prefill_pct},
        "request": {
            "source": req_source,
            "prompt": prompt,
            "cached": cached,
            "read": read,
            "output": output,
            "read_pct": _pct(read, prompt),
            "cached_pct": _pct(cached, prompt),
        },
        "requests_total": _int(totals.get("requests")) if totals else None,
    }


def probe_context(port: int, timeout: float = 0.7, opener=None, fallback_context=None) -> dict:
    """探测本机 Basalt 内核；引擎未启动/不可达时返回 available=False，不抛异常。"""
    if not port:
        return {"available": False, "reason": "no_port"}
    opener = opener or build_local_opener()
    base = f"http://127.0.0.1:{int(port)}"

    def fetch(path: str):
        req = urllib.request.Request(base + path, headers={"Accept": "application/json"})
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(600000)
        return json.loads(raw.decode("utf-8", "replace"))

    try:
        slots = fetch("/slots")
    except Exception:  # noqa: BLE001
        return {"available": False, "reason": "unreachable"}
    if not isinstance(slots, list):
        slots = []
    if not slots:
        return {"available": False, "reason": "no_slots"}
    metrics: dict = {}
    try:
        got = fetch("/metrics")
        if isinstance(got, dict):
            metrics = got
    except Exception:  # noqa: BLE001
        metrics = {}
    return summarize(slots, metrics, fallback_context=fallback_context)