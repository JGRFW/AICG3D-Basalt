"""统一业务异常。"""
from __future__ import annotations


class LauncherError(Exception):
    """可直接展示给用户的错误。code 用于前端区分处理方式。"""

    def __init__(self, message: str, code: str = "ERROR"):
        super().__init__(message)
        self.code = code
