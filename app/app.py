"""应用装配层：把设置、任务、内核、引擎、界面更新串起来，并对外提供状态快照。"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

from .engine import EngineManager
from .errors import LauncherError
from .events import EventBus, JobManager
from .kernel import KernelManager
from .settings import Settings
from .telemetry import Telemetry
from .uiupdate import UIUpdateManager
from .util import (DATA_DIR, LOGS_DIR, RUNTIME_FILE, ROOT, STAGING_DIR, current_launcher_info, ensure_dirs,
                   read_json, rmtree_force, write_json)

DETACHED_PROCESS = 0x00000008 if os.name == "nt" else 0
CREATE_NEW_PROCESS_GROUP = 0x00000200 if os.name == "nt" else 0


class App:
    def __init__(self):
        ensure_dirs()
        self._cleanup_staging()
        self.settings = Settings()
        self.bus = EventBus()
        self.jobs = JobManager(self.bus)
        self.kernel = KernelManager(self.settings)
        self.engine = EngineManager(self.settings, self.kernel)
        self.telemetry = Telemetry()
        self.uiupdate = UIUpdateManager(self.settings)
        self.kernel_check: dict | None = None
        self.ui_check: dict | None = None
        self.started_at = time.time()
        self.server = None
        self.port: int | None = None
        self._restarting = False
        self.attached = False
        self.engine.on_change = self._engine_event

    @staticmethod
    def _cleanup_staging() -> None:
        """启动时清理上次异常退出残留的临时解压/搬迁目录。"""
        try:
            for entry in STAGING_DIR.iterdir():
                rmtree_force(entry)
        except Exception:
            pass

    # ------------------------------------------------------------ 事件与状态

    def _engine_event(self, kind: str, payload) -> None:
        if kind == "log":
            self.bus.publish({"type": "log", "entry": payload})
        elif kind == "engine":
            self.write_runtime()
            self.publish_state()

    def publish_state(self) -> None:
        try:
            self.bus.publish({"type": "state", "state": self.snapshot()})
        except Exception:
            pass

    def write_runtime(self) -> None:
        if not self.port:
            return
        try:
            eng = self.engine.snapshot()
            write_json(RUNTIME_FILE, {
                "pid": os.getpid(), "port": self.port, "started_at": self.started_at,
                "attached": bool(self.attached),
                "engine_pid": eng.get("pid") if eng.get("pid") and not eng.get("external") else None,
                "engine_port": eng.get("port"),
            })
        except Exception:
            pass

    def snapshot(self) -> dict:
        info = current_launcher_info()
        doctor = None
        try:
            if self.kernel._doctor_cache and time.time() - self.kernel._doctor_cache[0] < 300:
                doctor = self.kernel._doctor_cache[1]
        except Exception:
            pass
        active = self.jobs.active()
        return {
            "app": {"name": info["name"], "version": info["version"], "pid": os.getpid(),
                    "port": self.port, "started_at": self.started_at},
            "engine": self.engine.snapshot(),
            "kernel": self.kernel.state(),
            "ui": self.uiupdate.current(),
            "models": self.kernel.scan_models(),
            "settings": self.settings.public(),
            "updates": {"kernel": self.kernel_check, "ui": self.ui_check},
            "active_job": active.to_dict(with_logs=False) if active else None,
            "recent_jobs": self.jobs.recent(),
            "doctor": doctor,
        }

    # ------------------------------------------------------------ 检查更新

    def check_kernel(self) -> dict:
        self.kernel_check = self.kernel.check_update()
        self.publish_state()
        return self.kernel_check

    def check_ui(self) -> dict:
        self.ui_check = self.uiupdate.check_update()
        self.publish_state()
        return self.ui_check

    # ------------------------------------------------------------ 模型选择与引擎启停

    def scan_models(self) -> dict:
        return self.kernel.scan_models()

    def select_model(self, name: str) -> dict:
        """记住下拉框所选模型（只记录选择，真正写入配置发生在启动/重启引擎时）。"""
        scan = self.kernel.select_model(name)
        self.publish_state()
        return scan

    def select_context(self, name: str, max_context) -> dict:
        """记住所选模型的上下文长度（只记录选择，启动/重启引擎时写入配置）。"""
        scan = self.kernel.select_context(name, max_context)
        self.publish_state()
        return scan

    def telemetry_sample(self) -> dict:
        """本机资源占用采样（GPU / 显存 / 功耗 / 内存 / 引擎进程）。"""
        try:
            eng = self.engine.snapshot()
        except Exception:
            eng = {}
        pid = eng.get("pid")
        running = bool(eng.get("running")) and bool(pid)
        return self.telemetry.sample(int(pid) if running else None, running=running)

    def start_engine(self, model: str | None = None, max_context=None) -> dict:
        """按所选模型与上下文长度启动引擎：先记住选择并写入配置，再拉起 Basalt 服务。"""
        model = (model or "").strip()
        if model:
            self.kernel.select_model(model)
            self.kernel.write_config_for_model(model, max_context)
        elif max_context is not None:
            # 未带模型时按当前所选模型写入上下文长度
            selected = self.kernel.scan_models().get("selected") or ""
            if selected:
                self.kernel.write_config_for_model(selected, max_context)
        eng = self.engine.start()
        self.publish_state()
        return eng

    def restart_engine(self, model: str | None = None, max_context=None) -> dict:
        """重启引擎；带 model 时先停止、写入所选模型与上下文长度，再重新启动。"""
        model = (model or "").strip()
        if not model and max_context is None:
            eng = self.engine.restart()
            self.publish_state()
            return eng
        snap = self.engine.snapshot()
        if snap.get("external"):
            raise LauncherError("该服务由外部进程启动，启动器无法重启它", "EXTERNAL")
        if snap.get("running"):
            try:
                self.engine.stop()
            except LauncherError:
                pass
        if model:
            self.kernel.select_model(model)
            self.kernel.write_config_for_model(model, max_context)
        elif max_context is not None:
            selected = self.kernel.scan_models().get("selected") or ""
            if selected:
                self.kernel.write_config_for_model(selected, max_context)
        time.sleep(0.3)
        eng = self.engine.start()
        self.publish_state()
        return eng

    # ------------------------------------------------------------ 后台任务

    def _ensure_no_job(self) -> None:
        active = self.jobs.active()
        if active is not None:
            raise LauncherError(f"已有任务正在运行：{active.title}", "BUSY")

    def start_kernel_update(self):
        self._ensure_no_job()
        if self.engine.snapshot().get("running"):
            raise LauncherError("请先停止引擎，再更新内核", "ENGINE_RUNNING")
        latest = (self.kernel_check or {}).get("latest") or ""
        title = f"更新 Basalt 内核{f' → v{latest}' if latest else ''}"

        def done(job):
            self.kernel_check = None
            try:
                self.check_kernel()
            except Exception:
                self.publish_state()

        def failed(job):
            self.publish_state()

        return self.jobs.start("kernel_update", title, self.kernel.apply_update, on_done=done, on_error=failed)

    def start_ui_update(self):
        self._ensure_no_job()
        latest = (self.ui_check or {}).get("latest") or ""
        title = f"更新启动器界面{f' → v{latest}' if latest else ''}"

        def done(job):
            self.ui_check = None
            try:
                self.check_ui()
            except Exception:
                self.publish_state()

        def failed(job):
            self.publish_state()

        return self.jobs.start("ui_update", title, self.uiupdate.apply_update, on_done=done, on_error=failed)

    def start_sync(self):
        self._ensure_no_job()
        if self.engine.snapshot().get("running") and not self.engine.snapshot().get("external"):
            raise LauncherError("请先停止引擎，再同步 Python 依赖", "ENGINE_RUNNING")

        def done(job):
            self.publish_state()

        return self.jobs.start("deps_sync", "同步 Python 依赖（uv sync）", self.kernel.sync_env,
                               on_done=done, on_error=done)

    def rollback_kernel(self) -> dict:
        self._ensure_no_job()
        self.engine.stop_if_running()
        result = self.kernel.rollback()
        self.kernel_check = None
        self.publish_state()
        return result

    # ------------------------------------------------------------ 引擎接管与重启

    def try_adopt_engine(self, prev_runtime: dict | None) -> None:
        """重启启动器后接管仍在运行的引擎进程。"""
        rt = prev_runtime or {}
        pid = rt.get("engine_pid")
        eport = rt.get("engine_port")
        if not pid or not eport:
            return
        if not self.engine.adopt(int(pid), int(eport)):
            return

    def restart(self) -> None:
        if self._restarting:
            return
        self._restarting = True
        threading.Thread(target=self._restart_worker, name="restart", daemon=True).start()

    def _restart_worker(self) -> None:
        time.sleep(0.35)  # 等 HTTP 响应先写回前端
        port = self.port
        try:
            self.engine.on_change = None  # 保留引擎继续运行，由新进程接管
            self.write_runtime()
            if self.server is not None:
                self.server.shutdown()
                self.server.server_close()
        except Exception:
            pass
        script = ROOT / "launcher.py"
        try:
            subprocess.Popen(
                [sys.executable, str(script), "--restart", "--port", str(port or 0)],
                cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                close_fds=True, creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
            )
        except Exception:
            pass
        time.sleep(0.2)
        os._exit(0)

    # ------------------------------------------------------------ 生命周期

    def shutdown(self) -> None:
        try:
            self.engine.shutdown()
        except Exception:
            pass
        try:
            if self.server is not None:
                self.server.shutdown()
                self.server.server_close()
                self.server = None
        except Exception:
            pass
        try:
            rt = read_json(RUNTIME_FILE, {}) or {}
            if rt.get("pid") == os.getpid():
                RUNTIME_FILE.unlink(missing_ok=True)
        except Exception:
            pass

    # ------------------------------------------------------------ 其他动作

    def open_console(self) -> str:
        eng = self.engine.snapshot()
        url = eng.get("url") or "http://127.0.0.1:8080"
        _open_url(url)
        return url

    def open_folder(self, target: str) -> str:
        mapping = {
            "root": ROOT,
            "kernel": self.settings.kernel_dir,
            "models": self.settings.models_dir,
            "data": DATA_DIR,
            "logs": LOGS_DIR,
            "config": self.settings.config_path.parent,
        }
        path = mapping.get(target, ROOT)
        if not path.exists():
            if target == "models":
                path.mkdir(parents=True, exist_ok=True)
            elif target == "kernel":
                raise LauncherError("内核目录不存在", "KERNEL_MISSING")
            else:
                path = ROOT
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(path)])
        return str(path)

    def open_config(self) -> str:
        path = self.settings.config_path
        if not path.exists():
            raise LauncherError("配置文件不存在，请先新建配置", "CONFIG_MISSING")
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(path)])
        return str(path)


def _open_url(url: str) -> None:
    import webbrowser

    if os.name == "nt":
        try:
            os.startfile(url)  # type: ignore[attr-defined]
            return
        except Exception:
            pass
    webbrowser.open(url)
