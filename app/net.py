"""HTTP 访问与下载（urllib，纯标准库）。"""
from __future__ import annotations

import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .util import current_launcher_info

USER_AGENT = f"AICG3D-Basalt-Launcher/{current_launcher_info()['version']}"


class NetError(Exception):
    """统一的网络错误，message 可直接展示给用户。"""

    def __init__(self, message: str, code: str = "NET_ERROR", status: int = 0):
        super().__init__(message)
        self.code = code
        self.status = status


class HttpStatusError(NetError):
    def __init__(self, message: str, status: int, body: str = ""):
        super().__init__(message, code=f"HTTP_{status}", status=status)
        self.body = body


def _opener():
    # 信任系统代理环境（urllib 默认行为）
    return urllib.request.build_opener()


def _friendly_reason(exc: Exception) -> str:
    reason = getattr(exc, "reason", exc)
    text = str(reason)
    low = text.lower()
    if isinstance(reason, socket.timeout) or "timed out" in low:
        return "请求超时，请检查网络或配置 GitHub 加速前缀"
    if "getaddrinfo" in low or "name or service not known" in low or "nodename" in low:
        return "无法解析域名，请检查网络连接"
    if "refused" in low:
        return "连接被拒绝"
    if "ssl" in low or "certificate" in low:
        return f"TLS 校验失败：{text}"
    return f"网络请求失败：{text}"


def _headers(token: str | None = None, accept: str | None = None) -> dict:
    h = {"User-Agent": USER_AGENT, "Accept": accept or "application/json"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def get_json(url: str, token: str | None = None, timeout: float = 15.0):
    req = urllib.request.Request(url, headers=_headers(token, "application/vnd.github+json"))
    try:
        with _opener().open(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")[:500]
        except Exception:
            pass
        _raise_http(exc, body, url)
    except NetError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise NetError(_friendly_reason(exc)) from exc
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001
        raise NetError("服务器返回的不是有效 JSON", "BAD_JSON") from exc


def _raise_http(exc: urllib.error.HTTPError, body: str, url: str):
    status = exc.code
    msg = ""
    try:
        data = json.loads(body)
        msg = data.get("message", "") or ""
    except Exception:
        pass
    if status == 404:
        raise HttpStatusError("仓库或资源不存在（404）", 404, body) from exc
    if status in (403, 429):
        low = msg.lower()
        if "rate limit" in low or exc.headers.get("x-ratelimit-remaining") == "0":
            raise HttpStatusError("GitHub API 访问频率受限，请稍后再试，或在设置中填写 GitHub Token", status, body) from exc
        raise HttpStatusError(f"访问被拒绝（{status}）：{msg or '权限不足'}", status, body) from exc
    raise HttpStatusError(f"服务器返回 {status}：{msg or exc.reason}", status, body) from exc


def head_final_url(url: str, timeout: float = 15.0) -> str:
    """跟随重定向拿最终 URL（用于 releases/latest -> /releases/tag/vX）。"""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="HEAD")
    try:
        with _opener().open(req, timeout=timeout) as resp:
            return resp.geturl()
    except urllib.error.HTTPError as exc:
        if 300 <= exc.code < 400:
            return exc.headers.get("Location", url)
        raise HttpStatusError(f"HTTP {exc.code}", exc.code) from exc
    except Exception as exc:  # noqa: BLE001
        raise NetError(_friendly_reason(exc)) from exc


def apply_proxy(url: str, proxy_prefix: str) -> str:
    """给 GitHub 下载链接套加速前缀（API 请求不加）。"""
    prefix = (proxy_prefix or "").strip()
    if not prefix:
        return url
    if "api.github.com" in url or "raw.githubusercontent.com" in url:
        return url
    if url.startswith(prefix):
        return url
    return prefix.rstrip("/") + "/" + url


def build_local_opener():
    """访问 127.0.0.1 时绕过系统代理。"""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def download(url: str, dest: Path, *, progress=None, cancel=None, token: str | None = None,
             timeout: float = 30.0) -> tuple[int, str]:
    """流式下载到 dest（先写 .part，完成后原子替换）。返回 (字节数, sha256)。"""
    import hashlib

    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*",
                                               **({"Authorization": f"Bearer {token}"} if token else {})})
    h = hashlib.sha256()
    done = 0
    try:
        with _opener().open(req, timeout=timeout) as resp, open(part, "wb") as f:
            total = int(resp.headers.get("Content-Length") or 0)
            t0 = time.time()
            last = 0.0
            while True:
                if cancel is not None and cancel.is_set():
                    raise NetError("下载已取消", "CANCELLED")
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                done += len(chunk)
                now = time.time()
                if progress and (now - last >= 0.15 or done == total):
                    last = now
                    speed = done / max(now - t0, 1e-6)
                    progress(done, total, speed)
    except NetError:
        _unlink(part)
        raise
    except urllib.error.HTTPError as exc:
        _unlink(part)
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        _raise_http(exc, body, url)
    except Exception as exc:  # noqa: BLE001
        _unlink(part)
        raise NetError(_friendly_reason(exc)) from exc
    os.replace(part, dest)
    return done, h.hexdigest()


def _unlink(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except Exception:
        pass


def quote_path(text: str) -> str:
    return urllib.parse.quote(text, safe="/:@!$&'()*+,;=-._~")
