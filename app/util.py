"""路径常量与小工具。

所有运行时数据都落在启动器根目录的 data/ 下，内核落在 kernel/ 下，
这样界面更新替换 app/ 与 ui/ 时不会碰到用户数据。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

# 打包成 exe（PyInstaller）后：用户数据与可替换界面放在 exe 同目录（ROOT），
# 内置只读资源放在一次性解包目录（BUNDLE_DIR = sys._MEIPASS）。
FROZEN = bool(getattr(sys, "frozen", False))


def _frozen_root(exe_dir: Path) -> Path:
    """确定 exe 模式的运行时根目录。

    默认就是 exe 所在目录；但如果 exe 位于源码仓库的 ``dist/`` 目录下，
    而上一级目录是完整的控制台目录（有 models/，以及 kernel/、ui/ 或 launcher.py），
    则使用上一级目录，避免把内核、数据和模型隔离在 dist/ 里导致「扫描不到模型」。
    """
    try:
        if exe_dir.name.lower() == "dist":
            parent = exe_dir.parent
            if parent != exe_dir and (parent / "models").is_dir() and (
                (parent / "kernel").is_dir()
                or (parent / "launcher.py").is_file()
                or (parent / "ui" / "index.html").is_file()
            ):
                return parent
    except Exception:
        pass
    return exe_dir


if FROZEN:
    ROOT = _frozen_root(Path(sys.executable).resolve().parent)
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", ROOT))
else:
    ROOT = Path(__file__).resolve().parent.parent
    BUNDLE_DIR = ROOT
BUNDLE_UI_DIR = BUNDLE_DIR / "ui"
# 界面文件优先用外置 ui/（界面自更新写入此处），没有则用内置资源
UI_DIR = ROOT / "ui" if ((not FROZEN) or (ROOT / "ui" / "index.html").is_file()) else BUNDLE_UI_DIR
DATA_DIR = ROOT / "data"
LOGS_DIR = DATA_DIR / "logs"
DOWNLOADS_DIR = DATA_DIR / "downloads"
STAGING_DIR = DATA_DIR / "staging"
BACKUPS_DIR = DATA_DIR / "backups"
SETTINGS_FILE = DATA_DIR / "settings.json"
UI_STATE_FILE = DATA_DIR / "ui_state.json"
KERNEL_STATE_FILE = DATA_DIR / "kernel_state.json"
MODEL_STATE_FILE = DATA_DIR / "model_state.json"
RUNTIME_FILE = DATA_DIR / "runtime.json"
VERSION_FILE = ROOT / "version.json"


def version_file() -> Path:
    """版本信息文件：exe 模式下同目录有外置 version.json（界面更新写入）时优先用它。"""
    if FROZEN:
        ext = ROOT / "version.json"
        if ext.is_file():
            return ext
        return BUNDLE_DIR / "version.json"
    return VERSION_FILE


def ensure_dirs() -> None:
    for d in (DATA_DIR, LOGS_DIR, DOWNLOADS_DIR, STAGING_DIR, BACKUPS_DIR):
        d.mkdir(parents=True, exist_ok=True)


def read_json(path: Path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json(path: Path, data) -> None:
    """原子写入 JSON（先写临时文件再替换）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


# ---------------------------------------------------------------- 版本号

def parse_version(text: str):
    """'v0.12.0' / '1.0.0-beta.2' -> (0, 12, 0)。解析失败返回 ()。"""
    if not text:
        return ()
    s = str(text).strip().lstrip("vV")
    main = s.split("-", 1)[0].split("+", 1)[0]
    parts = []
    for piece in main.split("."):
        num = ""
        for ch in piece:
            if ch.isdigit():
                num += ch
            else:
                break
        if not num:
            break
        parts.append(int(num))
    return tuple(parts)


def cmp_version(a: str, b: str) -> int:
    """a > b 返回 1，相等 0，小于 -1。"""
    pa, pb = parse_version(a), parse_version(b)
    if not pa or not pb:
        sa, sb = str(a or "").strip().lstrip("vV"), str(b or "").strip().lstrip("vV")
        return (sa > sb) - (sa < sb)
    n = max(len(pa), len(pb))
    pa = pa + (0,) * (n - len(pa))
    pb = pb + (0,) * (n - len(pb))
    return (pa > pb) - (pa < pb)


def current_launcher_info() -> dict:
    data = read_json(version_file(), {}) or {}
    return {
        "name": data.get("name") or "AICG3D-Basalt",
        "version": str(data.get("version") or "0.0.0"),
        "repo": data.get("repo") or "",
        "kernel_repo": data.get("kernel_repo") or "jesdga95/basalt",
    }


