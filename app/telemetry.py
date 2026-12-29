"""本机资源遥测：GPU 利用率 / 显存 / 功耗 / 温度、系统内存与 CPU、引擎进程树占用、本机其它占用。

仅依赖标准库与系统自带工具：
- GPU：nvidia-smi（--query-gpu 与 --query-compute-apps）
- 内存 / CPU：kernel32（GlobalMemoryStatusEx / GetSystemTimes）
- 进程树与进程内存：kernel32 + psapi（CreateToolhelp32Snapshot / GetProcessMemoryInfo）
非 Windows 或调用失败时优雅降级，不抛异常。
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import threading
import time

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_CACHE_TTL = 1.0          # 秒：同一时刻的并发请求复用采样结果
_NSMI_TIMEOUT = 2.5       # 秒：nvidia-smi 单次调用超时

GPU_FIELDS = (
    "index", "name", "utilization.gpu", "utilization.memory",
    "memory.used", "memory.total", "power.draw", "power.limit", "temperature.gpu",
)

# ---------------------------------------------------------------------- Windows 结构体

if os.name == "nt":
    from ctypes import wintypes as wt

    class _MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wt.DWORD),
            ("dwMemoryLoad", wt.DWORD),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("cb", wt.DWORD),
            ("PageFaultCount", wt.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wt.DWORD),
            ("cntUsage", wt.DWORD),
            ("th32ProcessID", wt.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wt.DWORD),
            ("cntThreads", wt.DWORD),
            ("th32ParentProcessID", wt.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wt.DWORD),
            ("szExeFile", wt.WCHAR * 260),
        ]

    class _FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wt.DWORD), ("dwHighDateTime", wt.DWORD)]

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _psapi = ctypes.WinDLL("psapi", use_last_error=True)
    _k32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_MEMORYSTATUSEX)]
    _k32.GlobalMemoryStatusEx.restype = wt.BOOL
    _k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    _k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
    _k32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _k32.Process32FirstW.restype = wt.BOOL
    _k32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _k32.Process32NextW.restype = wt.BOOL
    _k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    _k32.OpenProcess.restype = wt.HANDLE
    _k32.CloseHandle.argtypes = [wt.HANDLE]
    _k32.CloseHandle.restype = wt.BOOL
    _k32.GetSystemTimes.argtypes = [ctypes.POINTER(_FILETIME), ctypes.POINTER(_FILETIME), ctypes.POINTER(_FILETIME)]
    _k32.GetSystemTimes.restype = wt.BOOL
    _psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESS_MEMORY_COUNTERS), wt.DWORD]
    _psapi.GetProcessMemoryInfo.restype = wt.BOOL

    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _TH32CS_SNAPPROCESS = 0x00000002


def _num(text) -> float | None:
    """把 nvidia-smi 的数值字段转为 float；[N/A]、[Not Supported] 等返回 None。"""
    if text is None:
        return None
    s = str(text).strip()
    if not s or s.startswith("[") or s.lower() in ("n/a", "none"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _fmt_gpu_field(field: str, raw: str) -> float | None:
    s = (raw or "").strip()
    if field == "name" or field == "index":
        return None
    # 有些驱动会在数值后附带单位
    s = s.replace("MiB", "").replace("W", "").replace("C", "").replace("%", "").strip()
    return _num(s)


# ---------------------------------------------------------------------- 系统信息


def system_memory() -> dict:
    """返回物理内存 / 提交内存 / 页面文件（单位 MiB）与使用率。"""
    if os.name != "nt":
        return {}
    try:
        st = _MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if not _k32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return {}
        mib = 1024.0 * 1024.0
        total = st.ullTotalPhys / mib
        avail = st.ullAvailPhys / mib
        used = max(0.0, total - avail)
        pf_total = st.ullTotalPageFile / mib
        pf_avail = st.ullAvailPageFile / mib
        return {
            "ram_total_mib": round(total, 1),
            "ram_used_mib": round(used, 1),
            "ram_avail_mib": round(avail, 1),
            "ram_percent": round(used / total * 100.0, 1) if total else 0.0,
            "commit_total_mib": round(pf_total, 1),
            "commit_used_mib": round(max(0.0, pf_total - pf_avail), 1),
        }
    except Exception:
        return {}


def _process_table() -> dict[int, tuple[int, str]]:
    """返回 {pid: (ppid, exe_name)}；失败返回空字典。"""
    if os.name != "nt":
        return {}
    table: dict[int, tuple[int, str]] = {}
    snap = _k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == _INVALID_HANDLE_VALUE:
        return table
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        ok = _k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            table[int(entry.th32ProcessID)] = (int(entry.th32ParentProcessID), str(entry.szExeFile))
            ok = _k32.Process32NextW(snap, ctypes.byref(entry))
    except Exception:
        pass
    finally:
        try:
            _k32.CloseHandle(snap)
        except Exception:
            pass
    return table


def process_tree(root_pid: int) -> list[tuple[int, str]]:
    """root_pid 及其所有子孙进程 [(pid, exe_name)]。"""
    if os.name != "nt" or not root_pid or root_pid <= 0:
        return []
    table = _process_table()
    if root_pid not in table:
        return []
    children: dict[int, list[int]] = {}
    for pid, (ppid, _name) in table.items():
        if pid != ppid:
            children.setdefault(ppid, []).append(pid)
    out: list[tuple[int, str]] = []
    seen: set[int] = set()
    stack = [int(root_pid)]
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        if pid in table:
            out.append((pid, table[pid][1]))
        stack.extend(children.get(pid, ()))
    return out


def process_ram_mib(pid: int) -> float:
    """进程工作集（MiB）；失败返回 0。"""
    if os.name != "nt":
        return 0.0
    handle = _k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return 0.0
    try:
        pmc = _PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(_PROCESS_MEMORY_COUNTERS)
        if not _psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
            return 0.0
        return float(pmc.WorkingSetSize) / (1024.0 * 1024.0)
    except Exception:
        return 0.0
    finally:
        try:
            _k32.CloseHandle(handle)
        except Exception:
            pass


def _filetime_to_int(ft: "_FILETIME") -> int:
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


# ---------------------------------------------------------------------- 遥测器


class Telemetry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last: dict | None = None
        self._last_ts = 0.0
        self._cpu_prev: tuple[int, int, int] | None = None  # (idle, kernel, user)
        self._cpu_pct: float | None = None
        self._nsmi_missing_until = 0.0

    # ------------------------------------------------------------ nvidia-smi

    def _run_nsmi(self, args: list[str]) -> list[list[str]] | None:
        """执行 nvidia-smi 并解析 CSV 输出；不可用时返回 None 并短暂缓存失败状态。"""
        if self._nsmi_missing_until > time.time():
            return None
        try:
            proc = subprocess.run(
                ["nvidia-smi", *args], capture_output=True, timeout=_NSMI_TIMEOUT,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception:
            self._nsmi_missing_until = time.time() + 60
            return None
        if proc.returncode != 0:
            err = (proc.stderr or b"").lower()
            if proc.returncode in (9009, 127) or b"not recognized" in err or b"no such file" in err:
                self._nsmi_missing_until = time.time() + 60
            return None
        text = (proc.stdout or b"").decode("utf-8", "replace")
        rows = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            rows.append([cell.strip() for cell in line.split(",")])
        return rows

    def _sample_gpu(self) -> dict:
        base = {
            "available": False, "index": 0, "name": "", "count": 0,
            "util": None, "mem_util": None, "mem_used_mib": None, "mem_total_mib": None,
            "power_w": None, "power_limit_w": None, "temp_c": None, "error": "",
        }
        if self._nsmi_missing_until > time.time():
            base["error"] = "未检测到 nvidia-smi"
            return base
        query = "index,name,utilization.gpu,utilization.memory,memory.used,memory.total,power.draw,power.limit,temperature.gpu"
        rows = self._run_nsmi([f"--query-gpu={query}", "--format=csv,noheader,nounits"])
        if not rows:
            base["error"] = "未检测到 NVIDIA 显卡或驱动未响应"
            return base
        base["count"] = len(rows)
        row = rows[0]
        if len(row) < len(GPU_FIELDS):
            row = row + [""] * (len(GPU_FIELDS) - len(row))
        base["available"] = True
        try:
            base["index"] = int(_num(row[0]) or 0)
        except Exception:
            base["index"] = 0
        base["name"] = row[1] or "NVIDIA GPU"
        base["util"] = _fmt_gpu_field("utilization.gpu", row[2])
        base["mem_util"] = _fmt_gpu_field("utilization.memory", row[3])
        base["mem_used_mib"] = _fmt_gpu_field("memory.used", row[4])
        base["mem_total_mib"] = _fmt_gpu_field("memory.total", row[5])
        base["power_w"] = _fmt_gpu_field("power.draw", row[6])
        base["power_limit_w"] = _fmt_gpu_field("power.limit", row[7])
        base["temp_c"] = _fmt_gpu_field("temperature.gpu", row[8])
        return base

    def _sample_compute_apps(self) -> list[dict]:
        rows = self._run_nsmi(["--query-compute-apps=pid,process_name,used_memory", "--format=csv,noheader,nounits"])
        apps: list[dict] = []
        for row in rows or []:
            if len(row) < 3:
                continue
            try:
                pid = int(_num(row[0]) or 0)
            except Exception:
                continue
            mem = _fmt_gpu_field("memory.used", row[2]) or 0.0
            apps.append({"pid": pid, "name": os.path.basename(row[1].strip().strip('"')) if row[1] else "", "vram_mib": mem})
        return apps

    # ------------------------------------------------------------ CPU

    def _sample_cpu(self) -> float | None:
        if os.name != "nt":
            return None
        try:
            idle, kernel, user = _FILETIME(), _FILETIME(), _FILETIME()
            if not _k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                return None
            cur = (_filetime_to_int(idle), _filetime_to_int(kernel), _filetime_to_int(user))
            prev = self._cpu_prev
            self._cpu_prev = cur
            if prev is None:
                return None
            d_idle = cur[0] - prev[0]
            d_kernel = cur[1] - prev[1]
            d_user = cur[2] - prev[2]
            total = d_kernel + d_user
            if total <= 0:
                return self._cpu_pct
            busy = max(0, total - d_idle)
            pct = max(0.0, min(100.0, busy / total * 100.0))
            self._cpu_pct = round(pct, 1)
            return self._cpu_pct
        except Exception:
            return None

    # ------------------------------------------------------------ 采样入口

    def sample(self, engine_pid: int | None = None, running: bool = False, force: bool = False) -> dict:
        now = time.time()
        with self._lock:
            cached = self._last
            # 引擎 pid 变化时（启动/停止）立即重新采样，不复用旧结果
            same_pid = cached is not None and int(cached.get("engine", {}).get("pid") or 0) == int(engine_pid or 0)
            if not force and cached is not None and same_pid and now - self._last_ts < _CACHE_TTL:
                return cached

            gpu = self._sample_gpu()
            mem = system_memory()
            cpu = self._sample_cpu()

            tree = process_tree(engine_pid) if engine_pid else []
            tree_pids = {pid for pid, _name in tree}
            tree_ram = 0.0
            for pid, _name in tree:
                tree_ram += process_ram_mib(pid)

            apps = self._sample_compute_apps() if gpu["available"] else []
            engine_vram = 0.0
            engine_apps = []
            other_apps = []
            for app in apps:
                if app["vram_mib"] <= 0:
                    continue
                if app["pid"] in tree_pids:
                    engine_vram += app["vram_mib"]
                    engine_apps.append(app)
                else:
                    other_apps.append(app)
            other_apps.sort(key=lambda a: a["vram_mib"], reverse=True)
            vram_attributed = bool(tree_pids) and bool(engine_apps)

            gpu_used = gpu.get("mem_used_mib") or 0.0
            others_vram = max(0.0, gpu_used - engine_vram)
            sys_used = mem.get("ram_used_mib") or 0.0
            others_ram = max(0.0, sys_used - tree_ram)

            result = {
                "ts": round(now, 3),
                "gpu": gpu,
                "engine": {
                    "pid": int(engine_pid or 0), "running": bool(running and engine_pid),
                    "pids": sorted(tree_pids), "proc_count": len(tree_pids),
                    "vram_mib": round(engine_vram, 1), "ram_mib": round(tree_ram, 1),
                    "vram_attributed": vram_attributed,
                    "names": sorted({name for _pid, name in tree})[:6],
                },
                "system": {
                    "ram_total_mib": mem.get("ram_total_mib"),
                    "ram_used_mib": mem.get("ram_used_mib"),
                    "ram_avail_mib": mem.get("ram_avail_mib"),
                    "ram_percent": mem.get("ram_percent"),
                    "commit_total_mib": mem.get("commit_total_mib"),
                    "commit_used_mib": mem.get("commit_used_mib"),
                    "cpu_percent": cpu,
                },
                "others": {
                    "vram_mib": round(others_vram, 1),
                    "ram_mib": round(others_ram, 1),
                    "apps": [{"pid": a["pid"], "name": a["name"], "vram_mib": round(a["vram_mib"], 1)}
                             for a in other_apps[:6]],
                },
            }
            self._last = result
            self._last_ts = now
            return result
