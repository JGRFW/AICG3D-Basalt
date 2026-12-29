#!/usr/bin/env python3
"""把启动器打包为单文件 Windows 可执行程序（不再需要 BAT + CMD 窗口）。

用法：
    python tools/build_exe.py                 # 打包 dist/AICG3D-Basalt.exe
    python tools/build_exe.py --no-clean      # 复用增量构建缓存

依赖（仅打包机需要，运行时全部内置）：
    pip install pyinstaller pywebview pythonnet pyyaml pillow

产物：
    dist/AICG3D-Basalt.exe                    双击即用的启动器（内置界面、窗口组件、YAML 解析）
    dist/AICG3D-Basalt.exe.sha256             校验值（可选）
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_NAME = "AICG3D-Basalt"
DIST = ROOT / "dist"
BUILD = ROOT / "build" / "exe"
ICON = ROOT / "ui" / "icon.ico"


def ensure_icon() -> None:
    if ICON.is_file():
        return
    print("[icon] 生成 ui/icon.ico …")
    subprocess.check_call([sys.executable, str(ROOT / "tools" / "make_icon.py")], cwd=str(ROOT))


def ensure_deps() -> None:
    missing = []
    for mod, pkg in (("PyInstaller", "pyinstaller"), ("webview", "pywebview"), ("clr_loader", "pythonnet"),
                     ("yaml", "pyyaml"), ("PIL", "pillow")):
        try:
            __import__(mod)
        except Exception:  # noqa: BLE001
            missing.append(pkg)
    if missing:
        raise SystemExit("缺少打包依赖：" + " ".join(missing) + f"\n请先执行：pip install {' '.join(missing)}")


def build(clean: bool = True) -> Path:
    ensure_deps()
    ensure_icon()
    DIST.mkdir(parents=True, exist_ok=True)
    if clean and BUILD.exists():
        shutil.rmtree(BUILD, ignore_errors=True)
    BUILD.mkdir(parents=True, exist_ok=True)

    sep = os.pathsep
    uv_local = ROOT / "bin" / "uv.exe"
    bundled_uv = ["--add-data", f"{uv_local}{sep}bin"] if uv_local.is_file() else []
    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        *(["--clean"] if clean else []),
        "--onefile", "--windowed",
        "--name", APP_NAME,
        "--icon", str(ICON),
        "--distpath", str(DIST),
        "--workpath", str(BUILD / "work"),
        "--specpath", str(BUILD),
        "--paths", str(ROOT),
        # 内置只读资源：界面与版本信息（外置 ui/、version.json 可覆盖）
        "--add-data", f"{ROOT / 'ui'}{sep}ui",
        "--add-data", f"{ROOT / 'version.json'}{sep}.",
        # 内置 uv.exe（软件目录 bin/uv.exe）：脱离项目目录运行也能自动 uv sync
        *bundled_uv,
        # 动态导入的依赖
        "--hidden-import", "yaml",
        "--hidden-import", "webview.platforms.edgechromium",
        "--hidden-import", "webview.platforms.winforms",
        "--collect-submodules", "webview",
        str(ROOT / "launcher.py"),
    ]
    print("[build] " + " ".join(args))
    subprocess.check_call(args, cwd=str(ROOT))

    exe = DIST / f"{APP_NAME}.exe"
    if not exe.is_file():
        raise SystemExit(f"打包失败：未找到 {exe}")
    digest = hashlib.sha256(exe.read_bytes()).hexdigest()
    (DIST / f"{APP_NAME}.exe.sha256").write_text(f"{digest}  {exe.name}\n", encoding="utf-8")
    print(f"[ok] {exe}  ({exe.stat().st_size / 1048576:.1f} MB)")
    print(f"     SHA-256: {digest}")
    return exe


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="打包 AICG3D-Basalt 单文件 exe")
    ap.add_argument("--no-clean", action="store_true", help="不清理构建缓存")
    args = ap.parse_args(argv)
    build(clean=not args.no_clean)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
