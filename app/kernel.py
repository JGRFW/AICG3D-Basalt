"""Basalt 内核（上游推理引擎）：版本探测、检查更新、下载替换、回滚、依赖同步、诊断。"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import struct
import subprocess
import time
import zipfile
from pathlib import Path

from .errors import LauncherError
from .events import Cancelled, Job
from .net import NetError, apply_proxy, download, get_json, head_final_url
from .settings import Settings
from .util import (BACKUPS_DIR, DOWNLOADS_DIR, KERNEL_STATE_FILE, MODEL_STATE_FILE, STAGING_DIR,
                   cmp_version, decode_bytes, human_size, read_json, rmtree_force, sha256_file, write_json)

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# 上游发行包解压后的顶层条目（更新时被新版本替换，其余视为用户数据原样迁移）
RELEASE_TOP_LEVEL = {
    "LICENSE", "README.md", "THIRD_PARTY_LICENSES", "bin", "data", "docs",
    "pyproject.toml", "serve", "tools", "uv.lock", "CMakeLists.txt", "assets", "AGENTS.md",
    "CONTRIBUTING.md",
}


def platform_tag() -> str:
    machine = (platform.machine() or "").lower()
    if machine in ("arm64", "aarch64"):
        return "windows-arm64"
    return "windows-x64"


def strip_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text or "")


# .basalt 模型文件头部：64 KiB header + 128 字节 section 表项（见内核 model_format.hpp）
_BASALT_MAGIC = b"BASALTMF"
_BASALT_HEADER = struct.Struct("<8sIIQBB6s32s")
_BASALT_ENTRY = struct.Struct("<64sQQ32sB15s")
_BASALT_HEADER_BYTES = 64 << 10
# meta JSON 中模型原生上下文长度键（如 "qwen4exp.context_length": 1048576）
_CTX_KEY_RE = re.compile(rb'"([A-Za-z0-9_.\-]{0,64}(?:context_length|max_position_embeddings))"\s*:\s*(\d{1,9})')
_CTX_MIN, _CTX_MAX = 128, 1 << 26


def _basalt_meta_location(path: Path) -> tuple[Path, int, int] | None:
    """解析 .basalt 头部，定位 meta 段（所在文件、偏移、字节数）；只读 64 KiB 头部。"""
    try:
        with open(path, "rb") as fh:
            head = fh.read(_BASALT_HEADER_BYTES)
    except OSError:
        return None
    if len(head) < _BASALT_HEADER.size:
        return None
    magic, version, n_sections, _file_bytes, _part, extra, _pad, _pack = _BASALT_HEADER.unpack_from(head, 0)
    if magic != _BASALT_MAGIC or version not in (2, 3):
        return None
    if n_sections <= 0 or _BASALT_HEADER.size + n_sections * _BASALT_ENTRY.size > len(head):
        return None
    for i in range(n_sections):
        base = _BASALT_HEADER.size + i * _BASALT_ENTRY.size
        name, offset, nbytes, _sha, sec_part, _pad2 = _BASALT_ENTRY.unpack_from(head, base)
        if name.rstrip(b"\x00") != b"meta":
            continue
        target = path
        # 分卷包（v3）：section 的 part 为分卷索引（0 为当前文件）
        if sec_part and sec_part <= extra and path.name.endswith("-01.basalt"):
            cand = path.with_name(path.name[:-len("-01.basalt")] + f"-{int(sec_part) + 1:02d}.basalt")
            if cand.exists():
                target = cand
        return target, int(offset), int(nbytes)
    return None


def api_alias_for(path: Path, taken=()) -> str:
    """模型对外 API 使用的模型 ID（写入配置的 alias）：取文件名 stem，空白与非法字符规范为 '-'。"""
    stem = re.sub(r"\s+", "-", str(path.stem).strip())
    stem = re.sub(r"[^0-9A-Za-z._\-]+", "-", stem).strip("-.") or "basalt"
    used = {str(t) for t in taken if t}
    alias = stem
    n = 2
    while alias in used:
        alias = f"{stem}-{n}"
        n += 1
    return alias


def _basalt_part_index(path: Path) -> int | None:
    """返回 .basalt 文件在分卷包中的序号（0 为主文件）；非 .basalt 返回 None。"""
    try:
        with open(path, "rb") as fh:
            head = fh.read(_BASALT_HEADER.size)
    except OSError:
        return None
    if len(head) < _BASALT_HEADER.size:
        return None
    magic, version, _n, _fb, part, _extra, _pad, _pack = _BASALT_HEADER.unpack_from(head, 0)
    if magic != _BASALT_MAGIC or version not in (2, 3):
        return None
    return int(part)


def scan_model_max_context(path: Path) -> int | None:
    """从 .basalt 的 meta JSON 中读取模型原生最大上下文长度（只读 meta 段，不解析整个 JSON）。"""
    loc = _basalt_meta_location(path)
    if loc is None:
        return None
    target, offset, nbytes = loc
    best = 0
    try:
        with open(target, "rb") as fh:
            fh.seek(offset)
            remaining = nbytes
            tail = b""
            while remaining > 0:
                chunk = fh.read(min(remaining, 2 << 20))
                if not chunk:
                    break
                remaining -= len(chunk)
                buf = tail + chunk
                for m in _CTX_KEY_RE.finditer(buf):
                    try:
                        v = int(m.group(2))
                    except ValueError:
                        continue
                    if _CTX_MIN <= v <= _CTX_MAX and v > best:
                        best = v
                tail = buf[-160:]
    except OSError:
        return None
    return best or None


def _coerce_context(value) -> int | None:
    """把上下文长度入参规范为正整数；无效值抛 BAD_CONTEXT。"""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise LauncherError("上下文长度不合法", "BAD_CONTEXT")
    try:
        ctx = int(float(value))
    except (TypeError, ValueError) as exc:
        raise LauncherError("上下文长度不合法", "BAD_CONTEXT") from exc
    if ctx <= 0 or ctx > _CTX_MAX:
        raise LauncherError("上下文长度不合法", "BAD_CONTEXT")
    return ctx


def _context_of_entry(entry: dict | None) -> int | None:
    if not isinstance(entry, dict):
        return None
    # "ctx" 为 config_info() 条目里已归并的取值（max-context 或 context）
    for key in ("max-context", "context", "ctx"):
        try:
            v = entry.get(key)
            if v is None or v == "" or isinstance(v, bool):
                continue
            n = int(float(v))
            if 0 < n <= _CTX_MAX:
                return n
        except (TypeError, ValueError):
            continue
    return None


GPU_MODES = ("peer", "split", "tensor", "pool")


def _parse_gpu_value(value) -> tuple[list[int] | None, bool]:
    """解析配置里的 gpu 值，返回（显卡编号列表, 是否 all）；无法解析返回 (None, False)。"""
    if value is None or value == "":
        return None, False
    if isinstance(value, str):
        s = value.strip().lower()
        if not s:
            return None, False
        if s == "all":
            return [], True
        parts = [p.strip() for p in s.split(",") if p.strip() != ""]
    elif isinstance(value, (list, tuple)):
        parts = list(value)
    else:
        parts = [value]
    out: list[int] = []
    for p in parts:
        if isinstance(p, bool):
            return None, False
        try:
            idx = int(str(p).strip())
        except (TypeError, ValueError):
            return None, False
        if idx < 0 or idx > 255 or idx in out:
            return None, False
        out.append(idx)
    return (out or None), False


def _coerce_gpus(value) -> list[int]:
    """把前端/接口传入的显卡列表规范为不重复的整数编号列表。"""
    if isinstance(value, str):
        value = [p for p in value.replace("，", ",").split(",") if p.strip()]
    if not isinstance(value, (list, tuple)) or not value:
        raise LauncherError("请至少选择一张显卡", "BAD_GPU")
    out: list[int] = []
    for v in value:
        if isinstance(v, bool):
            raise LauncherError("显卡编号不合法", "BAD_GPU")
        try:
            idx = int(str(v).strip())
        except (TypeError, ValueError) as exc:
            raise LauncherError("显卡编号不合法", "BAD_GPU") from exc
        if idx < 0 or idx > 255:
            raise LauncherError("显卡编号不合法", "BAD_GPU")
        if idx in out:
            raise LauncherError("同一张显卡不能重复选择", "BAD_GPU")
        out.append(idx)
    return out


def _coerce_gpu_mode(mode, n_gpus: int) -> str:
    m = str(mode or "").strip().lower()
    if n_gpus <= 1:
        return ""
    if not m:
        m = "peer"
    if m not in GPU_MODES:
        raise LauncherError("显卡协同模式不合法", "BAD_GPU_MODE")
    if m == "tensor" and n_gpus != 2:
        raise LauncherError("张量并行（tensor）仅支持 2 张显卡", "BAD_GPU_MODE")
    return m


def _coerce_gpu_share(share, n_gpus: int, mode: str) -> str:
    s = "" if share is None else str(share).strip()
    if n_gpus <= 1 or mode == "pool":
        return ""
    if not s:
        return ""
    parts = [p.strip() for p in s.replace("，", ",").split(",")]
    if len(parts) != n_gpus:
        raise LauncherError(f"显卡占比需要填写 {n_gpus} 个数字（按显卡顺序，用逗号分隔）", "BAD_GPU_SHARE")
    vals: list[str] = []
    for p in parts:
        try:
            v = float(p)
        except ValueError as exc:
            raise LauncherError("显卡占比必须是正数", "BAD_GPU_SHARE") from exc
        if not (v > 0) or v == float("inf"):
            raise LauncherError("显卡占比必须是正数", "BAD_GPU_SHARE")
        vals.append(f"{v:g}")
    return ",".join(vals)


def _gpu_from_entry(entry) -> tuple[list[int], bool, str, str]:
    """从配置模型条目提取 gpu / gpu-mode / gpu-share；未配置时返回空。"""
    if not isinstance(entry, dict) or entry.get("gpu") in (None, ""):
        return [], False, "", ""
    indices, is_all = _parse_gpu_value(entry.get("gpu"))
    if not is_all and indices is None:
        return [], False, "", ""
    mode = str(entry.get("gpu-mode") or "").strip().lower()
    if mode not in GPU_MODES:
        mode = ""
    share = str(entry.get("gpu-share") or "").strip()
    return list(indices or []), is_all, mode, share


def _effective_gpu(gpus: list[int], gpu_all: bool, mode: str, share: str) -> dict:
    """规范化给界面使用的显卡配置（单卡清空模式，多卡默认 peer）。"""
    glist = list(gpus) if gpus else ([0] if not gpu_all else [])
    m = mode if mode in GPU_MODES else ""
    if not gpu_all and len(glist) <= 1:
        m, share = "", ""
    elif len(glist) >= 2 or gpu_all:
        if not m:
            m = "peer"
        if m == "tensor" and not gpu_all and len(glist) != 2:
            m = "peer"
        if m == "pool":
            share = ""
    return {"gpu": glist, "gpu_all": bool(gpu_all), "gpu_mode": m, "gpu_share": share}


# ---------------------------------------------------------------- 性能加速配置

PERF_PROFILES = ("smart", "fast", "long", "custom")
PERF_PROFILE_LABELS = {"smart": "智能", "fast": "极速", "long": "长文本", "custom": "自定义"}
PERF_CONTEXT_TARGETS = {"smart": 131072, "fast": 32768, "long": 262144}
PERF_KV_VALUES = ("auto", "fp16", "fp8", "int8", "nvfp4")
PERF_PLE_VALUES = ("auto", "direct", "ram")
PERF_SPEC_VALUES = ("auto", "off")
PERF_DRAFTER_VALUES = ("auto", "dmtp", "dflash2", "mtp")
PERF_MAX_RUNNING = (1, 2, 4)
PERF_CONV_CACHE = (0, 1024, 2048, 4096)


def _total_ram_mib() -> float:
    """读取本机物理内存总量（MiB）；失败返回 0，自动策略据此保守降级。"""
    try:
        from .telemetry import system_memory
        return float((system_memory() or {}).get("ram_total_mib") or 0)
    except Exception:  # noqa: BLE001
        return 0.0


def _model_family(path: Path) -> str:
    """按模型元数据/文件名识别模型家族，用于只开放内核支持的加速项。"""
    stem = path.stem.lower()
    try:
        loc = _basalt_meta_location(path)
        if loc is not None:
            target, offset, nbytes = loc
            with open(target, "rb") as fh:
                fh.seek(offset)
                raw = fh.read(min(nbytes, 262144)).lower()
            head = raw[:8192]
            if b"museglimmer" in head or b"muse glimmer" in head or b"muse-glimmer" in head:
                return "museglimmer"
            if b"qwen4exp" in raw or b'"arch":"qwen4' in raw:
                return "qwen4"
    except Exception:  # noqa: BLE001
        pass
    if "qwen4" in stem:
        return "qwen4"
    if "muse" in stem and "glimmer" in stem:
        return "museglimmer"
    return "generic"


def _perf_caps(family: str) -> dict:
    if family == "qwen4":
        return {
            "family": "qwen4", "label": "Qwen4 优化",
            "kv": ["auto", "fp16", "int8", "nvfp4"],
            "ple_io": ["auto", "direct", "ram"],
            "drafter": ["auto", "dmtp", "dflash2", "mtp"],
            "max_running": [1, 2, 4],
            "conv_cache": [0, 1024, 2048, 4096],
        }
    if family == "museglimmer":
        return {
            "family": "museglimmer", "label": "Muse Glimmer 优化",
            "kv": ["auto", "fp16", "fp8", "int8", "nvfp4"],
            "ple_io": [],
            "drafter": [],
            "max_running": [1, 2, 4],
            "conv_cache": [0, 1024, 2048, 4096],
        }
    return {
        "family": "generic", "label": "通用模型",
        "kv": ["auto"], "ple_io": [], "drafter": [],
        "max_running": [1], "conv_cache": [0, 1024, 2048, 4096],
    }


def _perf_base(family: str, profile: str, ram_mib: float) -> dict:
    """preset（智能/极速/长文本）解析出的实际配置；auto 表示不写该字段、沿用内核默认。"""
    if family in ("qwen4", "museglimmer"):
        kv = "nvfp4" if profile == "long" else "int8"
    else:
        kv = "auto"
    ple_io = "auto"
    if family == "qwen4":
        # n-gram 表常驻内存约 10.7 GiB；内存不足时退回直读，避免挤占专家缓存
        ple_io = "ram" if ram_mib >= 48 * 1024 else "direct"
    if ram_mib >= 32 * 1024:
        conv_cache = 2048
    elif ram_mib >= 16 * 1024:
        conv_cache = 1024
    else:
        conv_cache = 0
    return {
        "kv": kv, "ple_io": ple_io, "spec": "auto", "drafter": "auto",
        "max_running": 1, "conv_cache_mib": conv_cache,
    }


def _coerce_perf_choice(value, allowed, default, code: str, label: str) -> str:
    if value is None or value == "":
        value = default
    v = str(value).strip().lower()
    if v not in allowed:
        opts = " / ".join(x for x in allowed if x != "auto")
        raise LauncherError(f"当前模型不支持{label}「{value}」" + (f"（可选：{opts}）" if opts else "（仅支持自动）"), code)
    return v


def _coerce_perf_int(value, allowed, default, code: str, label: str) -> int:
    if value is None or value == "":
        value = default
    if isinstance(value, bool):
        raise LauncherError(f"{label}不合法", code)
    try:
        v = int(value)
    except (TypeError, ValueError) as exc:
        raise LauncherError(f"{label}不合法", code) from exc
    if v not in allowed:
        opts = " / ".join(str(x) for x in allowed)
        raise LauncherError(f"{label}仅支持：{opts}", code)
    return v


def _resolve_perf(profile: str, raw, caps: dict, ram_mib: float) -> dict:
    """把 preset 或用户自定义配置规范为可写入 basalt_config.json 的字段。"""
    p = str(profile or "smart").strip().lower()
    if p not in PERF_PROFILES:
        raise LauncherError("加速模式不合法（可选：smart / fast / long / custom）", "BAD_PERF")
    base = _perf_base(caps.get("family") or "generic", p, ram_mib)
    if p in ("smart", "fast", "long"):
        return base
    raw = raw if isinstance(raw, dict) else {}
    eff = dict(base)
    eff["kv"] = _coerce_perf_choice(raw.get("kv"), caps.get("kv") or ["auto"], "auto", "BAD_PERF_KV", "KV 精度")
    ple_allowed = caps.get("ple_io") or ["auto"]
    eff["ple_io"] = _coerce_perf_choice(raw.get("ple_io"), ple_allowed, "auto", "BAD_PERF_PLE", "预填充模式")
    eff["spec"] = _coerce_perf_choice(raw.get("spec"), list(PERF_SPEC_VALUES), "auto", "BAD_PERF_SPEC", "推测解码")
    drafter_allowed = caps.get("drafter") or ["auto"]
    eff["drafter"] = _coerce_perf_choice(raw.get("drafter"), drafter_allowed, "auto", "BAD_PERF_DRAFTER", "推测解码器")
    eff["max_running"] = _coerce_perf_int(raw.get("max_running"), caps.get("max_running") or [1], 1,
                                           "BAD_PERF_MAX_RUNNING", "并发槽位")
    eff["conv_cache_mib"] = _coerce_perf_int(raw.get("conv_cache_mib"), caps.get("conv_cache") or [0], 0,
                                              "BAD_PERF_CACHE", "会话缓存")
    return eff


def _perf_target_context(profile: str, max_context) -> int | None:
    target = PERF_CONTEXT_TARGETS.get(str(profile or "").strip().lower())
    if not target:
        return None
    try:
        mx = int(max_context)
    except (TypeError, ValueError):
        return None
    if mx <= 0:
        return None
    return min(target, mx)


def _perf_from_config_entry(entry) -> dict:
    """读取配置条目里实际生效的加速字段（缺省归并为内核默认/自动）。"""
    if not isinstance(entry, dict):
        return {"kv": "auto", "ple_io": "auto", "spec": "auto", "drafter": "auto",
                "max_running": 1, "conv_cache_mib": 0}
    spec_raw = entry.get("spec")
    spec = "off" if spec_raw in (0, "0") else "auto"
    try:
        max_running = int(entry.get("max-running") or 1)
    except (TypeError, ValueError):
        max_running = 1
    try:
        conv = int(entry.get("conversation-cache-mib") or 0)
    except (TypeError, ValueError):
        conv = 0
    return {
        "kv": str(entry.get("kv") or "auto"),
        "ple_io": str(entry.get("ple-io") or "auto"),
        "spec": spec,
        "drafter": str(entry.get("drafter") or "auto"),
        "max_running": max_running,
        "conv_cache_mib": conv,
    }


class KernelManager:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.last_check: dict | None = None
        self._version_cache: dict | None = None  # {"key": (mtime, size), "info": {...}}
        self._doctor_cache: tuple[float, dict] | None = None
        self._ctx_cache: dict[str, tuple[int, int, int | None]] = {}  # path -> (mtime_ns, size, max_context)

    # ------------------------------------------------------------ 基础信息

    @property
    def kernel_dir(self) -> Path:
        return self.settings.kernel_dir

    def exe_path(self) -> Path:
        return self.kernel_dir / "bin" / ("basalt.exe" if os.name == "nt" else "basalt")

    def installed(self) -> bool:
        d = self.kernel_dir
        if not d.exists():
            return False
        exe = self.exe_path()
        if exe.exists():
            return True
        # 兼容解压格式差异：bin/ 下任意名为 basalt* 的可执行文件
        bindir = d / "bin"
        return bindir.is_dir() and any(p.name.lower().startswith("basalt") for p in bindir.iterdir())

    def invalidate(self) -> None:
        self._version_cache = None
        self._doctor_cache = None
        self.last_check = None

    def _query_exe_version(self) -> dict:
        exe = self.exe_path()
        if not exe.exists():
            return {"version": "", "commit": "", "raw": ""}
        try:
            st = exe.stat()
            key = (str(exe), st.st_mtime_ns, st.st_size)
        except Exception:
            key = None
        if self._version_cache and self._version_cache.get("key") == key:
            return self._version_cache["info"]
        info = {"version": "", "commit": "", "raw": ""}
        try:
            out = subprocess.run([str(exe), "--version"], cwd=str(self.kernel_dir), capture_output=True,
                                 text=False, timeout=15, creationflags=CREATE_NO_WINDOW)
            raw = decode_bytes((out.stdout or b"") + (out.stderr or b"")).strip().splitlines()
            raw = raw[0].strip() if raw else ""
            info["raw"] = raw
            m = re.search(r"v?(\d+\.\d+(?:\.\d+)?[0-9A-Za-z.\-+]*)", raw)
            if m:
                info["version"] = m.group(1)
            m2 = re.search(r"\(([0-9a-f]{6,40})\)", raw)
            if m2:
                info["commit"] = m2.group(1)
        except Exception as exc:  # noqa: BLE001
            info["raw"] = f"无法读取版本: {exc}"
        if key is not None:
            self._version_cache = {"key": key, "info": info}
        return info

    def version_info(self) -> dict:
        exe = self.exe_path()
        state = read_json(KERNEL_STATE_FILE, {}) or {}
        if exe.exists():
            v = self._query_exe_version()
            return {"installed": True, "version": v["version"] or state.get("version", ""),
                    "commit": v["commit"] or state.get("commit", ""), "dir": str(self.kernel_dir),
                    "exe": str(exe)}
        return {"installed": False, "version": "", "commit": "", "dir": str(self.kernel_dir), "exe": str(exe)}

    def config_info(self) -> dict:
        path = self.settings.config_path
        base = {"path": str(path), "exists": path.exists(), "port": 8080, "models": [], "error": ""}
        if not path.exists():
            return base
        try:
            cfg = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(cfg, dict):
                raise ValueError("配置根节点不是对象")
        except Exception as exc:  # noqa: BLE001
            base["error"] = f"配置文件解析失败：{exc}"
            return base
        server = cfg.get("server") if isinstance(cfg.get("server"), dict) else {}
        try:
            base["port"] = int(server.get("port") or 8080)
        except Exception:
            base["port"] = 8080
        models = []
        for idx, m in enumerate(cfg.get("models") or []):
            if not isinstance(m, dict):
                continue
            model = str(m.get("model") or "")
            alias = str(m.get("alias") or Path(model).stem or f"model{idx + 1}")
            mp = Path(model)
            if not mp.is_absolute():
                mp = path.parent / mp
            try:
                mp = mp.resolve()
            except Exception:
                pass
            glist, gall, gmode, gshare = _gpu_from_entry(m)
            models.append({"alias": alias, "model": model, "path": str(mp), "exists": mp.exists(),
                           "ctx": m.get("max-context") or m.get("context") or "",
                           "gpu": glist, "gpu_all": gall, "gpu_mode": gmode, "gpu_share": gshare,
                           "perf": _perf_from_config_entry(m)})
        base["models"] = models
        return base

    def uv(self) -> str | None:
        return self.settings.uv

    def state(self) -> dict:
        state = read_json(KERNEL_STATE_FILE, {}) or {}
        backup_name = state.get("backup") or ""
        backup_dir = BACKUPS_DIR / backup_name if backup_name else None
        backup = None
        if backup_dir and backup_dir.is_dir():
            backup = {"name": backup_name, "version": state.get("previous_version", ""),
                      "path": str(backup_dir)}
        cfg = self.config_info()
        ver = self.version_info()
        return {
            "installed": ver["installed"],
            "version": ver["version"],
            "commit": ver["commit"],
            "dir": ver["dir"],
            "platform": platform_tag(),
            "config": cfg,
            "venv_ready": (self.kernel_dir / ".venv" / "Scripts" / "python.exe").exists()
                           if os.name == "nt" else (self.kernel_dir / ".venv" / "bin" / "python").exists(),
            "uv": self.uv() or "",
            "backup": backup,
            "last_installed_at": state.get("installed_at"),
        }

    # ------------------------------------------------------------ 诊断

    def doctor(self, force: bool = False) -> dict:
        if not self.installed():
            return {"ok": False, "checks": [{"id": "kernel", "status": "fail", "message": "尚未安装 Basalt 内核"}]}
        if not force and self._doctor_cache and time.time() - self._doctor_cache[0] < 12:
            return self._doctor_cache[1]
        exe = self.exe_path()
        try:
            out = subprocess.run([str(exe), "doctor", "--json"], cwd=str(self.kernel_dir), capture_output=True,
                                 text=False, timeout=90, creationflags=CREATE_NO_WINDOW)
            raw = decode_bytes(out.stdout or b"").strip()
            start = raw.find("{")
            data = json.loads(raw[start:] if start >= 0 else raw)
            if not isinstance(data, dict) or "checks" not in data:
                raise ValueError("unexpected doctor output")
        except Exception as exc:  # noqa: BLE001
            data = {"ok": False, "checks": [{"id": "doctor", "status": "fail",
                                             "message": f"诊断执行失败：{exc}"}]}
        data["ran_at"] = time.time()
        self._doctor_cache = (time.time(), data)
        return data

    # ------------------------------------------------------------ 检查更新

    def _platform_asset(self, assets: list[dict], tag: str) -> dict | None:
        plat = platform_tag()
        exact = f"basalt-{tag}-{plat}.zip".lower()
        zips = [a for a in assets if str(a.get("name", "")).lower().endswith(".zip")]
        for a in zips:
            if a["name"].lower() == exact:
                return a
        for a in zips:
            if a["name"].lower().endswith(f"-{plat}.zip"):
                return a
        return None

    def _fetch_sha(self, assets: list[dict], asset_name: str, token: str | None, proxy: str) -> str:
        rel = next((a for a in assets if a.get("name") == "release.json"), None)
        if not rel:
            return ""
        try:
            raw_url = rel.get("browser_download_url", "")
            if not raw_url:
                return ""
            data = get_json(apply_proxy(raw_url, proxy), token=token, timeout=12)
            for entry in data.get("assets", []):
                if entry.get("name", "").lower() == asset_name.lower():
                    return str(entry.get("sha256") or "")
        except Exception:
            pass
        return ""

    def _fallback_release(self, repo: str) -> dict:
        """API 不可用时（限流/异常）走 releases/latest 重定向。"""
        final = head_final_url(f"https://github.com/{repo}/releases/latest")
        m = re.search(r"/releases/tag/([^/?#]+)", final or "")
        if not m:
            raise LauncherError("无法获取最新版本信息（GitHub 重定向解析失败）", "LATEST_FAILED")
        tag = m.group(1)
        plat = platform_tag()
        name = f"basalt-{tag}-{plat}.zip"
        return {
            "tag_name": tag, "body": "", "published_at": "", "html_url": f"https://github.com/{repo}/releases/tag/{tag}",
            "assets": [{
                "name": name, "size": 0, "sha256": "",
                "browser_download_url": f"https://github.com/{repo}/releases/download/{tag}/{name}",
            }],
            "_fallback": True,
        }

    def check_update(self) -> dict:
        repo = (self.settings["kernel_repo"] or "jesdga95/basalt").strip()
        token = self.settings["github_token"] or None
        proxy = self.settings["github_proxy"] or ""
        cur = self.version_info()
        result = {
            "checked_at": time.time(), "current": cur["version"], "latest": "", "has_update": False,
            "installed": cur["installed"], "tag": "", "asset": None, "published_at": "", "notes": "",
            "html_url": f"https://github.com/{repo}/releases", "repo": repo, "error": "", "source": "api",
        }
        try:
            try:
                release = get_json(f"https://api.github.com/repos/{repo}/releases/latest", token=token, timeout=15)
            except NetError as exc:
                # 仓库不存在直接报错；限流/网络问题则尝试重定向回退
                if getattr(exc, "status", 0) == 404:
                    raise LauncherError(f"未找到内核仓库 {repo}（404）", "REPO_NOT_FOUND") from exc
                release = self._fallback_release(repo)
                result["source"] = "redirect"
            tag = str(release.get("tag_name") or "")
            latest = tag.lstrip("vV")
            if not latest:
                raise LauncherError("上游 Release 缺少版本号", "BAD_RELEASE")
            asset = self._platform_asset(release.get("assets") or [], tag)
            if not asset:
                raise LauncherError(f"版本 {tag} 未提供 {platform_tag()} 安装包", "NO_ASSET")
            sha = asset.get("sha256") or ""
            if not sha and not release.get("_fallback"):
                sha = self._fetch_sha(release.get("assets") or [], asset["name"], token, proxy)
            result.update({
                "latest": latest, "tag": tag, "published_at": release.get("published_at") or "",
                "notes": (release.get("body") or "")[:4000], "html_url": release.get("html_url") or result["html_url"],
                "asset": {"name": asset["name"], "size": asset.get("size") or 0,
                          "url": asset.get("browser_download_url") or "", "sha256": sha},
                "has_update": (not cur["installed"]) or cmp_version(latest, cur["version"]) > 0,
            })
        except LauncherError as exc:
            result["error"] = str(exc)
        except NetError as exc:
            result["error"] = str(exc)
        except Exception as exc:  # noqa: BLE001
            result["error"] = f"检查更新失败：{exc}"
        self.last_check = result
        return result

    # ------------------------------------------------------------ 下载 / 解压 / 替换

    def _make_staging(self, prefix: str) -> Path:
        d = STAGING_DIR / f"{prefix}-{int(time.time())}-{os.getpid()}"
        if d.exists():
            rmtree_force(d)
        d.mkdir(parents=True, exist_ok=True)
        return d

    @staticmethod
    def _safe_extract(zip_path: Path, dest: Path, on_progress=None) -> None:
        """解压并防御 zip-slip。"""
        dest = dest.resolve()
        with zipfile.ZipFile(zip_path) as zf:
            infos = zf.infolist()
            total = len(infos) or 1
            for i, info in enumerate(infos):
                name = info.filename.replace("\\", "/")
                parts = [p for p in name.split("/") if p not in ("", ".")]
                if not parts or any(p == ".." for p in parts) or ":" in parts[0]:
                    continue
                target = (dest.joinpath(*parts)).resolve()
                if not str(target).startswith(str(dest)):
                    continue
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info) as src, open(target, "wb") as out:
                        shutil.copyfileobj(src, out, length=1024 * 1024)
                if on_progress and (i % 40 == 0 or i == total - 1):
                    on_progress((i + 1) / total)
        return dest

    @staticmethod
    def _locate_root(extract_dir: Path) -> Path | None:
        """在解压结果中寻找包含 serve/ 与 bin/ 的内核根目录。"""
        candidates = [extract_dir] + sorted([p for p in extract_dir.rglob("*") if p.is_dir()],
                                            key=lambda p: len(p.parts))
        for d in candidates:
            if len(d.parts) - len(extract_dir.parts) > 3:
                continue
            if (d / "serve").is_dir() and (d / "bin").is_dir():
                return d
        return None

    def _swap_in(self, new_root: Path, new_version: str) -> dict:
        """用解压好的新内核替换当前内核，迁移用户数据；失败自动恢复。"""
        kernel_dir = self.kernel_dir
        old_state = read_json(KERNEL_STATE_FILE, {}) or {}
        old_version = old_state.get("version") or self.version_info().get("version") or "old"
        backup_name = ""
        backup_dir: Path | None = None
        had_old = kernel_dir.exists() and any(kernel_dir.iterdir())
        moved_old = False
        moved_new = False
        preserved: list[str] = []

        try:
            if had_old:
                backup_dir = BACKUPS_DIR / f"kernel-{re.sub(r'[^0-9A-Za-z._-]', '_', old_version)}"
                if backup_dir.exists():
                    rmtree_force(backup_dir)
                os.rename(kernel_dir, backup_dir)
                moved_old = True
                backup_name = backup_dir.name
            os.rename(new_root, kernel_dir)
            moved_new = True
            if had_old and backup_dir:
                new_entries = {p.name for p in kernel_dir.iterdir()}
                for entry in list(backup_dir.iterdir()):
                    name = entry.name
                    if name in RELEASE_TOP_LEVEL or name in new_entries:
                        continue
                    shutil.move(str(entry), str(kernel_dir / name))
                    preserved.append(name)
        except Exception as exc:  # noqa: BLE001
            # 回滚现场：先把已迁移的用户数据搬回备份，再还原备份目录
            try:
                if backup_dir and backup_dir.exists():
                    if moved_new and kernel_dir.exists():
                        for p in list(kernel_dir.iterdir()):
                            if p.name not in RELEASE_TOP_LEVEL and not (backup_dir / p.name).exists():
                                shutil.move(str(p), str(backup_dir / p.name))
                        rmtree_force(kernel_dir)
                    if moved_old and not kernel_dir.exists():
                        os.rename(backup_dir, kernel_dir)
            except Exception:
                pass
            raise LauncherError(f"替换内核失败：{exc}。已尝试恢复原内核，请确认引擎已停止后重试。",
                                "SWAP_FAILED") from exc

        return {"backup": backup_name, "preserved": preserved, "old_version": old_version}

    def _uv_sync(self, job: Job, base: float = 0.0) -> bool:
        uv = self.uv()
        if not uv:
            job.log("未找到 uv，跳过 Python 依赖同步。请安装 uv 或在设置中指定 uv.exe 后手动同步。")
            return False
        job.set(step="同步 Python 依赖（uv sync）", percent=None, message="首次同步需要下载依赖包，请稍候…", force=True)
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["UV_NO_PROGRESS"] = "1"
        try:
            proc = subprocess.Popen([uv, "sync"], cwd=str(self.kernel_dir), stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env,
                                    creationflags=CREATE_NO_WINDOW)
        except Exception as exc:  # noqa: BLE001
            raise LauncherError(f"无法启动 uv：{exc}", "UV_START_FAILED") from exc
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = strip_ansi(decode_bytes(raw).rstrip("\r\n"))
            if line.strip():
                job.log(line)
        rc = proc.wait()
        if rc != 0:
            raise LauncherError(f"uv sync 失败（退出码 {rc}），请查看任务日志", "UV_SYNC_FAILED")
        job.log("Python 依赖同步完成")
        job.set(step="同步 Python 依赖（uv sync）", percent=base if base else None, force=True)
        return True

    def sync_env(self, job: Job) -> dict:
        if not self.kernel_dir.exists():
            raise LauncherError("内核目录不存在，请先安装内核", "KERNEL_MISSING")
        job.log(f"内核目录：{self.kernel_dir}")
        job.log(f"uv：{self.uv() or '未找到'}")
        ok = self._uv_sync(job)
        self.invalidate()
        return {"synced": ok}

    def apply_update(self, job: Job) -> dict:
        info = self.last_check or self.check_update()
        if info.get("error"):
            raise LauncherError(info["error"], "CHECK_FAILED")
        asset = info.get("asset")
        if not asset or not asset.get("url"):
            raise LauncherError("缺少安装包信息，请先检查更新", "NO_ASSET")
        latest = info["latest"]
        proxy = self.settings["github_proxy"] or ""
        token = self.settings["github_token"] or None
        url = apply_proxy(asset["url"], proxy)

        # 1) 下载
        dest = DOWNLOADS_DIR / asset["name"]
        job.cancelable = True
        job.set(step="下载内核安装包", percent=1, message=f"正在连接 {asset['name']}", force=True)
        job.log(f"下载 {asset['name']} ({human_size(asset.get('size') or 0)})")
        job.log(f"来源 {url}")

        def on_progress(done: int, total: int, speed: float):
            total_n = total or asset.get("size") or 0
            pct = 2 + (done / total_n * 56 if total_n else 0)
            job.advance(pct, f"{human_size(done)} / {human_size(total_n)} · {human_size(speed)}/s")

        try:
            got, digest = download(url, dest, progress=on_progress, cancel=job.cancel_event,
                                   token=token if "github.com" in url and not proxy else None)
        except NetError as exc:
            if exc.code == "CANCELLED" or job.cancel_event.is_set():
                raise Cancelled() from exc
            raise LauncherError(f"下载失败：{exc}", exc.code) from exc
        job.log(f"下载完成：{human_size(got)}")
        if job.cancel_event.is_set():
            raise Cancelled()

        # 2) 校验
        job.set(step="校验安装包完整性", percent=61, message="计算 SHA-256…", force=True)
        size = asset.get("size") or 0
        if size and got != size:
            job.log(f"提示：文件大小 {got} 与 Release 记录 {size} 不一致")
        expected = (asset.get("sha256") or "").lower()
        if expected:
            actual = sha256_file(dest)
            if actual.lower() != expected:
                try:
                    dest.unlink()
                except Exception:
                    pass
                raise LauncherError("安装包 SHA-256 校验失败，文件可能已损坏或被篡改，请重新更新", "CHECKSUM_MISMATCH")
            job.log("SHA-256 校验通过")
        else:
            job.log("未获取到官方 SHA-256（已跳过哈希校验）")
        if job.cancel_event.is_set():
            raise Cancelled()

        # 3) 解压
        job.set(step="解压内核文件", percent=63, message=f"解压 {asset['name']}", force=True)
        staging = self._make_staging("kernel")
        ok = False
        try:
            self._safe_extract(dest, staging, on_progress=lambda frac: job.advance(63 + frac * 13))
            new_root = self._locate_root(staging)
            if not new_root:
                raise LauncherError("安装包结构异常：未找到 serve/ 与 bin/ 目录", "BAD_ARCHIVE")
            exe = new_root / "bin" / ("basalt.exe" if os.name == "nt" else "basalt")
            if not exe.exists():
                raise LauncherError(f"安装包中缺少内核可执行文件 {exe.name}", "BAD_ARCHIVE")

            # 4) 替换
            job.set(step="替换内核文件", percent=78, message="停止写入并保留用户数据（模型 / 配置 / .venv）", force=True)
            uv_before = self._dep_digest(self.kernel_dir)
            swap = self._swap_in(new_root, latest)
            ok = True
        finally:
            rmtree_force(staging)
        if swap["backup"]:
            job.log(f"旧版本已备份：data/backups/{swap['backup']}（可在界面一键回滚）")
        if swap["preserved"]:
            job.log("已保留用户数据：" + "、".join(sorted(swap["preserved"])))
        uv_after = self._dep_digest(self.kernel_dir)
        self.invalidate()

        # 5) 依赖同步（仅当 pyproject / uv.lock 有变化，或环境尚未建立）
        synced = False
        need_sync = (uv_before != uv_after) or (not (self.kernel_dir / ".venv").exists())
        if need_sync:
            job.set(step="同步 Python 依赖（uv sync）", percent=None, message="依赖清单有变化，正在同步…", force=True)
            job.log("检测到依赖清单变化，自动执行 uv sync")
            try:
                synced = self._uv_sync(job, base=80)
            except LauncherError as exc:
                raise LauncherError(f"内核已更新到 v{latest}，但依赖同步失败：{exc}", exc.code) from exc
        else:
            job.log("依赖清单无变化，跳过 uv sync")

        new_ver = self.version_info()
        state = {
            "version": new_ver["version"] or latest,
            "commit": new_ver["commit"],
            "installed_at": time.time(),
            "previous_version": swap["old_version"] if swap["backup"] else "",
            "backup": swap["backup"],
            "source": asset["url"],
        }
        write_json(KERNEL_STATE_FILE, state)
        # 清理下载缓存（安装包较大）
        try:
            dest.unlink()
        except Exception:
            pass
        job.log(f"内核更新完成：v{state['version']}")
        return {"version": state["version"], "previous": swap["old_version"], "backup": swap["backup"],
                "synced": synced, "preserved": swap["preserved"]}

    @staticmethod
    def _dep_digest(kernel_dir: Path) -> str:
        import hashlib

        h = hashlib.sha256()
        for name in ("pyproject.toml", "uv.lock"):
            p = kernel_dir / name
            if p.exists():
                try:
                    h.update(p.read_bytes())
                except Exception:
                    pass
        return h.hexdigest()

    def rollback(self) -> dict:
        """恢复到上一次更新前的内核备份。"""
        state = read_json(KERNEL_STATE_FILE, {}) or {}
        backup_name = state.get("backup") or ""
        if not backup_name:
            raise LauncherError("没有可回滚的内核备份", "NO_BACKUP")
        backup_dir = BACKUPS_DIR / backup_name
        if not backup_dir.is_dir():
            raise LauncherError("备份目录不存在，无法回滚", "NO_BACKUP")
        kernel_dir = self.kernel_dir
        trash = STAGING_DIR / f"kernel-rollback-trash-{int(time.time())}"
        moved_current = False
        moved_backup = False
        preserved: list[str] = []
        try:
            if kernel_dir.exists():
                kernel_dir.rename(trash)
                moved_current = True
            backup_dir.rename(kernel_dir)
            moved_backup = True
            # 当前内核里的用户数据（.venv / models / basalt_config.json 等）带回旧版本
            if moved_current and trash.is_dir():
                restored_entries = {p.name for p in kernel_dir.iterdir()}
                for entry in list(trash.iterdir()):
                    name = entry.name
                    if name in RELEASE_TOP_LEVEL or name in restored_entries:
                        continue
                    shutil.move(str(entry), str(kernel_dir / name))
                    preserved.append(name)
        except Exception as exc:  # noqa: BLE001
            try:
                if moved_backup and (moved_current is False or kernel_dir.exists()):
                    # 还原：把已搬回的用户数据放回 trash，再换回当前内核
                    if moved_current and trash.is_dir() and kernel_dir.exists():
                        for p in list(kernel_dir.iterdir()):
                            if p.name not in RELEASE_TOP_LEVEL and not (trash / p.name).exists():
                                shutil.move(str(p), str(trash / p.name))
                        trash_restore = STAGING_DIR / f"kernel-rollback-restore-{int(time.time())}"
                        kernel_dir.rename(trash_restore)
                        trash.rename(kernel_dir)
                        rmtree_force(trash_restore)
                    elif moved_backup and not moved_current:
                        kernel_dir.rename(backup_dir)
            except Exception:
                pass
            raise LauncherError(f"回滚失败：{exc}（请先停止引擎再重试）", "ROLLBACK_FAILED") from exc
        if trash.exists():
            rmtree_force(trash)
        self.invalidate()
        ver = self.version_info()
        new_state = {
            "version": ver["version"] or state.get("previous_version", ""),
            "commit": ver["commit"],
            "installed_at": time.time(),
            "previous_version": "",
            "backup": "",
            "rolled_back_from": state.get("version", ""),
        }
        write_json(KERNEL_STATE_FILE, new_state)
        return {"version": new_state["version"]}

    # ------------------------------------------------------------ 模型与配置文件

    def _resolve_model(self, name: str) -> Path:
        """把模型名称（相对模型目录，如 Qwen4.basalt 或 sub/x.basalt）解析为真实文件路径。"""
        mdir = self.settings.models_dir
        raw = (name or "").strip().replace("\\", "/")
        if not raw or raw.startswith("/") or ":" in raw or any(part in ("", ".", "..") for part in raw.split("/")):
            raise LauncherError(f"模型名称不合法：{name}", "BAD_MODEL")
        base = mdir.resolve()
        target = (base / raw).resolve()
        try:
            target.relative_to(base)
        except ValueError as exc:
            raise LauncherError(f"模型名称不合法：{name}", "BAD_MODEL") from exc
        if not target.is_file():
            raise LauncherError(f"未找到模型文件：{raw}（模型目录：{mdir}）", "MODEL_NOT_FOUND")
        return target

    def model_max_context(self, path: Path) -> int | None:
        """模型文件原生最大上下文长度（带 (mtime, size) 缓存）。"""
        try:
            st = os.stat(path)
        except OSError:
            return None
        key = os.path.normcase(str(path))
        cached = self._ctx_cache.get(key)
        if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return cached[2]
        mx = scan_model_max_context(path)
        self._ctx_cache[key] = (st.st_mtime_ns, st.st_size, mx)
        return mx

    def _config_entries_by_path(self, cfg: dict) -> dict[str, dict]:
        """config_info() 的模型条目按规范化后的绝对路径索引。"""
        out: dict[str, dict] = {}
        for m in cfg.get("models") or []:
            p = m.get("path")
            if p:
                out.setdefault(os.path.normcase(str(p)), m)
        return out

    def scan_models(self) -> dict:
        """扫描模型目录中的 .basalt 文件。

        每项附带：max_context（读自模型 meta 的原生上限）、context（生效的上下文长度：
        用户选择 → 配置文件中的值 → 模型默认 min(8192, 上限)）。selected 为上次选择
        （或配置中的首个模型 / 列表第一项）。
        """
        mdir = self.settings.models_dir
        cfg = self.config_info()
        first = cfg["models"][0] if cfg.get("models") else None
        active_path = os.path.normcase(first["path"]) if first and first.get("path") else ""
        cfg_ctx_by_path = self._config_entries_by_path(cfg)
        items: list[dict] = []
        error = ""
        if mdir.is_dir():
            try:
                base = mdir.resolve()
                files = [p for p in mdir.rglob("*") if p.is_file() and p.suffix.lower() == ".basalt"]
                for p in sorted(files, key=lambda x: x.as_posix().lower()):
                    try:
                        st = p.stat()
                        abs_p = p.resolve()
                        rel = abs_p.relative_to(base).as_posix()
                    except (OSError, ValueError):
                        continue
                    # 分卷包（NAME-02.basalt …）不作为独立模型显示
                    part_idx = _basalt_part_index(abs_p)
                    if part_idx is not None and part_idx != 0:
                        continue
                    items.append({
                        "name": rel, "label": p.stem, "size": st.st_size, "mtime": st.st_mtime,
                        "path": str(abs_p), "active": bool(active_path) and os.path.normcase(str(abs_p)) == active_path,
                    })
            except Exception as exc:  # noqa: BLE001
                error = f"扫描模型目录失败：{exc}"

        state_data = read_json(MODEL_STATE_FILE, {}) or {}
        stored = str(state_data.get("selected") or "")
        stored_ctx = state_data.get("contexts") if isinstance(state_data.get("contexts"), dict) else {}
        stored_gpu = state_data.get("gpu_configs") if isinstance(state_data.get("gpu_configs"), dict) else {}
        stored_perf = state_data.get("perf_configs") if isinstance(state_data.get("perf_configs"), dict) else {}
        ram_mib = _total_ram_mib()
        names = [m["name"] for m in items]
        selected = stored if stored in names else ""
        if not selected:
            selected = next((m["name"] for m in items if m["active"]), "")
        if not selected and items:
            selected = items[0]["name"]

        for m in items:
            m["selected"] = m["name"] == selected
            abs_path = Path(m["path"])
            mx = self.model_max_context(abs_path)
            cfg_entry = cfg_ctx_by_path.get(os.path.normcase(str(abs_path)))
            cfg_ctx = _context_of_entry(cfg_entry)
            user_ctx = None
            try:
                raw_user = stored_ctx.get(m["name"])
                if raw_user is not None and raw_user != "":
                    user_ctx = int(float(raw_user))
            except (TypeError, ValueError):
                user_ctx = None
            if mx and user_ctx is not None and not (0 < user_ctx <= mx):
                user_ctx = None
            if mx and cfg_ctx is not None and not (0 < cfg_ctx <= mx):
                cfg_ctx = None
            if user_ctx is not None:
                eff, src = user_ctx, "user"
            elif cfg_ctx is not None:
                eff, src = cfg_ctx, "config"
            elif mx:
                eff, src = min(8192, mx), "default"
            else:
                eff, src = None, ""
            m["max_context"] = mx
            m["context"] = eff
            m["context_source"] = src
            # 显卡协同：用户保存的选择 → 配置条目 → 默认单卡 GPU 0
            gpu_eff = None
            saved_g = stored_gpu.get(m["name"])
            if isinstance(saved_g, dict):
                try:
                    glist = _coerce_gpus(saved_g.get("gpu") or [])
                    gmode = _coerce_gpu_mode(saved_g.get("gpu_mode"), len(glist))
                    gshare = _coerce_gpu_share(saved_g.get("gpu_share"), len(glist), gmode)
                    gpu_eff = _effective_gpu(glist, False, gmode, gshare)
                except LauncherError:
                    gpu_eff = None
            if gpu_eff is None and isinstance(cfg_entry, dict) and (cfg_entry.get("gpu") is not None or cfg_entry.get("gpu_all")):
                gpu_eff = _effective_gpu(list(cfg_entry.get("gpu") or []), bool(cfg_entry.get("gpu_all")),
                                         str(cfg_entry.get("gpu_mode") or ""), str(cfg_entry.get("gpu_share") or ""))
            if gpu_eff is None:
                gpu_eff = _effective_gpu([0], False, "", "")
            m.update(gpu_eff)
            # 性能加速：只开放当前模型家族真正支持的项；未保存过时按“智能”预设解析
            family = _model_family(abs_path)
            caps = _perf_caps(family)
            raw_perf = stored_perf.get(m["name"]) if isinstance(stored_perf.get(m["name"]), dict) else None
            perf_profile = str((raw_perf or {}).get("profile") or "smart").strip().lower()
            if perf_profile not in PERF_PROFILES:
                perf_profile = "smart"
            try:
                perf_eff = _resolve_perf(perf_profile, raw_perf, caps, ram_mib)
            except LauncherError:
                perf_profile = "smart"
                perf_eff = _resolve_perf("smart", None, caps, ram_mib)
            # DMTP 不支持分层/张量并行：界面展示与内核实际写入保持一致
            if gpu_eff.get("gpu_mode") in ("split", "tensor") and perf_eff.get("drafter") == "dmtp":
                perf_eff = {**perf_eff, "drafter": "dflash2" if "dflash2" in (caps.get("drafter") or []) else "auto"}
            m["perf"] = {**perf_eff, "profile": perf_profile,
                         "target_context": _perf_target_context(perf_profile, mx),
                         "inherited": raw_perf is None}
            m["perf_caps"] = caps

        selected_item = next((m for m in items if m["name"] == selected), None)
        active_name = next((m["name"] for m in items if m["active"]), "")
        active_g = _effective_gpu(list(first.get("gpu") or []) if first else [],
                                  bool(first.get("gpu_all")) if first else False,
                                  str(first.get("gpu_mode") or "") if first else "",
                                  str(first.get("gpu_share") or "") if first else "")
        return {
            "dir": str(mdir), "exists": mdir.is_dir(), "count": len(items), "models": items,
            "selected": selected, "active": active_name, "active_alias": (first or {}).get("alias", ""),
            "selected_context": selected_item["context"] if selected_item else None,
            "selected_max_context": selected_item["max_context"] if selected_item else None,
            "active_context": _context_of_entry(first) if first else None,
            "active_gpu": active_g["gpu"], "active_gpu_all": active_g["gpu_all"],
            "active_gpu_mode": active_g["gpu_mode"], "active_gpu_share": active_g["gpu_share"],
            "active_perf": (first.get("perf") if first and isinstance(first.get("perf"), dict)
                            else _perf_from_config_entry(None)),
            "configured_ok": bool(first and first.get("exists")),
            "error": error,
        }

    def select_model(self, name: str) -> dict:
        """校验并记住所选模型（仅记录选择，不修改配置文件）。"""
        target = self._resolve_model(name)
        rel = target.relative_to(self.settings.models_dir.resolve()).as_posix()
        data = read_json(MODEL_STATE_FILE, {}) or {}
        if not isinstance(data, dict):
            data = {}
        data["selected"] = rel
        data["updated_at"] = time.time()
        write_json(MODEL_STATE_FILE, data)
        return self.scan_models()

    def select_context(self, name: str, max_context) -> dict:
        """记住某个模型所选上下文长度（校验不超过模型原生上限），不改配置文件。"""
        target = self._resolve_model(name)
        ctx = _coerce_context(max_context)
        if ctx is None:
            raise LauncherError("上下文长度不合法", "BAD_CONTEXT")
        mx = self.model_max_context(target)
        if mx and ctx > mx:
            raise LauncherError(f"上下文长度 {ctx} 超过模型「{target.stem}」的上限 {mx}", "BAD_CONTEXT")
        rel = target.relative_to(self.settings.models_dir.resolve()).as_posix()
        data = read_json(MODEL_STATE_FILE, {}) or {}
        if not isinstance(data, dict):
            data = {}
        contexts = data.get("contexts") if isinstance(data.get("contexts"), dict) else {}
        contexts[rel] = int(ctx)
        data["contexts"] = contexts
        data["updated_at"] = time.time()
        write_json(MODEL_STATE_FILE, data)
        return self.scan_models()

    def select_gpu(self, name: str, gpus, gpu_mode="", gpu_share="") -> dict:
        """记住某个模型的显卡协同配置（不改配置文件，启动/重启时写入）。"""
        target = self._resolve_model(name)
        glist = _coerce_gpus(gpus)
        mode = _coerce_gpu_mode(gpu_mode, len(glist))
        share = _coerce_gpu_share(gpu_share, len(glist), mode)
        rel = target.relative_to(self.settings.models_dir.resolve()).as_posix()
        data = read_json(MODEL_STATE_FILE, {}) or {}
        if not isinstance(data, dict):
            data = {}
        configs = data.get("gpu_configs") if isinstance(data.get("gpu_configs"), dict) else {}
        configs[rel] = {"gpu": glist, "gpu_mode": mode, "gpu_share": share}
        data["gpu_configs"] = configs
        data["updated_at"] = time.time()
        write_json(MODEL_STATE_FILE, data)
        return self.scan_models()

    def select_perf(self, name: str, profile: str, kv=None, ple_io=None, spec=None,
                    drafter=None, max_running=None, conv_cache_mib=None) -> dict:
        """保存某个模型的性能加速配置（不改内核配置，启动/重启时写入）。"""
        target = self._resolve_model(name)
        p = str(profile or "smart").strip().lower()
        if p not in PERF_PROFILES:
            raise LauncherError("加速模式不合法（可选：smart / fast / long / custom）", "BAD_PERF")
        caps = _perf_caps(_model_family(target))
        ram_mib = _total_ram_mib()
        if p == "custom":
            raw = {
                "profile": "custom", "kv": kv, "ple_io": ple_io, "spec": spec,
                "drafter": drafter, "max_running": max_running, "conv_cache_mib": conv_cache_mib,
            }
            eff = _resolve_perf("custom", raw, caps, ram_mib)
            stored = {"profile": "custom", **eff}
        else:
            eff = _resolve_perf(p, None, caps, ram_mib)
            stored = {"profile": p}
        rel = target.relative_to(self.settings.models_dir.resolve()).as_posix()
        data = read_json(MODEL_STATE_FILE, {}) or {}
        if not isinstance(data, dict):
            data = {}
        configs = data.get("perf_configs") if isinstance(data.get("perf_configs"), dict) else {}
        configs[rel] = stored
        data["perf_configs"] = configs
        if p != "custom":
            target_ctx = _perf_target_context(p, self.model_max_context(target))
            if target_ctx:
                contexts = data.get("contexts") if isinstance(data.get("contexts"), dict) else {}
                contexts[rel] = int(target_ctx)
                data["contexts"] = contexts
        data["updated_at"] = time.time()
        write_json(MODEL_STATE_FILE, data)
        return self.scan_models()

    def write_config_for_model(self, name: str, max_context=None, gpu=None, gpu_mode=None,
                               gpu_share=None, perf=None) -> dict:
        """把所选模型写入 basalt_config.json 的 models 首位（启动时预加载该模型）。

        保留配置文件中其它内容（server、engine 以及手动添加的调优项）；同一模型的既有条目
        （含其 kv / max-context 等设置）会原地复用到首位，其余模型条目依次排在其后。
        传入 max_context 时写入该条目的 max-context（校验不超过模型原生上限）。
        """
        target = self._resolve_model(name)
        ctx = _coerce_context(max_context)
        if ctx is not None:
            mx = self.model_max_context(target)
            if mx and ctx > mx:
                raise LauncherError(f"上下文长度 {ctx} 超过模型「{target.stem}」的上限 {mx}", "BAD_CONTEXT")
        glist = gmode = gshare = None
        if gpu is not None:
            glist = _coerce_gpus(gpu)
            gmode = _coerce_gpu_mode(gpu_mode, len(glist))
            gshare = _coerce_gpu_share(gpu_share, len(glist), gmode)
        path = self.settings.config_path
        existed = path.exists()
        cfg: dict = {}
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    raise ValueError("配置根节点不是对象")
                cfg = raw
            except Exception as exc:  # noqa: BLE001
                raise LauncherError(f"配置文件解析失败，无法写入所选模型：{exc}", "CONFIG_INVALID") from exc
        cfg["version"] = 2
        if not isinstance(cfg.get("server"), dict):
            cfg["server"] = {"port": 8080}
        entries = cfg.get("models") if isinstance(cfg.get("models"), list) else []
        target_key = os.path.normcase(str(target))

        def same_file(m: dict) -> bool:
            try:
                mp = Path(str(m.get("model") or ""))
                if not mp.is_absolute():
                    mp = path.parent / mp
                return os.path.normcase(str(mp.resolve())) == target_key
            except Exception:  # noqa: BLE001
                return False

        try:
            rel = os.path.relpath(str(target), str(path.parent))
        except ValueError:  # 跨盘符时退回绝对路径
            rel = str(target)
        rel = rel.replace("\\", "/")

        entry = None
        others: list[dict] = []
        for m in entries:
            if not isinstance(m, dict) or not m.get("model"):
                continue
            if entry is None and same_file(m):
                entry = dict(m)
                entry["model"] = rel
            else:
                others.append(m)
        if entry is None:
            entry = {"model": rel}
        if not entry.get("alias"):
            # 固定对外 API 的模型 ID（/v1/models 的 id = alias），便于复制给其它智能体并保持稳定
            entry["alias"] = api_alias_for(target, [m.get("alias") for m in others if isinstance(m, dict)])
        if ctx is not None:
            entry["max-context"] = int(ctx)
            entry.pop("context", None)
        if glist is not None:
            entry["gpu"] = ",".join(str(i) for i in glist)
            if gmode:
                entry["gpu-mode"] = gmode
                if gshare:
                    entry["gpu-share"] = gshare
                else:
                    entry.pop("gpu-share", None)
            else:
                entry.pop("gpu-mode", None)
                entry.pop("gpu-share", None)
        # 性能加速：把生效策略写入模型条目；auto 字段移除，恢复内核默认
        perf_raw = perf if isinstance(perf, dict) else None
        if perf_raw is None:
            state_data = read_json(MODEL_STATE_FILE, {}) or {}
            stored_perf = state_data.get("perf_configs") if isinstance(state_data.get("perf_configs"), dict) else {}
            try:
                model_rel = target.relative_to(self.settings.models_dir.resolve()).as_posix()
            except Exception:  # noqa: BLE001
                model_rel = ""
            perf_raw = stored_perf.get(model_rel) if isinstance(stored_perf.get(model_rel), dict) else None
        perf_profile = str((perf_raw or {}).get("profile") or "smart").strip().lower()
        if perf_profile not in PERF_PROFILES:
            perf_profile = "smart"
        caps = _perf_caps(_model_family(target))
        perf_eff = _resolve_perf(perf_profile, perf_raw, caps, _total_ram_mib())
        # DMTP 不支持分层/张量并行，按 GPU 模式自动降级，避免内核拒绝启动
        perf_drafter = perf_eff.get("drafter") or "auto"
        if gmode in ("split", "tensor") and perf_drafter == "dmtp":
            perf_drafter = "dflash2" if "dflash2" in (caps.get("drafter") or []) else "auto"
        if perf_eff.get("kv") and perf_eff["kv"] != "auto":
            entry["kv"] = perf_eff["kv"]
        else:
            entry.pop("kv", None)
        if perf_eff.get("ple_io") and perf_eff["ple_io"] != "auto":
            entry["ple-io"] = perf_eff["ple_io"]
        else:
            entry.pop("ple-io", None)
        if perf_eff.get("spec") == "off":
            entry["spec"] = 0
        else:
            entry.pop("spec", None)
        if perf_drafter != "auto":
            entry["drafter"] = perf_drafter
        else:
            entry.pop("drafter", None)
        if int(perf_eff.get("max_running") or 1) > 1:
            entry["max-running"] = int(perf_eff["max_running"])
        else:
            entry.pop("max-running", None)
        if int(perf_eff.get("conv_cache_mib") or 0) > 0:
            entry["conversation-cache-mib"] = int(perf_eff["conv_cache_mib"])
        else:
            entry.pop("conversation-cache-mib", None)
        cfg["models"] = [entry] + others
        write_json(path, cfg)
        return {"path": str(path), "name": name, "model": rel, "count": len(cfg["models"]),
                "created": not existed, "max_context": entry.get("max-context"),
                "gpu": entry.get("gpu", ""), "gpu_mode": entry.get("gpu-mode", ""),
                "gpu_share": entry.get("gpu-share", ""),
                "perf": {**perf_eff, "profile": perf_profile, "drafter": perf_drafter}}

    def init_config(self, overwrite: bool = False) -> dict:
        path = self.settings.config_path
        if path.exists() and not overwrite:
            return {"created": False, "path": str(path)}
        port = 8080
        if path.exists():
            old = self.config_info()
            port = int(old.get("port") or 8080)
        scan = self.scan_models()
        chosen = next((m for m in scan["models"] if m["name"] == scan["selected"]), None)
        models = []
        if chosen:
            try:
                rel = os.path.relpath(chosen["path"], str(path.parent))
            except ValueError:
                rel = chosen["path"]
            entry = {"model": rel.replace("\\", "/")}
            try:
                entry["alias"] = api_alias_for(Path(chosen["path"]))
            except Exception:  # noqa: BLE001
                pass
            if chosen.get("context"):
                entry["max-context"] = int(chosen["context"])
            models.append(entry)
        cfg = {"version": 2, "models": models, "server": {"port": port}}
        write_json(path, cfg)
        return {"created": True, "path": str(path), "models": len(models), "overwritten": overwrite,
                "model": models[0]["model"] if models else "", "models_dir": scan["dir"]}
