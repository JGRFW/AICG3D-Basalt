"""引擎进程管理：启动 / 停止 / 健康探测 / 日志流 / 状态机。

状态：stopped | starting | loading | running | error
- starting：进程已拉起，/health 尚未响应
- loading ：/health 已响应，模型权重仍在加载（loaded=false）
- running ：/health 返回 loaded=true
- error   ：进程异常退出
"""
from __future__ import annotations

import collections
import json
import os
import subprocess
import threading
import time
import urllib.request

from .errors import LauncherError
from .net import build_local_opener
from .settings import Settings
from .util import kill_tree

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
CREATE_NEW_PROCESS_GROUP = 0x00000200 if os.name == "nt" else 0


class _AdoptedProc:
    """被接管的既有进程句柄（与 subprocess.Popen 的 poll/pid 接口兼容）。"""

    stdout = None

    def __init__(self, pid: int):
        self.pid = pid
        self._rc: int | None = None

    def poll(self):
        if self._rc is None:
            from .util import pid_alive

            if not pid_alive(self.pid):
                self._rc = 0
        return self._rc


class EngineManager:
    def __init__(self, settings: Settings, kernel):
        self.settings = settings
        self.kernel = kernel
        self.on_change = None  # 状态变化回调（由 App 注入）
        self._lock = threading.RLock()
        self.proc: subprocess.Popen | None = None
        self.state = "stopped"
        self.external = False
        self.port: int | None = None
        self.since: float | None = None
        self.last_error: str | None = None
        self._percent: float | None = None  # 模型加载进度 0-100（来自 /health 的 percent）
        self._stopping = False
        self._shutdown = False
        self._logs: collections.deque[dict] = collections.deque(maxlen=2000)
        self._seq = 0
        self._wake = threading.Event()
        self._local = build_local_opener()
        threading.Thread(target=self._monitor_loop, name="engine-monitor", daemon=True).start()

    # ------------------------------------------------------------ 日志

    def log(self, line: str, source: str = "engine") -> None:
        line = str(line).rstrip("\r\n")
        if not line:
            return
        with self._lock:
            self._seq += 1
            entry = {"seq": self._seq, "t": time.time(), "line": line, "source": source}
            self._logs.append(entry)
        if self.on_change:
            self.on_change("log", entry)

    def logs_after(self, seq: int = 0, limit: int = 800) -> dict:
        with self._lock:
            lines = [e for e in self._logs if e["seq"] > seq]
            last = self._seq
        if len(lines) > limit:
            lines = lines[-limit:]
        return {"lines": lines, "last": last}

    # ------------------------------------------------------------ 探测

    def _probe(self, port: int | None, timeout: float = 0.9) -> dict | None:
        if not port:
            return None
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{int(port)}/health")
            with self._local.open(req, timeout=timeout) as resp:
                raw = resp.read(65536)
            data = json.loads(raw.decode("utf-8", "replace"))
            return data if isinstance(data, dict) else {"loaded": False}
        except Exception:
            return None

    def _configured_port(self) -> int:
        try:
            return int(self.kernel.config_info().get("port") or 8080)
        except Exception:
            return 8080

    @staticmethod
    def _health_percent(health: dict | None) -> float | None:
        """从 /health 响应里取加载进度（0-100）。"""
        if not isinstance(health, dict):
            return None
        pct = health.get("percent")
        if isinstance(pct, bool) or not isinstance(pct, (int, float)):
            return None
        return max(0.0, min(100.0, float(pct)))

    # ------------------------------------------------------------ 快照

    def snapshot(self) -> dict:
        with self._lock:
            proc = self.proc
            pid = proc.pid if proc is not None and proc.poll() is None else None
            state = self.state
            port = self.port or self._configured_port()
            since = self.since
            err = self.last_error
            external = self.external
            loading_pct = self._percent
        if state == "running":
            percent: float | None = 100.0
        elif state == "loading":
            percent = loading_pct
        else:
            percent = None  # starting：启动服务进程阶段（尚无加载进度）；stopped / error：无
        return {
            "state": state, "pid": pid, "port": port, "url": f"http://127.0.0.1:{port}",
            "since": since, "last_error": err, "external": external,
            "running": state in ("starting", "loading", "running"),
            "percent": percent,
        }

    def _changed(self) -> None:
        if self.on_change:
            self.on_change("engine", None)

    # ------------------------------------------------------------ 接管既有进程

    def adopt(self, pid: int, port: int) -> bool:
        """重启启动器后接管仍在运行的引擎进程（按 PID 托管，可继续停止/重启）。"""
        from .util import pid_alive

        if not pid_alive(pid):
            return False
        health = self._probe(port, 1.0)
        if health is None:
            return False
        adopted = _AdoptedProc(pid)
        with self._lock:
            if self.proc is not None:
                return False
            self.proc = adopted  # type: ignore[assignment]
            self.port = int(port)
            self.state = "running" if health.get("loaded") else "loading"
            self._percent = 100.0 if health.get("loaded") else self._health_percent(health)
            self.external = False
            self.since = None
            self.last_error = None
            self.log(f"已接管仍在运行的引擎进程（PID {pid}，端口 {port}）", "launcher")
            self._wake.set()
        self._changed()
        return True

    # ------------------------------------------------------------ 启动 / 停止

    def start(self) -> dict:
        with self._lock:
            if self.proc is not None and self.proc.poll() is None:
                return self.snapshot()
            self._stopping = False
            self.last_error = None
            if not self.kernel.installed():
                raise LauncherError("尚未安装 Basalt 内核，请先安装或更新内核", "KERNEL_MISSING")
            cfg = self.kernel.config_info()
            path = self.settings.config_path
            if not cfg["exists"]:
                raise LauncherError(f"尚未创建 Basalt 配置文件：{path}", "CONFIG_MISSING")
            if cfg.get("error"):
                raise LauncherError(cfg["error"], "CONFIG_INVALID")
            venv_ok = (self.kernel.kernel_dir / ".venv" / "Scripts" / "python.exe").exists() if os.name == "nt" \
                else (self.kernel.kernel_dir / ".venv" / "bin" / "python").exists()
            if not venv_ok:
                raise LauncherError("Python 运行环境尚未初始化（缺少 .venv），需要先执行 uv sync 同步依赖", "VENV_MISSING")
            port = int(cfg["port"] or 8080)
            if self._probe(port, 0.7) is not None:
                raise LauncherError(f"端口 {port} 上已有 Basalt 服务在运行，无需重复启动", "PORT_IN_USE")
            exe = self.kernel.exe_path()
            if not exe.exists():
                bindir = self.kernel.kernel_dir / "bin"
                found = next((p for p in sorted(bindir.glob("basalt*")) if p.is_file()), None) if bindir.is_dir() else None
                if not found:
                    raise LauncherError("内核缺少 bin/basalt.exe，请重新安装内核", "KERNEL_BROKEN")
                exe = found
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            cmd = [str(exe), "serve", "--config", str(path)]
            try:
                proc = subprocess.Popen(
                    cmd, cwd=str(self.kernel.kernel_dir), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL, text=False,
                    env=env, creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
                )
            except Exception as exc:  # noqa: BLE001
                raise LauncherError(f"无法启动引擎进程：{exc}", "SPAWN_FAILED") from exc
            self.proc = proc
            self.state = "starting"
            self._percent = None
            self.external = False
            self.port = port
            self.since = time.time()
            self.log(f"启动引擎：{exe.name} serve --config {path.name}（端口 {port}）", "launcher")
            threading.Thread(target=self._pump_output, args=(proc,), name="engine-output", daemon=True).start()
            self._wake.set()
        self._changed()
        return self.snapshot()

    def _pump_output(self, proc: subprocess.Popen) -> None:
        from .util import decode_bytes

        try:
            stream = proc.stdout
            if stream is None:
                return
            for raw in stream:
                line = decode_bytes(raw).rstrip("\r\n")
                if line:
                    self.log(line, "engine")
        except Exception:
            pass

    def stop(self) -> dict:
        with self._lock:
            proc = self.proc
            if proc is None:
                raise LauncherError("引擎当前未运行", "NOT_RUNNING")
            if self.external:
                raise LauncherError("该服务由外部进程启动，启动器无法停止它", "EXTERNAL")
            self._stopping = True
            pid = proc.pid
            self.log(f"正在停止引擎（PID {pid}）…", "launcher")
        kill_tree(pid)
        deadline = time.time() + 8
        while time.time() < deadline and proc.poll() is None:
            time.sleep(0.08)
        self._finalize_exit(proc)
        return self.snapshot()

    def restart(self) -> dict:
        with self._lock:
            if self.proc is not None and self.proc.poll() is None:
                self.external = False
                self.stop()
            elif self.external:
                raise LauncherError("该服务由外部进程启动，启动器无法重启它", "EXTERNAL")
        time.sleep(0.35)
        return self.start()

    def stop_if_running(self) -> bool:
        with self._lock:
            proc = self.proc
        if proc is not None and proc.poll() is None and not self.external:
            try:
                self.stop()
            except LauncherError:
                pass
            return True
        return False

    # ------------------------------------------------------------ 状态机

    def _finalize_exit(self, proc: subprocess.Popen) -> None:
        rc = proc.poll()
        publish = False
        with self._lock:
            if self.proc is not proc:
                return
            self.proc = None
            stopping = self._stopping
            self._stopping = False
            if stopping or rc == 0:
                self.state = "stopped"
                self.last_error = None
                msg = "引擎已停止"
            else:
                self.state = "error"
                self.last_error = f"引擎进程异常退出（退出码 {rc}），请查看运行日志排查"
                msg = self.last_error
            self.external = False
            self._percent = None
            publish = True
        self.log(msg, "launcher")
        if publish:
            self._changed()

    def _monitor_loop(self) -> None:
        while not self._shutdown:
            busy_wait = False
            try:
                with self._lock:
                    proc = self.proc
                    port = self.port
                    state = self.state
                if proc is not None:
                    if proc.poll() is not None:
                        self._finalize_exit(proc)
                    else:
                        health = self._probe(port, 1.0)
                        new_state = "starting" if health is None else ("running" if health.get("loaded") else "loading")
                        changed = False
                        pct_changed = False
                        with self._lock:
                            if self.proc is proc and self.state in ("starting", "loading", "running"):
                                if self.state != new_state:
                                    self.state = new_state
                                    changed = True
                                if new_state == "loading":
                                    new_pct = self._health_percent(health)
                                    old_pct = self._percent
                                    if new_pct != old_pct and (
                                        new_pct is None or old_pct is None or abs(new_pct - old_pct) >= 0.3
                                    ):
                                        self._percent = new_pct
                                        pct_changed = True
                                    busy_wait = True
                                elif new_state == "running":
                                    if self._percent != 100.0:
                                        self._percent = 100.0
                                        pct_changed = True
                                elif new_state == "starting":
                                    busy_wait = True
                        if changed:
                            if new_state == "loading":
                                self.log("服务已响应，正在加载模型权重…", "launcher")
                            elif new_state == "running":
                                self.log("模型加载完成，服务就绪", "launcher")
                            self._changed()
                        elif pct_changed:
                            # 加载进度变化：节流推送状态，让界面进度条保持连续（约每 0.5 秒一次）
                            self._changed()
                else:
                    want = None
                    h = self._probe(self._configured_port(), 0.6)
                    if h is not None:
                        want = ("running" if h.get("loaded") else "loading", True)
                        want_pct = 100.0 if h.get("loaded") else self._health_percent(h)
                    elif state in ("stopped",):
                        want = ("stopped", False)
                        want_pct = None
                    elif state in ("loading", "running") and self.external:
                        want = ("stopped", False)
                        want_pct = None
                    else:
                        want_pct = None
                    if want is not None:
                        changed = False
                        pct_changed = False
                        with self._lock:
                            if self.proc is None:
                                if self.state != want[0] or self.external != want[1]:
                                    self.state, self.external = want[0], want[1]
                                    self.port = self._configured_port()
                                    self._percent = want_pct
                                    if want[0] == "stopped":
                                        self.since = None
                                    changed = True
                                elif want_pct is not None and self._percent != want_pct and (
                                    self._percent is None or abs(want_pct - self._percent) >= 0.3
                                ):
                                    self._percent = want_pct
                                    pct_changed = True
                        if want[0] in ("starting", "loading"):
                            busy_wait = True
                        if changed or pct_changed:
                            self._changed()
            except Exception:
                pass
            self._wake.wait(0.5 if busy_wait else 1.0)
            self._wake.clear()

    def shutdown(self) -> None:
        self._shutdown = True
        self._wake.set()
        try:
            if self.proc is not None and self.proc.poll() is None:
                self.stop_if_running()
        except Exception:
            pass
