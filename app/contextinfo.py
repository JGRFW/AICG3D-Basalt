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


def _float(v):
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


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

    live = metrics.get("live") if isinstance(metrics.get("live"), dict) else {}
    live_state = str(live.get("state") or "")
    best = metrics.get("best") if isinstance(metrics.get("best"), dict) else {}
    reqs = metrics.get("requests") if isinstance(metrics.get("requests"), list) else []
    reqs = [r for r in reqs if isinstance(r, dict)]

    # 解码速度：生成中取实时 tok/s，空闲时取上次请求的 decode_tok_s，再回退到会话最佳
    decode_tok_s, decode_source = None, ""
    if state in ("decoding", "generating") or live_state == "generating":
        cand = _float(live.get("tok_s"))
        if cand is None:
            cand = _float(pick.get("tok_s"))
        if cand is not None and cand > 0:
            decode_tok_s, decode_source = round(cand, 1), "live"
    if decode_tok_s is None:
        for r in reqs:
            cand = _float(r.get("decode_tok_s"))
            if cand is not None and cand > 0:
                decode_tok_s, decode_source = round(cand, 1), "last"
                break
    if decode_tok_s is None:
        bd = best.get("decode") if isinstance(best.get("decode"), dict) else {}
        cand = _float(bd.get("tok_s"))
        if cand is not None and cand > 0:
            decode_tok_s, decode_source = round(cand, 1), "best"

    # 预填充速度：读取提示词中取内核实时均值，否则取最近一次有实际读取的请求（未命中缓存 token ÷ prompt_ms）
    prefill_tok_s, prefill_source = None, ""
    if state == "prefill" or live_state == "reading":
        cand = _float(live.get("prefill_tok_s_mean"))
        if cand is not None and cand > 0:
            prefill_tok_s, prefill_source = round(cand, 1), "live"
    if prefill_tok_s is None:
        for r in reqs:
            pm = _float(r.get("prompt_ms"))
            if pm is None or pm <= 0:
                continue
            read_tokens = max(0, _int(r.get("prompt_tokens")) - max(0, _int(r.get("reused"))))
            if read_tokens <= 0:
                continue
            rate = read_tokens / (pm / 1000.0)
            if rate > 0:
                prefill_tok_s, prefill_source = round(rate, 1), "last"
                break
    if prefill_tok_s is None:
        bp = best.get("prefill") if isinstance(best.get("prefill"), dict) else {}
        cand = _float(bp.get("tok_s"))
        if cand is not None and cand > 0:
            prefill_tok_s, prefill_source = round(cand, 1), "best"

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
        "speed": {
            "decode_tok_s": decode_tok_s,
            "decode_source": decode_source,
            "prefill_tok_s": prefill_tok_s,
            "prefill_source": prefill_source,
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