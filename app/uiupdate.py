"""启动器界面（含后端代码）自更新：检查 GitHub 仓库发布 / 主分支，下载 zip 并替换 ui/ 与 app/。"""
from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path

from .errors import LauncherError
from .events import Cancelled, Job
from .net import NetError, HttpStatusError, apply_proxy, download, get_json
from .settings import Settings
from .util import (BACKUPS_DIR, DOWNLOADS_DIR, FROZEN, ROOT, STAGING_DIR, UI_STATE_FILE, cmp_version,
                   current_launcher_info, dir_signature, read_json, rmtree_force, write_json)

# 允许被界面更新替换的顶层条目（用户数据 data/、内核 kernel/ 永远不动）
UPDATE_ITEMS = ("ui", "app", "launcher.py", "version.json", "README.md", "LICENSE", "DISCLAIMER.md", "AICG3D-Basalt.bat")
# exe 版：程序代码已打进 exe，只替换外置界面资源与版本信息
UPDATE_ITEMS_FROZEN = ("ui", "version.json")
BACKEND_ITEMS = ("app", "launcher.py")


class UIUpdateManager:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.last_check: dict | None = None

    def current(self) -> dict:
        info = current_launcher_info()
        state = read_json(UI_STATE_FILE, {}) or {}
        return {
            "version": info["version"],
            "name": info["name"],
            "repo": info["repo"],
            "commit_sha": state.get("commit_sha", "") or "",
            "updated_at": state.get("updated_at"),
        }

    # ------------------------------------------------------------ 检查

    def _release_candidate(self, repo: str, release: dict) -> dict | None:
        tag = str(release.get("tag_name") or "")
        latest = tag.lstrip("vV")
        if not latest:
            return None
        assets = release.get("assets") or []
        zips = [a for a in assets if str(a.get("name", "")).lower().endswith(".zip")]
        asset = None
        for a in zips:
            low = a["name"].lower()
            if "-ui-" in low or low.endswith("-ui.zip") or "launcher" in low:
                asset = a
                break
        if asset is None and zips:
            asset = zips[0]
        if asset is None:
            return None
        digest = str(asset.get("digest") or "")
        sha256 = digest.split(":", 1)[1] if digest.lower().startswith("sha256:") else ""
        return {
            "kind": "release", "latest": latest, "tag": tag, "name": asset["name"],
            "size": asset.get("size") or 0, "url": asset.get("browser_download_url") or "",
            "sha256": sha256, "notes": (release.get("body") or "")[:4000],
            "published_at": release.get("published_at") or "",
            "html_url": release.get("html_url") or f"https://github.com/{repo}/releases",
        }

    def check_update(self) -> dict:
        cur = self.current()
        repo = (self.settings["ui_repo"] or cur["repo"] or "").strip().strip("/")
        token = self.settings["github_token"] or None
        result = {
            "checked_at": time.time(), "current": cur["version"], "latest": "", "has_update": False,
            "kind": "", "repo": repo, "name": "", "size": 0, "url": "", "sha256": "", "notes": "",
            "published_at": "", "html_url": f"https://github.com/{repo}" if repo else "",
            "error": "", "error_code": "", "commit_sha": "",
        }
        if not repo or "/" not in repo:
            result["error"] = "尚未配置界面更新仓库（设置 → 界面更新仓库，格式 owner/repo）"
            result["error_code"] = "NO_REPO"
            self.last_check = result
            return result
        try:
            candidate = None
            release = None
            try:
                release = get_json(f"https://api.github.com/repos/{repo}/releases/latest", token=token, timeout=15)
            except HttpStatusError as exc:
                if exc.status != 404:
                    raise
            except NetError:
                raise
            if release:
                candidate = self._release_candidate(repo, release)
                if candidate:
                    candidate["has_update"] = cmp_version(candidate["latest"], cur["version"]) > 0
                    result.update(candidate)
                    result["error"] = ""
                    self.last_check = result
                    return result
            # 没有 Release 资产时：跟随默认分支最新提交
            rinfo = get_json(f"https://api.github.com/repos/{repo}", token=token, timeout=15)
            branch = str(rinfo.get("default_branch") or "main")
            commits = get_json(f"https://api.github.com/repos/{repo}/commits?per_page=1&sha={branch}", token=token, timeout=15)
            sha = str(commits[0].get("sha") or "") if isinstance(commits, list) and commits else ""
            remote_ver = ""
            try:
                rv = get_json(f"https://raw.githubusercontent.com/{repo}/{branch}/version.json?t={int(time.time())}",
                              token=token, timeout=10)
                remote_ver = str(rv.get("version") or "")
            except Exception:
                remote_ver = ""
            latest = remote_ver or cur["version"]
            newer_ver = bool(remote_ver) and cmp_version(remote_ver, cur["version"]) > 0
            newer_commit = bool(cur["commit_sha"]) and sha != cur["commit_sha"] and (
                not remote_ver or cmp_version(remote_ver, cur["version"]) >= 0)
            result.update({
                "kind": "branch", "latest": latest,
                "name": f"{repo.split('/')[-1]}-{branch}.zip",
                "url": f"https://github.com/{repo}/archive/refs/heads/{branch}.zip",
                "size": 0, "notes": "", "published_at": "",
                "html_url": f"https://github.com/{repo}/commits/{branch}",
                "commit_sha": sha, "branch": branch,
                "has_update": bool(newer_ver or newer_commit),
            })
        except HttpStatusError as exc:
            result["error_code"] = str(exc.status)
            if exc.status == 404:
                result["error"] = f"仓库 {repo} 不存在或为私有仓库，请在设置中填写你的仓库"
            else:
                result["error"] = str(exc)
        except NetError as exc:
            result["error_code"] = exc.code
            result["error"] = str(exc)
        except Exception as exc:  # noqa: BLE001
            result["error"] = f"检查更新失败：{exc}"
        self.last_check = result
        return result

    # ------------------------------------------------------------ 更新

    @staticmethod
    def _locate_root(extract_dir: Path) -> Path | None:
        candidates = [extract_dir] + sorted([p for p in extract_dir.rglob("*") if p.is_dir()],
                                            key=lambda p: len(p.parts))
        for d in candidates:
            if len(d.parts) - len(extract_dir.parts) > 3:
                continue
            if (d / "ui" / "index.html").is_file() and (d / "app").is_dir() and (d / "launcher.py").is_file():
                return d
        return None

    def apply_update(self, job: Job) -> dict:
        from .kernel import KernelManager  # 复用解压函数

        info = self.last_check or self.check_update()
        if info.get("error"):
            raise LauncherError(info["error"], info.get("error_code") or "CHECK_FAILED")
        if not info.get("url"):
            raise LauncherError("缺少界面更新包地址，请先检查更新", "NO_ASSET")
        token = self.settings["github_token"] or None
        proxy = self.settings["github_proxy"] or ""
        url = apply_proxy(info["url"], proxy)
        dest = DOWNLOADS_DIR / (info["name"] or "ui-update.zip")
        job.cancelable = True
        job.set(step="下载界面更新包", percent=1, message="正在连接 GitHub…", force=True)
        job.log(f"下载 {info['name']} ({info.get('size') or 0} bytes)")
        job.log(f"来源 {url}")

        def on_progress(done: int, total: int, speed: float):
            total_n = total or info.get("size") or 0
            pct = 2 + (done / total_n * 54 if total_n else 0)
            want = apply_proxy(info["url"], proxy)
            job.advance(pct, f"{done / 1048576:.1f} MB" + (f" / {total_n / 1048576:.1f} MB" if total_n else "")
                        + f" · {speed / 1048576:.1f} MB/s")

        try:
            got, digest = download(url, dest, progress=on_progress, cancel=job.cancel_event,
                                   token=token if "github.com" in url and not proxy else None)
        except NetError as exc:
            if exc.code == "CANCELLED" or job.cancel_event.is_set():
                raise Cancelled() from exc
            raise LauncherError(f"下载失败：{exc}", exc.code) from exc
        job.log(f"下载完成：{got} bytes")
        if job.cancel_event.is_set():
            raise Cancelled()
        expected = (info.get("sha256") or "").lower()
        if expected:
            import hashlib

            h = hashlib.sha256()
            with open(dest, "rb") as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(chunk)
            if h.hexdigest().lower() != expected:
                try:
                    dest.unlink()
                except Exception:
                    pass
                raise LauncherError("界面更新包 SHA-256 校验失败，请重试", "CHECKSUM_MISMATCH")
            job.log("SHA-256 校验通过")

        job.set(step="解压并校验更新包", percent=60, message="", force=True)
        staging = STAGING_DIR / f"ui-{int(time.time())}-{os.getpid()}"
        if staging.exists():
            rmtree_force(staging)
        staging.mkdir(parents=True, exist_ok=True)
        try:
            KernelManager._safe_extract(dest, staging, on_progress=lambda frac: job.advance(60 + frac * 10))
            root = self._locate_root(staging)
            if not root:
                raise LauncherError("界面更新包结构异常：缺少 ui/、app/、launcher.py", "BAD_ARCHIVE")
            job.set(step="替换启动器程序文件", percent=74, message="保留 data/ 与 kernel/，仅替换程序文件", force=True)
            items = UPDATE_ITEMS_FROZEN if FROZEN else UPDATE_ITEMS
            backend_before = "" if FROZEN else dir_signature(ROOT / "app", [ROOT / "launcher.py"])
            old_ver = self.current()["version"]
            backup = BACKUPS_DIR / f"ui-{re.sub(r'[^0-9A-Za-z._-]', '_', old_ver)}-{int(time.time())}"
            backup.mkdir(parents=True, exist_ok=True)
            moved: list[tuple[str, bool]] = []  # (item, had_old)
            added: list[str] = []
            try:
                for item in items:
                    src = root / item
                    if not src.exists():
                        continue
                    dst = ROOT / item
                    had_old = dst.exists()
                    if had_old:
                        shutil.move(str(dst), str(backup / item))
                    moved.append((item, had_old))
                    shutil.move(str(src), str(dst))
                    added.append(item)
                    job.log(f"已更新 {item}")
            except Exception as exc:  # noqa: BLE001
                # 回滚：删除新文件，还原备份
                for item, had_old in moved:
                    dst = ROOT / item
                    try:
                        if dst.exists():
                            if dst.is_dir():
                                rmtree_force(dst)
                            else:
                                dst.unlink()
                        if had_old and (backup / item).exists():
                            shutil.move(str(backup / item), str(dst))
                    except Exception:
                        pass
                raise LauncherError(f"替换界面文件失败：{exc}。已还原旧版本。", "SWAP_FAILED") from exc

            if FROZEN:
                backend_changed = False
            else:
                backend_after = dir_signature(ROOT / "app", [ROOT / "launcher.py"])
                backend_changed = backend_before != backend_after
            new_info = current_launcher_info()
            new_version = new_info["version"] or info.get("latest") or old_ver
            prev_state = read_json(UI_STATE_FILE, {}) or {}
            state = {
                "version": new_version,
                "commit_sha": info.get("commit_sha") or (prev_state.get("commit_sha", "") if info.get("kind") == "release" else ""),
                "updated_at": time.time(),
                "previous_version": old_ver,
                "backup": backup.name,
                "kind": info.get("kind", ""),
            }
            write_json(UI_STATE_FILE, state)
            # 仅保留最近 3 个界面备份
            self._prune_ui_backups()
            job.log(f"界面已更新：v{old_ver} → v{new_version}")
            return {"version": new_version, "previous": old_ver, "restart_required": True if FROZEN else backend_changed,
                    "backend_changed": backend_changed}
        finally:
            rmtree_force(staging)
            try:
                dest.unlink()
            except Exception:
                pass

    @staticmethod
    def _prune_ui_backups() -> None:
        try:
            items = sorted([p for p in BACKUPS_DIR.glob("ui-*") if p.is_dir()], key=lambda p: p.stat().st_mtime, reverse=True)
            for old in items[3:]:
                rmtree_force(old)
        except Exception:
            pass
