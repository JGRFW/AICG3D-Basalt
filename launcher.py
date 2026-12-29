#!/usr/bin/env python3
"""AICG3D-Basalt 启动器入口。

用法：
    python launcher.py             正常启动（仅使用内置无边框窗口，不会自动打开浏览器）
    python launcher.py --browser   显式用系统默认浏览器打开界面（仅调试用）
    python launcher.py --port 8765 指定本地服务端口（默认随机空闲端口）

仅依赖 Python 3.10+ 标准库；pywebview 为窗口组件（发布版 exe 已内置）。
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if not getattr(sys, "frozen", False) and str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import util as U  # noqa: E402


def setup_logging() -> logging.Logger:
    U.ensure_dirs()
    logfile = U.LOGS_DIR / "launcher.log"
    try:
        if logfile.exists() and logfile.stat().st_size > 3 * 1024 * 1024:
            old = logfile.with_name("launcher.old.log")
            if old.exists():
                old.unlink()
            logfile.rename(old)
    except Exception:
        pass
    handlers: list[logging.Handler] = []
    try:
        handlers.append(logging.FileHandler(logfile, encoding="utf-8"))
    except Exception:
        pass
    if sys.stderr is not None and not os.environ.get("AICG3D_BASALT_QUIET"):
        try:
            handlers.append(logging.StreamHandler())
        except Exception:
            pass
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handlers or None)
    return logging.getLogger("launcher")


def existing_instance_url() -> str | None:
    rt = U.read_json(U.RUNTIME_FILE, {}) or {}
    try:
        pid = int(rt.get("pid") or 0)
        port = int(rt.get("port") or 0)
    except Exception:
        return None
    if not pid or not port or pid == os.getpid() or not U.pid_alive(pid):
        return None
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/api/ping", timeout=1.5) as resp:
            import json

            data = json.loads(resp.read().decode("utf-8", "replace"))
            if data.get("ok") and int(data.get("pid") or 0) == pid:
                return f"http://127.0.0.1:{port}/"
    except Exception:
        return None
    return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="AICG3D-Basalt", description="AICG3D-Basalt 启动控制台")
    parser.add_argument("--port", type=int, default=0, help="本地界面服务端口（默认随机）")
    parser.add_argument("--restart", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--browser", action="store_true", help="强制使用默认浏览器显示界面")
    args = parser.parse_args(argv)

    log = setup_logging()
    prefer = "browser" if args.browser else "auto"

    # 单实例：已有启动器在运行 → 直接开窗附着到它，不重复起服务
    if not args.restart:
        url = existing_instance_url()
        if url:
            log.info("检测到已运行的实例：%s，直接打开窗口", url)
            from app.window import WindowOpenError, message_box, open_window

            try:
                open_window(url, prefer=prefer)
            except WindowOpenError as exc:
                log.error("打开窗口失败：%s", exc)
                message_box(str(exc), "AICG3D-Basalt 无法创建窗口", error=True)
                return 1
            return 0

    prev_runtime = U.read_json(U.RUNTIME_FILE, {}) or {}
    from app.app import App
    from app.server import start_server_thread
    from app.window import WindowOpenError, message_box, open_window

    app = App()
    try:
        start_server_thread(app, args.port)
    except OSError as exc:
        log.warning("端口 %s 不可用（%s），改用随机端口", args.port, exc)
        start_server_thread(app, 0)
    log.info("启动器服务已就绪：http://127.0.0.1:%s/", app.port)

    if not args.restart:
        try:
            app.try_adopt_engine(prev_runtime)
        except Exception:
            log.exception("接管引擎失败")
    app.write_runtime()
    url = f"http://127.0.0.1:{app.port}/"
    code = 0
    try:
        mode = open_window(url, prefer=prefer)
        log.info("窗口已打开（模式：%s），窗口关闭后退出", mode)
    except WindowOpenError as exc:
        log.error("打开窗口失败：%s", exc)
        message_box(str(exc), "AICG3D-Basalt 无法创建窗口", error=True)
        code = 1
    except Exception as exc:  # noqa: BLE001
        log.exception("打开窗口失败")
        message_box(f"启动界面窗口时出错：{exc}", "AICG3D-Basalt", error=True)
        code = 1
    finally:
        app.shutdown()
        log.info("启动器已退出")
    return code


if __name__ == "__main__":
    try:
        import multiprocessing

        multiprocessing.freeze_support()
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
