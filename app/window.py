"""窗口承载：优先 pywebview 无边框原生窗口（WebView2），其次 Edge/Chrome 应用模式，最后默认浏览器。"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

from .util import DATA_DIR

log = logging.getLogger("window")

WINDOW_TITLE = "AICG3D-Basalt"
WIDTH, HEIGHT = 1280, 860
MIN_W, MIN_H = 1040, 700
BG = "#05070a"


class WindowOpenError(Exception):
    pass


class WindowApi:
    """暴露给前端的窗口控制（pywebview js_api）。"""

    def __init__(self):
        self.window = None
        self._max = False

    def win_minimize(self):
        try:
            self.window.minimize()
        except Exception:
            pass
        return True

    def win_maximize(self):
        try:
            if self._max:
                self.window.restore()
                self._max = False
            else:
                self.window.maximize()
                self._max = True
        except Exception:
            pass
        return self._max

    def win_close(self):
        try:
            self.window.destroy()
        except Exception:
            pass
        return True

    def open_external(self, url: str):
        try:
            if isinstance(url, str) and url.startswith(("http://", "https://")):
                webbrowser.open(url)
        except Exception:
            pass
        return True


def _run_pywebview(webview, url: str) -> str:
    api = WindowApi()
    try:
        window = webview.create_window(
            WINDOW_TITLE, url, js_api=api, width=WIDTH, height=HEIGHT, min_size=(MIN_W, MIN_H),
            frameless=True, easy_drag=True, background_color=BG, text_select=False, confirm_close=False,
        )
    except Exception as exc:  # noqa: BLE001
        raise WindowOpenError(f"create_window: {exc}") from exc
    api.window = window
    try:
        webview.start(gui="edgechromium", private_mode=False, storage_path=str(DATA_DIR / "webview"))
        return "pywebview"
    except Exception as exc:  # noqa: BLE001
        raise WindowOpenError(f"webview.start: {exc}") from exc


def _find_app_browser() -> str | None:
    if os.name != "nt":
        return None
    env = os.environ
    roots = [
        Path(env.get("PROGRAMFILES(X86)", "C:/Program Files (x86)")),
        Path(env.get("PROGRAMFILES", "C:/Program Files")),
        Path(env.get("LOCALAPPDATA", "")),
    ]
    rels = [
        ("Microsoft", "Edge", "Application", "msedge.exe"),
        ("Google", "Chrome", "Application", "chrome.exe"),
    ]
    for root in roots:
        for rel in rels:
            p = root.joinpath(*rel)
            try:
                if p.is_file():
                    return str(p)
            except Exception:
                continue
    return None


def _run_app_browser(url: str) -> bool:
    exe = _find_app_browser()
    if not exe:
        return False
    profile = DATA_DIR / "app-window"
    profile.mkdir(parents=True, exist_ok=True)
    args = [
        exe, f"--app={url}", f"--user-data-dir={profile}", f"--window-size={WIDTH},{HEIGHT}",
        "--no-first-run", "--no-default-browser-check", "--disable-features=msEdgeSidebarV2,msEdgeSplitScreen",
    ]
    try:
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    except Exception as exc:  # noqa: BLE001
        log.warning("启动应用窗口失败: %s", exc)
        return False
    try:
        proc.wait()
    except KeyboardInterrupt:
        pass
    return True


def open_window(url: str, *, prefer: str = "auto") -> str:
    """打开启动器界面并阻塞到窗口关闭。返回使用的模式。"""
    if prefer != "browser":
        try:
            import webview  # type: ignore

            return _run_pywebview(webview, url)
        except WindowOpenError as exc:
            log.warning("pywebview 不可用，回退到浏览器窗口: %s", exc)
        except ImportError:
            log.info("未安装 pywebview，使用浏览器窗口模式")
        except Exception as exc:  # noqa: BLE001
            log.warning("pywebview 启动失败，回退到浏览器窗口: %s", exc)
        if _run_app_browser(url):
            return "app-browser"
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        while True:
            time.sleep(0.8)
    except KeyboardInterrupt:
        pass
    return "browser"