# ---------------------------------------------------------------- 进程/文件工具

def pid_alive(pid: int) -> bool:
    """仅查询进程是否存活（Windows 下不用 os.kill，避免误杀）。"""
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                return False
            try:
                code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def kill_tree(pid: int) -> None:
    """结束进程及其子进程（basalt.exe serve 会拉起 Python 子进程）。"""
    if not pid:
        return
    if os.name == "nt":
        creation = 0x08000000  # CREATE_NO_WINDOW
        try:
            import subprocess

            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creation,
                timeout=15,
                check=False,
            )
            return
        except Exception:
            pass
    try:
        os.kill(pid, 9)
    except Exception:
        pass


def sha256_file(path: Path, chunk: int = 1024 * 1024) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            buf = f.read(chunk)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def dir_signature(path: Path, extra_files=()) -> str:
    """目录内容指纹，用来判断后端代码是否变动（决定界面更新后是否需要重启）。"""
    import hashlib

    h = hashlib.sha256()
    entries = []
    if path.exists():
        for p in sorted(path.rglob("*")):
            if "__pycache__" in p.parts or p.suffix in (".pyc", ".pyo"):
                continue
            if p.is_file():
                entries.append(p)
    for f in extra_files:
        fp = Path(f)
        if fp.is_file():
            entries.append(fp)
    for p in entries:
        try:
            st = p.stat()
            h.update(str(p.relative_to(ROOT)).encode("utf-8", "replace"))
            h.update(str(st.st_size).encode())
            h.update(str(int(st.st_mtime_ns)).encode())
        except Exception:
            continue
    return h.hexdigest()


def rmtree_force(path, attempts: int = 5, delay: float = 0.35) -> bool:
    """删除目录：处理只读文件与 Windows 句柄延迟释放（重试几次）。"""
    import stat

    p = Path(path)
    if not p.exists():
        return True

    def onerror(func, target, exc_info):
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except Exception:
            pass

    for _ in range(attempts):
        try:
            shutil.rmtree(p, onerror=onerror)
        except Exception:
            pass
        if not p.exists():
            return True
        time.sleep(delay)
    return not p.exists()


def decode_bytes(data: bytes) -> str:
    """子进程输出可能是 UTF-8，也可能是中文 Windows 的 GBK；依次尝试，保证不抛异常。"""
    if isinstance(data, str):
        return data
    for enc in ("utf-8", "gb18030"):
        try:
            return data.decode(enc)
        except Exception:
            continue
    return data.decode("utf-8", "replace")


def human_size(num) -> str:
    try:
        n = float(num)
    except Exception:
        return "-"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(n)} {unit}"
            return f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} TB"


def find_uv(configured: str = "") -> str | None:
    """定位 uv 可执行文件。configured 优先，其次软件自带 bin/uv.exe（含 EXE 内置），再到 PATH 与常见安装位置。"""
    if configured:
        p = Path(configured).expanduser()
        if not p.is_absolute():
            local = ROOT / p
            if local.is_file():
                return str(local)
        if p.is_file():
            return str(p)
    local_candidates = [
        ROOT / "bin" / "uv.exe",
        ROOT / "bin" / "uv",
        BUNDLE_DIR / "bin" / "uv.exe",
        BUNDLE_DIR / "bin" / "uv",
    ]
    for c in local_candidates:
        try:
            if c.is_file():
                return str(c)
        except Exception:
            continue
    which = shutil.which("uv")
    if which:
        return which
    home = Path.home()
    candidates = [
        home / ".local" / "bin" / "uv.exe",
        home / ".cargo" / "bin" / "uv.exe",
        home / ".local" / "bin" / "uv",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "uv" / "uv.exe",
        Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "uv" / "uv.exe",
        Path(os.environ.get("USERPROFILE", "")) / ".bun" / "bin" / "uv.exe",
    ]
    for c in candidates:
        try:
            if c.is_file():
                return str(c)
        except Exception:
            continue
    return None


class Throttle:
    """简单的节流器：同一 key 在 interval 秒内只放行一次。"""

    def __init__(self, interval: float = 0.15):
        self.interval = interval
        self._last = {}
        self._lock = threading.Lock()

    def ready(self, key: str = "default") -> bool:
        now = time.time()
        with self._lock:
            last = self._last.get(key, 0.0)
            if now - last >= self.interval:
                self._last[key] = now
                return True
            return False
