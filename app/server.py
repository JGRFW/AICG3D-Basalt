"""本地 HTTP 服务：静态界面 + JSON API + SSE 事件流（仅监听 127.0.0.1）。"""
from __future__ import annotations

import json
import mimetypes
import os
import queue
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .errors import LauncherError
from .util import UI_DIR, current_launcher_info


class LauncherServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, handler, app):
        super().__init__(addr, handler)
        self.app = app


class LauncherHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AICG3D-Basalt"
    app = None  # 由 App.start_server 注入具体实例

    # ------------------------------------------------------------ 基础

    def log_message(self, fmt, *args):  # 静默访问日志
        return

    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store, max-age=0")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            self.close_connection = True

    def _json(self, obj, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _fail(self, exc: Exception) -> None:
        if isinstance(exc, LauncherError):
            self._json({"ok": False, "error": str(exc), "code": exc.code})
        else:
            import traceback

            traceback.print_exc()
            self._json({"ok": False, "error": f"内部错误：{exc}", "code": "INTERNAL"})

    # ------------------------------------------------------------ GET

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path or "/"
            query = urllib.parse.parse_qs(parsed.query)
            app = self.app
            if path == "/api/ping":
                info = current_launcher_info()
                self._json({"ok": True, "name": info["name"], "version": info["version"],
                            "pid": os.getpid(), "port": app.port, "attached": app.attached})
                return
            if path == "/api/state":
                self._json({"ok": True, **app.snapshot()})
                return
            if path == "/api/logs":
                try:
                    after = int((query.get("after") or ["0"])[0])
                except ValueError:
                    after = 0
                self._json({"ok": True, **app.engine.logs_after(after)})
                return
            if path == "/api/events":
                self._sse()
                return
            if path == "/api/models":
                self._json({"ok": True, "models": app.kernel.scan_models()})
                return
            if path == "/api/models/library":
                refresh = str((query.get("refresh") or ["0"])[0]).lower() in ("1", "true", "yes")
                self._json({"ok": True, "library": app.model_library(refresh)})
                return
            if path == "/api/agents/status":
                self._json({"ok": True, "agents": app.agents_status(force=True)})
                return
            if path == "/api/telemetry":
                self._json({"ok": True, "telemetry": app.telemetry_sample()})
                return
            if path == "/api/job":
                jid = (query.get("id") or [""])[0]
                job = app.jobs.get(jid)
                if not job:
                    self._json({"ok": False, "error": "任务不存在或已过期", "code": "NO_JOB"})
                    return
                self._json({"ok": True, "job": job.to_dict()})
                return
            if path.startswith("/api/"):
                self._json({"ok": False, "error": "未知接口", "code": "NOT_FOUND"}, 404)
                return
            self._static(path)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception as exc:  # noqa: BLE001
            self._fail(exc)

    def _static(self, path: str) -> None:
        rel = urllib.parse.unquote(path.lstrip("/")) or "index.html"
        if rel == "favicon.ico":
            rel = "favicon.svg"
        base = UI_DIR.resolve()
        target = (base / rel).resolve()
        try:
            target.relative_to(base)
        except ValueError:
            self._send(403, b"Forbidden", "text/plain; charset=utf-8")
            return
        if not target.is_file():
            self._send(404, b"Not Found", "text/plain; charset=utf-8")
            return
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "image/svg+xml", "application/json"):
            ctype += "; charset=utf-8"
        try:
            data = target.read_bytes()
        except Exception:
            self._send(404, b"Not Found", "text/plain; charset=utf-8")
            return
        self._send(200, data, ctype)

    def _sse(self) -> None:
        app = self.app
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        q = app.bus.subscribe()
        try:
            self._sse_write({"type": "state", "state": app.snapshot()})
            while True:
                try:
                    event = q.get(timeout=12)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                self._sse_write(event)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError, ValueError):
            pass
        finally:
            app.bus.unsubscribe(q)

    def _sse_write(self, event: dict) -> None:
        data = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
        self.wfile.flush()

    # ------------------------------------------------------------ POST

    def do_POST(self):
        app = self.app
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path or "/"
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length > 2 * 1024 * 1024:
                self._json({"ok": False, "error": "请求体过大", "code": "TOO_LARGE"}, 413)
                return
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
                if not isinstance(body, dict):
                    body = {}
            except Exception:
                body = {}

            if path == "/api/engine/start":
                eng = app.start_engine(body.get("model"), body.get("max_context"),
                                       body.get("gpu"), body.get("gpu_mode"), body.get("gpu_share"),
                                       body.get("perf"))
                self._json({"ok": True, "engine": eng})
            elif path == "/api/engine/stop":
                eng = app.engine.stop()
                app.publish_state()
                self._json({"ok": True, "engine": eng})
            elif path == "/api/engine/restart":
                eng = app.restart_engine(body.get("model"), body.get("max_context"),
                                         body.get("gpu"), body.get("gpu_mode"), body.get("gpu_share"),
                                         body.get("perf"))
                self._json({"ok": True, "engine": eng})
            elif path == "/api/model/select":
                scan = app.select_model(str(body.get("name") or ""))
                self._json({"ok": True, "models": scan})
            elif path == "/api/model/context":
                scan = app.select_context(str(body.get("name") or ""), body.get("max_context"))
                self._json({"ok": True, "models": scan})
            elif path == "/api/model/gpu":
                scan = app.select_gpu(str(body.get("name") or ""), body.get("gpu"),
                                      body.get("gpu_mode"), body.get("gpu_share"))
                self._json({"ok": True, "models": scan})
            elif path == "/api/model/perf":
                scan = app.select_perf(str(body.get("name") or ""), body.get("profile"),
                                       body.get("kv"), body.get("ple_io"), body.get("spec"),
                                       body.get("drafter"), body.get("max_running"),
                                       body.get("conv_cache_mib"))
                self._json({"ok": True, "models": scan})
            elif path == "/api/engine/open-browser":
                self._json({"ok": True, "url": app.open_browser()})
            elif path == "/api/models/download":
                entry_id = str(body.get("entry") or body.get("id") or "")
                job = app.start_model_download(entry_id)
                self._json({"ok": True, "job": job.to_dict()})
            elif path == "/api/agents/pair":
                res = app.pair_agent(str(body.get("agent") or ""))
                self._json({"ok": True, **res})
            elif path == "/api/engine/doctor":
                doc = app.kernel.doctor(force=True)
                app.publish_state()
                self._json({"ok": True, "doctor": doc})
            elif path == "/api/kernel/check-update":
                self._json({"ok": True, "result": app.check_kernel()})
            elif path == "/api/kernel/update":
                job = app.start_kernel_update()
                self._json({"ok": True, "job": job.to_dict()})
            elif path == "/api/kernel/rollback":
                self._json({"ok": True, "result": app.rollback_kernel()})
            elif path == "/api/deps/sync":
                job = app.start_sync()
                self._json({"ok": True, "job": job.to_dict()})
            elif path == "/api/ui/check-update":
                self._json({"ok": True, "result": app.check_ui()})
            elif path == "/api/ui/update":
                job = app.start_ui_update()
                self._json({"ok": True, "job": job.to_dict()})
            elif path == "/api/job/cancel":
                jid = str(body.get("id") or "")
                job = app.jobs.get(jid)
                ok = bool(job and job.cancel())
                self._json({"ok": True, "cancelled": ok})
            elif path == "/api/settings":
                before = dict(app.settings.public())
                pub = app.settings.update(body)
                if any(before.get(k) != pub.get(k) for k in ("ui_repo", "kernel_repo", "github_proxy", "kernel_dir",
                                                               "models_dir", "config_path", "uv_path", "has_token")):
                    app.kernel_check = None
                    app.ui_check = None
                    app.kernel.invalidate()
                app.publish_state()
                self._json({"ok": True, "settings": pub})
            elif path == "/api/config/init":
                result = app.kernel.init_config(overwrite=bool(body.get("overwrite")))
                app.publish_state()
                self._json({"ok": True, "result": result})
            elif path == "/api/open-url":
                url = str(body.get("url") or "")
                hub = str(app.modellib.hub_base() or "").rstrip("/") + "/"
                allowed = ("https://github.com/", "https://huggingface.co/", "https://hf-mirror.com/", hub,
                           "https://basaltllm.com", "https://docs.astral.sh/", "https://www.python.org/",
                           "https://discord.gg/")
                if not url.startswith(allowed):
                    raise LauncherError("只允许打开信任的 https 链接", "BAD_URL")
                from .app import _open_url

                _open_url(url)
                self._json({"ok": True})
            elif path == "/api/config/open":
                self._json({"ok": True, "path": app.open_config()})
            elif path == "/api/open-folder":
                target = str(body.get("target") or "root")
                self._json({"ok": True, "path": app.open_folder(target)})
            elif path == "/api/app/restart":
                self._json({"ok": True, "restarting": True})
                try:
                    self.wfile.flush()
                except Exception:
                    pass
                app.restart()
            else:
                self._json({"ok": False, "error": "未知接口", "code": "NOT_FOUND"}, 404)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception as exc:  # noqa: BLE001
            self._fail(exc)

    # 兼容部分浏览器/工具发出的 OPTIONS
    def do_OPTIONS(self):
        self._send(204, b"", "text/plain")


def make_server(app, port: int = 0) -> LauncherServer:
    handler = type("BoundLauncherHandler", (LauncherHandler,), {"app": app})
    return LauncherServer(("127.0.0.1", int(port)), handler, app)


def start_server_thread(app, port: int = 0) -> tuple[LauncherServer, int]:
    srv = make_server(app, port)
    app.server = srv
    app.port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True, name="http-server")
    t.start()
    return srv, app.port
