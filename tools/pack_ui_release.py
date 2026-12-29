#!/usr/bin/env python3
"""打包 AICG3D-Basalt 界面（启动器）更新包。

用法：
    python tools/pack_ui_release.py                 # 按 version.json 的版本号打包
    python tools/pack_ui_release.py --set-version 1.0.1   # 先改版本号（version.json + app/__init__.py）再打包
    python tools/pack_ui_release.py --out dist      # 指定输出目录（默认 dist/）

产物：
    dist/AICG3D-Basalt-UI-v<version>.zip          解压后为 AICG3D-Basalt/ 目录，含 ui/ app/ launcher.py 等
    dist/AICG3D-Basalt-UI-v<version>.zip.sha256   SHA-256 校验值

说明：
    更新包只包含启动器程序文件（ui、app、launcher.py、version.json、README.md、LICENSE、
    AICG3D-Basalt.bat），不包含 data/ 与 kernel/。启动器做界面更新时会保留用户数据与内核。
    仅依赖 Python 标准库。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG_NAME = "AICG3D-Basalt"
PACK_ITEMS = ("ui", "app", "launcher.py", "version.json", "README.md", "LICENSE", "DISCLAIMER.md", "AICG3D-Basalt.bat")
REQUIRED = ("ui/index.html", "app/__init__.py", "launcher.py", "version.json")
IGNORE_NAMES = {"__pycache__", ".DS_Store", "Thumbs.db", "desktop.ini"}
IGNORE_SUFFIXES = {".pyc", ".pyo", ".pyd.tmp", ".swp", ".tmp", ".log"}


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_version(version: str) -> None:
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", version):
        raise SystemExit(f"版本号格式不合法：{version}（应为 X.Y.Z）")
    vj = ROOT / "version.json"
    data = load_json(vj)
    data["version"] = version
    vj.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    init = ROOT / "app" / "__init__.py"
    text = init.read_text(encoding="utf-8")
    new_text, n = re.subn(r'__version__\s*=\s*"[^"]*"', f'__version__ = "{version}"', text)
    if n == 0:
        raise SystemExit("app/__init__.py 中未找到 __version__，未做修改")
    init.write_text(new_text, encoding="utf-8")
    print(f"[set-version] version.json -> {version}")
    print(f"[set-version] app/__init__.py -> {version}")


def iter_files(item: Path):
    if item.is_file():
        yield item
        return
    for p in sorted(item.rglob("*")):
        if p.is_dir():
            continue
        if any(part in IGNORE_NAMES for part in p.parts):
            continue
        if p.suffix.lower() in IGNORE_SUFFIXES:
            continue
        if p.name.endswith("~"):
            continue
        yield p


def build(out_dir: Path) -> int:
    vinfo = load_json(ROOT / "version.json")
    version = str(vinfo.get("version") or "").strip()
    if not version:
        raise SystemExit("version.json 缺少 version 字段")
    for rel in REQUIRED:
        if not (ROOT / rel).is_file():
            raise SystemExit(f"缺少必需文件：{rel}")

    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / f"{PKG_NAME}-UI-v{version}.zip"
    if zip_path.exists():
        zip_path.unlink()

    added: list[str] = []
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for name in PACK_ITEMS:
            src = ROOT / name
            if not src.exists():
                print(f"[skip] 未找到 {name}")
                continue
            if src.is_file():
                zf.write(src, f"{PKG_NAME}/{name}")
                added.append(f"{PKG_NAME}/{name}")
                continue
            for f in iter_files(src):
                arc = f"{PKG_NAME}/{f.relative_to(ROOT).as_posix()}"
                if f.suffix.lower() in (".bat", ".cmd"):
                    # 批处理文件统一以 CRLF 写入更新包，避免 cmd 在 LF 下解析异常
                    text = f.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
                    zi = zipfile.ZipInfo(arc, date_time=time.localtime(f.stat().st_mtime)[:6])
                    zi.compress_type = zipfile.ZIP_DEFLATED
                    zf.writestr(zi, text)
                else:
                    zf.write(f, arc)
                added.append(arc)

    # 校验产物：必须是启动器可识别的结构（ui/index.html + app/ + launcher.py）
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        for rel in REQUIRED:
            if f"{PKG_NAME}/{rel}" not in names:
                raise SystemExit(f"打包结果缺少 {PKG_NAME}/{rel}")
        bad = zf.testzip()
        if bad:
            raise SystemExit(f"压缩包损坏：{bad}")

    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    (out_dir / f"{zip_path.name}.sha256").write_text(f"{digest}  {zip_path.name}\n", encoding="utf-8")
    size = zip_path.stat().st_size
    print(f"[ok] {zip_path}")
    print(f"     版本：v{version}    文件数：{len(added)}    大小：{size / 1024:.1f} KB")
    print(f"     SHA-256：{digest}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="打包 AICG3D-Basalt 界面更新包")
    ap.add_argument("--set-version", metavar="X.Y.Z", help="先更新 version.json 与 app/__init__.py 的版本号再打包")
    ap.add_argument("--out", default=str(ROOT / "dist"), help="输出目录（默认 dist/）")
    args = ap.parse_args(argv)
    if args.set_version:
        write_version(args.set_version)
    return build(Path(args.out).resolve())


if __name__ == "__main__":
    sys.exit(main())
