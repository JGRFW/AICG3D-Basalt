"""启动器设置（data/settings.json）。"""
from __future__ import annotations

import threading
from pathlib import Path

from .util import ROOT, SETTINGS_FILE, find_uv, read_json, write_json

DEFAULTS = {
    # 界面（启动器自身）的 GitHub 仓库：owner/repo
    "ui_repo": "JGRFW/AICG3D-Basalt",
    # Basalt 上游内核仓库：owner/repo
    "kernel_repo": "jesdga95/basalt",
    # 可选 GitHub 加速前缀，仅作用于下载链接，例如 https://gh-proxy.com/
    "github_proxy": "",
    # 可选 GitHub Token，提高 API 频率上限
    "github_token": "",
    # 启动时自动检查更新
    "auto_check_updates": True,
    # 模型库下载源：True 优先使用国内镜像 hf-mirror.com，False 直连 huggingface.co
    "hf_mirror": True,
    # 内核目录（相对启动器根目录或绝对路径）
    "kernel_dir": "kernel",
    # 模型目录（相对启动器根目录或绝对路径）：自动扫描其中的 .basalt 文件供启动时选择
    "models_dir": "models",
    # Basalt 配置文件（相对启动器根目录或绝对路径）
    "config_path": "kernel/basalt_config.json",
    # uv.exe 路径（留空自动探测）
    "uv_path": "",
    # 引擎空闲自动卸载：连续无请求超过该分钟数后自动停止引擎释放显存/内存，0=关闭
    "idle_unload_minutes": 0,
}

_STR_KEYS = ("ui_repo", "kernel_repo", "github_proxy", "github_token", "kernel_dir", "models_dir", "config_path",
             "uv_path")


def _norm_minutes(value) -> int:
    """空闲卸载分钟数：0 表示关闭，限制在 0–10080 分钟（7 天）。"""
    try:
        if isinstance(value, bool):
            return 0
        n = int(round(float(value)))
    except (TypeError, ValueError):
        return 0
    return max(0, min(10080, n))


class Settings:
    def __init__(self):
        self._lock = threading.RLock()
        self._data = dict(DEFAULTS)
        self._load()

    def _load(self) -> None:
        raw = read_json(SETTINGS_FILE, {}) or {}
        for k in _STR_KEYS:
            if isinstance(raw.get(k), str):
                self._data[k] = raw[k].strip() if k in ("ui_repo", "kernel_repo", "github_proxy", "github_token") else raw[k]
        for bk in ("auto_check_updates", "hf_mirror"):
            if isinstance(raw.get(bk), bool):
                self._data[bk] = raw[bk]
        self._data["idle_unload_minutes"] = _norm_minutes(raw.get("idle_unload_minutes"))

    def save(self) -> None:
        write_json(SETTINGS_FILE, self._data)

    def get(self, key: str, default=None):
        with self._lock:
            return self._data.get(key, DEFAULTS.get(key, default))

    def __getitem__(self, key: str):
        return self.get(key)

    def update(self, payload: dict) -> dict:
        """更新允许修改的字段。github_token 传 None 表示保持不变。"""
        changed = False
        with self._lock:
            for k in _STR_KEYS:
                if k not in payload:
                    continue
                v = payload.get(k)
                if k == "github_token":
                    if v is None:
                        continue
                    v = str(v).strip()
                elif v is None:
                    v = DEFAULTS[k]
                v = str(v).strip() if k in ("ui_repo", "kernel_repo", "github_proxy", "models_dir") else str(v)
                if k == "github_proxy" and v and not v.endswith("/"):
                    v += "/"
                if self._data.get(k) != v:
                    self._data[k] = v
                    changed = True
            for bk in ("auto_check_updates", "hf_mirror"):
                if bk in payload and isinstance(payload[bk], bool):
                    if self._data[bk] != payload[bk]:
                        self._data[bk] = payload[bk]
                        changed = True
            if "idle_unload_minutes" in payload:
                val = _norm_minutes(payload.get("idle_unload_minutes"))
                if self._data.get("idle_unload_minutes") != val:
                    self._data["idle_unload_minutes"] = val
                    changed = True
        if changed:
            self.save()
        return self.public()

    # ------------------------------------------------------------ 解析后的路径

    def resolve(self, value: str) -> Path:
        p = Path(str(value)).expanduser()
        if not p.is_absolute():
            p = ROOT / p
        try:
            return p.resolve()
        except Exception:
            return p

    @property
    def idle_unload_minutes(self) -> int:
        with self._lock:
            return _norm_minutes(self._data.get("idle_unload_minutes"))

    @property
    def kernel_dir(self) -> Path:
        return self.resolve(self._data["kernel_dir"] or "kernel")

    @property
    def models_dir(self) -> Path:
        return self.resolve(self._data["models_dir"] or "models")

    @property
    def config_path(self) -> Path:
        return self.resolve(self._data["config_path"] or "kernel/basalt_config.json")

    @property
    def uv(self) -> str | None:
        return find_uv(self._data.get("uv_path", ""))

    def public(self) -> dict:
        with self._lock:
            data = dict(self._data)
        token = data.pop("github_token", "") or ""
        data["has_token"] = bool(token)
        data["uv_resolved"] = self.uv or ""
        data["kernel_dir_resolved"] = str(self.kernel_dir)
        data["models_dir_resolved"] = str(self.models_dir)
        data["config_path_resolved"] = str(self.config_path)
        return data
