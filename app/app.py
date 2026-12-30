"""应用装配层：把设置、任务、内核、引擎、界面更新串起来，并对外提供状态快照。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from . import agents as agents_mod
from .contextinfo import probe_context
from .engine import EngineManager
from .errors import LauncherError
from .events import EventBus, JobManager
from .kernel import KernelManager, _context_of_entry, api_alias_for
from .modellib import ModelLibrary
from .net import build_local_opener
from .settings import Settings
from .telemetry import Telemetry
from .uiupdate import UIUpdateManager
from .util import (DATA_DIR, FROZEN, LOGS_DIR, RUNTIME_FILE, ROOT, STAGING_DIR, current_launcher_info, ensure_dirs,
                   read_json, rmtree_force, write_json)

DETACHED_PROCESS = 0x00000008 if os.name == "nt" else 0
CREATE_NEW_PROCESS_GROUP = 0x00000200 if os.name == "nt" else 0
# 界面「API 接入地址」区域展示并可复制的本机 Key（内核本机默认不校验，供外部 Agent 填充）
API_ACCESS_KEY = "12345678"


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
        self.modellib = ModelLibrary(self.settings, on_changed=self._model_library_changed)
        self._agents_cache: tuple[float, dict] | None = None
        self._api_probe: dict = {"key": None, "at": 0.0, "models": []}
        self._ctx_probe: dict = {"port": None, "state": None, "at": 0.0, "data": {"available": False, "reason": "engine_stopped"}}
        self.kernel_check: dict | None = None
        self.ui_check: dict | None = None
        self.started_at = time.time()
        self.server = None
        self.port: int | None = None
        self._restarting = False
        self.attached = False
        self.engine.on_change = self._engine_event
        self._idle_stop = threading.Event()
        self._idle_seen_requests: int | None = None
        self._idle_since: float | None = None
        threading.Thread(target=self._idle_watch_loop, name="idle-watch", daemon=True).start()

    # ------------------------------------------------------------ 空闲自动卸载

    def _idle_watch_loop(self) -> None:
        """引擎连续空闲超过设定分钟数后自动停止，释放显存与内存。"""
        while not self._idle_stop.wait(5.0):
            try:
                minutes = self.settings.idle_unload_minutes
                eng = self.engine.snapshot()
                running = (bool(eng.get("running")) and str(eng.get("state") or "") == "running"
                           and not eng.get("external"))
                if minutes <= 0 or not running:
                    self._idle_since = None
                    self._idle_seen_requests = None
                    continue
                port = int(eng.get("port") or 0)
                if not port:
                    continue
                ctx = probe_context(port, timeout=0.8)
                if not ctx.get("available"):
                    continue
                total = ctx.get("requests_total")
                processing = bool(ctx.get("processing")) or str(ctx.get("state") or "") in (
                    "prefill", "decoding", "generating")
                now = time.time()
                new_request = (total is not None and self._idle_seen_requests is not None
                               and total != self._idle_seen_requests)
                if total is not None:
                    self._idle_seen_requests = total
                if processing or new_request:
                    self._idle_since = now
                    continue
                if self._idle_since is None:
                    self._idle_since = now
                    continue
                if now - self._idle_since >= minutes * 60:
                    fresh = self.engine.snapshot()
                    if str(fresh.get("state") or "") != "running" or fresh.get("external"):
                        continue
                    self.engine.log(f"引擎已连续空闲 {minutes} 分钟，自动停止以释放显存 / 内存", "launcher")
                    try:
                        self.engine.stop()
                    except LauncherError:
                        pass
                    self._idle_since = None
                    self._idle_seen_requests = None
                    self.publish_state()
            except Exception:  # noqa: BLE001
                pass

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

    def _model_library_changed(self) -> None:
        """模型库下载完成等变化：刷新界面状态（模型列表、API 信息）。"""
        self.publish_state()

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
        api = self.api_info()
        return {
            "app": {"name": info["name"], "version": info["version"], "pid": os.getpid(),
                    "port": self.port, "started_at": self.started_at, "frozen": FROZEN},
            "engine": self.engine.snapshot(),
            "api": api,
            "agents": self.agents_status(api_url=api.get("url") or "", model_id=api.get("model") or ""),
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

    # ------------------------------------------------------------ API 接入信息 / Agent 配对 / 模型库

    def _served_models(self, port: int) -> list[dict]:
        """探测引擎 /v1/models（短缓存），拿正在对外服务的真实模型 id 与上下文长度。"""
        key = int(port)
        now = time.time()
        cache = self._api_probe
        if cache.get("key") == key and now - float(cache.get("at") or 0) < 2.5:
            return list(cache.get("models") or [])
        models: list[dict] = []
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{key}/v1/models",
                                         headers={"Accept": "application/json"})
            with build_local_opener().open(req, timeout=0.8) as resp:
                raw = resp.read(400000)
            data = json.loads(raw.decode("utf-8", "replace"))
            items = data.get("data") if isinstance(data, dict) else None
            for it in items if isinstance(items, list) else []:
                if not isinstance(it, dict) or not it.get("id"):
                    continue
                ctx = it.get("context_length")
                if not ctx:
                    meta = it.get("meta") if isinstance(it.get("meta"), dict) else {}
                    ctx = meta.get("n_ctx") or meta.get("context_length")
                try:
                    ctx_i = int(ctx) if ctx else 0
                except (TypeError, ValueError):
                    ctx_i = 0
                status = it.get("status")
                models.append({"id": str(it["id"]), "context": ctx_i,
                               "status": str(status.get("value") if isinstance(status, dict) else (status or ""))})
        except Exception:  # noqa: BLE001
            models = []
        self._api_probe = {"key": key, "at": now, "models": models}
        return list(models)

    def _config_active(self) -> dict:
        """配置文件中排第一位的模型条目（预加载模型）的显式字段。"""
        path = self.settings.config_path
        try:
            cfg = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}
        models = cfg.get("models") if isinstance(cfg, dict) else None
        if not isinstance(models, list) or not models or not isinstance(models[0], dict):
            return {}
        m = models[0]
        model = str(m.get("model") or "")
        mp = Path(model)
        if model and not mp.is_absolute():
            mp = path.parent / mp
        try:
            mp = mp.resolve()
        except Exception:  # noqa: BLE001
            pass
        return {"model": model, "path": mp, "alias": str(m.get("alias") or ""),
                "context": _context_of_entry(m), "others": [x.get("alias") for x in models[1:] if isinstance(x, dict)]}

    def api_info(self) -> dict:
        """当前 Basalt OpenAI 兼容 API 的接入信息（地址、模型 ID、上下文长度），供界面展示与 Agent 配对。"""
        eng = self.engine.snapshot()
        state = str(eng.get("state") or "stopped")
        port = int(eng.get("port") or 8080)
        serving = state in ("starting", "loading", "running") or bool(eng.get("running"))
        cfg = self._config_active()
        scan: dict | None = None
        model_id, context, source = "", None, ""
        if serving:
            served = self._served_models(port)
            if served:
                pick = next((m for m in served if cfg.get("alias") and m["id"] == cfg["alias"]), served[0])
                model_id = pick["id"]
                context = pick.get("context") or None
                source = "probe"
        if not model_id and cfg.get("path"):
            if cfg.get("alias"):
                model_id, source = cfg["alias"], "config"
            else:
                # 旧配置未写 alias：启动器下次启动该模型时会写入同样的 alias
                model_id, source = api_alias_for(cfg["path"], cfg.get("others") or []), "config-derived"
            context = cfg.get("context")
        if not model_id:
            try:
                scan = self.kernel.scan_models()
                sel = scan.get("selected") or ""
                item = next((m for m in scan.get("models") or [] if m.get("name") == sel), None)
                if item and item.get("path"):
                    model_id, context, source = api_alias_for(Path(item["path"])), item.get("context"), "selected"
            except Exception:  # noqa: BLE001
                pass
        if context is None:
            try:
                scan = scan or self.kernel.scan_models()
                items = scan.get("models") or []
                item = next((m for m in items if m.get("name") == (scan.get("active") or "")), None)
                if item is None:
                    item = next((m for m in items if m.get("name") == (scan.get("selected") or "")), None)
                if item:
                    context = item.get("context")
            except Exception:  # noqa: BLE001
                pass
        base = f"http://127.0.0.1:{port}"
        return {
            "host": "127.0.0.1", "port": port, "base": base, "url": f"{base}/v1", "console": f"{base}/",
            "key": API_ACCESS_KEY,
            "model": model_id, "context": int(context) if context else None, "source": source,
            "serving": serving, "ready": state == "running", "state": state,
        }

    def agents_status(self, force: bool = False, api_url: str | None = None, model_id: str | None = None) -> dict:
        """DeepSeek Harness / WorkBuddy 的安装与配对状态（短缓存，避免每次快照都解析配置）。"""
        if api_url is None or model_id is None:
            info = self.api_info()
            api_url = info.get("url") if api_url is None else api_url
            model_id = info.get("model") if model_id is None else model_id
        now = time.time()
        if not force and self._agents_cache and now - self._agents_cache[0] < 2.5:
            return self._agents_cache[1]
        try:
            data = agents_mod.agents_status(api_url or "", model_id or "")
        except Exception as exc:  # noqa: BLE001
            data = {"error": str(exc)}
        self._agents_cache = (now, data)
        return data

    def pair_agent(self, agent: str) -> dict:
        """一键配对：把当前 API 地址与模型 ID 写入目标 Agent 的配置（自动备份，幂等）。"""
        info = self.api_info()
        if not info.get("model"):
            raise LauncherError("尚未确定模型 ID：请先在引擎启动区选择模型（或启动引擎）后再配对", "NO_MODEL")
        result = agents_mod.pair_agent(str(agent or ""), info["url"], info["model"], info.get("context"))
        self._agents_cache = None
        self.publish_state()
        return {"result": result, "agents": self.agents_status(force=True, api_url=info["url"], model_id=info.get("model") or ""), "api": info}

    # ------------------------------------------------------------ 模型库

    def model_library(self, refresh: bool = False) -> dict:
        """官方 / 社区 Basalt 模型目录（含本地安装状态）。"""
        return self.modellib.catalog(refresh=bool(refresh))

    def start_model_download(self, entry_id: str) -> object:
        self._ensure_no_job()
        entry = self.modellib.find_entry(str(entry_id or ""))
        if not entry:
            raise LauncherError("模型条目不存在或目录已更新，请刷新模型库后重试", "NO_ENTRY")
        title = f"下载模型：{entry.get('title') or entry.get('stem') or entry.get('repo')}"

        def done(job):
            self.publish_state()

        return self.jobs.start("model_download", title, lambda job: self.modellib.start_download(job, entry),
                               on_done=done, on_error=done)

    # ------------------------------------------------------------ 模型选择与引擎启停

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

    def select_gpu(self, name: str, gpus, gpu_mode="", gpu_share="") -> dict:
        """记住所选模型的显卡协同配置（启动/重启时写入 basalt_config.json）。"""
        scan = self.kernel.select_gpu(name, gpus, gpu_mode, gpu_share)
        self.publish_state()
        return scan

    def select_perf(self, name: str, profile: str, kv=None, ple_io=None, spec=None,
                    drafter=None, max_running=None, conv_cache_mib=None) -> dict:
        """记住所选模型的性能加速配置（启动/重启时写入 basalt_config.json）。"""
        scan = self.kernel.select_perf(name, profile, kv, ple_io, spec, drafter, max_running, conv_cache_mib)
        self.publish_state()
        return scan

    def context_sample(self, eng: dict | None = None) -> dict:
        """工作监视用的上下文占用与读取占比（内核 /slots + /metrics，1.5 秒缓存）。"""
        if eng is None:
            try:
                eng = self.engine.snapshot()
            except Exception:  # noqa: BLE001
                eng = {}
        state = str(eng.get("state") or "stopped")
        if state not in ("loading", "running"):
            reason = "engine_stopped" if state in ("stopped", "error") else state
            return {"available": False, "reason": reason}
        port = int(eng.get("port") or 8080)
        now = time.time()
        cache = self._ctx_probe
        if cache.get("port") == port and cache.get("state") == state and now - float(cache.get("at") or 0) < 1.5:
            return cache["data"]
        data = probe_context(port, timeout=0.7)
        self._ctx_probe = {"port": port, "state": state, "at": now, "data": data}
        return data

    def telemetry_sample(self) -> dict:
        """本机资源占用采样（GPU / 显存 / 功耗 / 内存 / 引擎进程）+ 上下文占用。"""
        try:
            eng = self.engine.snapshot()
        except Exception:
            eng = {}
        pid = eng.get("pid")
        running = bool(eng.get("running")) and bool(pid)
        sample = self.telemetry.sample(int(pid) if running else None, running=running)
        sample["context"] = self.context_sample(eng)
        return sample

    def start_engine(self, model: str | None = None, max_context=None, gpu=None, gpu_mode=None,
                     gpu_share=None, perf=None) -> dict:
        """按所选模型、上下文长度、显卡协同与性能加速配置启动引擎：先记住选择并写入配置，再拉起 Basalt 服务。"""
        model = (model or "").strip()
        perf_arg = perf if isinstance(perf, dict) else None
        if model:
            self.kernel.select_model(model)
            if gpu is not None:
                self.kernel.select_gpu(model, gpu, gpu_mode, gpu_share)
            self.kernel.write_config_for_model(model, max_context, gpu=gpu, gpu_mode=gpu_mode,
                                               gpu_share=gpu_share, perf=perf_arg)
        elif max_context is not None or gpu is not None or perf_arg is not None:
            # 未带模型时按当前所选模型写入上下文长度 / 显卡配置 / 性能配置
            selected = self.kernel.scan_models().get("selected") or ""
            if selected:
                if gpu is not None:
                    self.kernel.select_gpu(selected, gpu, gpu_mode, gpu_share)
                self.kernel.write_config_for_model(selected, max_context, gpu=gpu, gpu_mode=gpu_mode,
                                                   gpu_share=gpu_share, perf=perf_arg)
        eng = self.engine.start()
        self.publish_state()
        return eng

    def restart_engine(self, model: str | None = None, max_context=None, gpu=None, gpu_mode=None,
                       gpu_share=None, perf=None) -> dict:
        """重启引擎；带模型/上下文/显卡/加速参数时先停止、写入所选配置，再重新启动。"""
        model = (model or "").strip()
        perf_arg = perf if isinstance(perf, dict) else None
        if not model and max_context is None and gpu is None and perf_arg is None:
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
            if gpu is not None:
                self.kernel.select_gpu(model, gpu, gpu_mode, gpu_share)
            self.kernel.write_config_for_model(model, max_context, gpu=gpu, gpu_mode=gpu_mode,
                                               gpu_share=gpu_share, perf=perf_arg)
        elif max_context is not None or gpu is not None or perf_arg is not None:
            selected = self.kernel.scan_models().get("selected") or ""
            if selected:
                if gpu is not None:
                    self.kernel.select_gpu(selected, gpu, gpu_mode, gpu_share)
                self.kernel.write_config_for_model(selected, max_context, gpu=gpu, gpu_mode=gpu_mode,
                                                   gpu_share=gpu_share, perf=perf_arg)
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
        if FROZEN:
            # 打包后的 exe：直接重启自身（sys.executable 即 AICG3D-Basalt.exe）
            cmd = [sys.executable, "--restart", "--port", str(port or 0)]
            cwd = str(ROOT)
        else:
            cmd = [sys.executable, str(ROOT / "launcher.py"), "--restart", "--port", str(port or 0)]
            cwd = str(ROOT)
        try:
            subprocess.Popen(
                cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                close_fds=True, creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
            )
        except Exception:
            pass
        time.sleep(0.2)
        os._exit(0)

    # ------------------------------------------------------------ 生命周期

    def shutdown(self) -> None:
        try:
            self._idle_stop.set()
        except Exception:
            pass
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

    def open_browser(self) -> str:
        """显式打开系统默认浏览器访问 Basalt 网页控制台（对话界面）。引擎未运行时拒绝。"""
        info = self.api_info()
        state = info.get("state") or "stopped"
        if state == "starting":
            raise LauncherError("引擎正在启动，请稍候片刻再打开浏览器", "NOT_READY")
        if not info.get("serving"):
            raise LauncherError("引擎尚未启动，请先启动引擎再打开浏览器", "NOT_RUNNING")
        # 等内核 /v1/models 报告模型已就绪再开浏览器，避免页面刚打开时模型尚未注册导致
        # 控制台发出缺少 model 字段的请求（内核报 "model is required"）。
        opener = build_local_opener()
        deadline = time.time() + 8.0
        loaded = False
        while time.time() < deadline:
            try:
                req = urllib.request.Request(f"{info['base']}/v1/models")
                with opener.open(req, timeout=1.0) as resp:
                    data = json.loads(resp.read(262144).decode("utf-8", "replace"))
                items = data.get("data") if isinstance(data, dict) else None
                if isinstance(items, list) and any(
                    isinstance(m, dict) and ((m.get("status") or {}).get("value") == "loaded")
                    for m in items
                ):
                    loaded = True
                    break
            except Exception:
                pass
            time.sleep(0.2)
        if not loaded:
            raise LauncherError("模型仍在加载中，请等待加载完成后再打开浏览器", "NOT_READY")
        url = info["console"]
        # 追加时间戳强制浏览器新开页面并加载最新状态，避免复用旧标签页/缓存中的控制台脚本
        stamp = int(time.time() * 1000)
        _open_url(f"{url}?from=launcher&t={stamp}")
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
