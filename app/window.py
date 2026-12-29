"""窗口承载：只使用 pywebview 无边框原生窗口（WebView2），不再自动拉起系统浏览器或浏览器弹窗。

只有显式传入 prefer="browser"（launcher.py --browser）时才会用系统默认浏览器打开；
界面内“打开浏览器”按钮是通过独立接口显式触发的，不属于自动行为。
"""
from __future__ import annotations

import logging
import os
import sys
import time
import webbrowser

from .util import DATA_DIR

log = logging.getLogger("window")

WINDOW_TITLE = "AICG3D-Basalt"
WIDTH, HEIGHT = 1280, 860
MIN_W, MIN_H = 1040, 700
BG = "#05070a"


class WindowOpenError(Exception):
    pass


def message_box(text: str, title: str = WINDOW_TITLE, *, error: bool = False) -> None:
    """原生消息框（无控制台窗口时也能把错误告知用户）。"""
    if os.name == "nt":
        try:
            import ctypes

            flags = (0x10 if error else 0x40) | 0x40000  # MB_ICONERROR / MB_ICONINFORMATION | MB_TOPMOST
            ctypes.windll.user32.MessageBoxW(None, str(text), str(title), flags)
            return
        except Exception:
            pass
    try:
        print(f"[{title}] {text}", file=sys.stderr)
    except Exception:
        pass


class WindowApi:
    """暴露给前端的窗口控制（pywebview js_api）。"""

    def __init__(self):
        # 注意：不要用公开属性保存窗口对象——pywebview 会把 js_api 的所有公开属性
        # 递归暴露给前端，遍历 WinForms 窗口对象会导致大量 COM 跨线程报错甚至卡死。
        self._win = None
        self._max = False

    def win_minimize(self):
        try:
            self._win.minimize()
        except Exception:
            pass
        return True

    def win_maximize(self):
        try:
            if self._max:
                self._win.restore()
                self._max = False
            else:
                self._win.maximize()
                self._max = True
        except Exception:
            pass
        return self._max

    def win_close(self):
        try:
            self._win.destroy()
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
    api._win = window
    try:
        webview.start(gui="edgechromium", private_mode=False, storage_path=str(DATA_DIR / "webview"))
        return "pywebview"
    except Exception as exc:  # noqa: BLE001
        raise WindowOpenError(f"webview.start: {exc}") from exc


def open_window(url: str, *, prefer: str = "auto") -> str:
    """打开启动器界面并阻塞到窗口关闭。返回使用的模式。

    默认仅使用内置 WebView 窗口；启动失败抛出 WindowOpenError，由调用方提示用户，
    不会静默回退到浏览器（避免运行时弹出多余网页）。
    """
    if prefer == "browser":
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

    try:
        import webview  # type: ignore
    except Exception as exc:  # noqa: BLE001
        raise WindowOpenError(
            "缺少应用窗口组件（pywebview）。请使用发布版 AICG3D-Basalt.exe，"
            "或执行 pip install pywebview 后重试。") from exc
    try:
        return _run_pywebview(webview, url)
    except WindowOpenError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise WindowOpenError(f"应用窗口启动失败：{exc}") from exc
