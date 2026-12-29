"""模型库：从 Hugging Face（国内镜像 hf-mirror.com 优先）获取官方 / 社区 Basalt 模型目录，
检测本地 models/ 的安装状态，并支持后台任务下载模型文件。

- 官方模型：作者 `jesdga`（Basalt 作者）在 Hugging Face 发布的 Basalt 格式模型；
- 社区模型：Hugging Face 上搜索 `basalt` 且包含 `.basalt` 文件的第三方仓库。
"""
from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .events import Cancelled
from .net import NetError, download, quote_path
from .util import DATA_DIR, read_json, write_json

OFFICIAL_AUTHOR = "jesdga"
MIRROR_BASE = "https://hf-mirror.com"
OFFICIAL_BASE = "https://huggingface.co"
CATALOG_FILE = DATA_DIR / "model_catalog.json"
CATALOG_TTL = 600.0          # 目录缓存 10 分钟
COMMUNITY_LIMIT = 60         # 社区模型最多展示条数（按下载量降序）
FETCH_WORKERS = 12

_QUANT_RE = re.compile(
    r"^(?:NVFP4|MXFP8|MXFP4|FP8|F8|FP4|INT8|INT4|BF16|FP16|IQ\d+[A-Za-z0-9_]*|Q\d+[A-Za-z0-9_]*|STQ|GSQ|UD|"
    r"K|XL|XXS|XS|S|M|L|Q8_0|Q6_K|Q5_K_XL|Q4_K_XL)$", re.I)
_PART_RE = re.compile(r"^(?P<base>.+?)-(?P<part>\d{2})$")
_MODEL_EXT = ".basalt"


def _base_url(use_mirror: bool) -> str:
    return MIRROR_BASE if use_mirror else OFFICIAL_BASE


def _get_json(url: str, timeout: float = 20.0):
    from .net import _friendly_reason, _opener  # 延迟导入，复用统一 UA / 代理设置

    import json
    import urllib.error
    import urllib.request

    headers = {"User-Agent": "AICG3D-Basalt-Launcher (model-library)", "Accept": "application/json"}
    req = urllib.request.Request(url, headers=headers)
    try:
        with _opener().open(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise NetError(f"模型库服务返回 {exc.code}（{url.split('?')[0]}）", f"HTTP_{exc.code}", exc.code) from exc
    except Exception as exc:  # noqa: BLE001
        raise NetError(_friendly_reason(exc).replace("GitHub 加速前缀", "网络或镜像"), "NET_ERROR") from exc
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001
        raise NetError("模型库服务返回的不是有效 JSON", "BAD_JSON") from exc


def _pretty(name: str) -> str:
    return re.sub(r"\s+", " ", str(name).replace("_", " ").replace("-", " ")).strip()


def _stem_tokens(stem: str) -> list[str]:
    return [t for t in re.split(r"[-_]+", stem) if t]


def _tail_tokens(stem: str, repo_name: str) -> list[str]:
    """模型文件名去掉仓库前缀后的差异 token（例如 Gemma-4-Basalt / Gemma-4-12B-it-F8 → ['12B', 'it', 'F8']）。"""
    repo_tokens = _stem_tokens(re.sub(r"-basalt$", "", repo_name, flags=re.I))
    tokens = _stem_tokens(stem)
    if repo_tokens and tokens[:len(repo_tokens)] == repo_tokens:
        return tokens[len(repo_tokens):]
    return tokens


def _is_redundant_token(tok: str, base_tokens: list[str]) -> bool:
    """差异 token 是否只是仓库名的一部分或其缩写（如 Flash Next → FN）。"""
    low = tok.lower()
    if any(low in b.lower() for b in base_tokens):
        return True
    initials = "".join(b[0].lower() for b in base_tokens if b)
    it = iter(initials)
    return len(tok) >= 2 and all(ch.lower() in it for ch in tok)


def _entry_title(stem: str, repo_name: str, multi: bool) -> str:
    repo_clean = re.sub(r"-basalt$", "", repo_name, flags=re.I)
    base_tokens = _stem_tokens(repo_clean)
    base = _pretty(repo_clean)
    if not multi:
        return base
    diff = [t for t in _tail_tokens(stem, repo_name)
            if not _QUANT_RE.match(t) and not _is_redundant_token(t, base_tokens)]
    label = " ".join(diff) or _entry_quant(stem)
    return f"{base} · {label}" if label else base


def _entry_quant(stem: str) -> str:
    found = [t for t in _stem_tokens(stem) if _QUANT_RE.match(t)]
    return " ".join(found)


def _entry_specs(entry: dict) -> str:
    """列表里的一行规格描述，例如「F8 · 单文件 · Basalt 模型」。"""
    parts = []
    q = entry.get("quant") or ""
    if q:
        parts.append(q)
    n = len(entry.get("files") or [])
    parts.append(f"{n} 卷" if n > 1 else "单文件")
    parts.append("Basalt 模型")
    return " · ".join(parts)


def _group_files(repo: str, files: list[dict]) -> list[dict]:
    """把仓库里的 .basalt 文件分组为模型条目：分卷（-01/-02…）合并，其余各自独立。"""
    basalt = [f for f in files if str(f.get("path", "")).lower().endswith(_MODEL_EXT)]
    groups: dict[str, list[dict]] = {}
    order: list[str] = []
    for f in basalt:
        path = str(f.get("path") or "")
        stem = Path(path).stem
        m = _PART_RE.match(stem)
        key = m.group("base") if (m and int(m.group("part")) >= 1) else stem
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(f)
    for key in order:
        groups[key].sort(key=lambda x: str(x.get("path")))
    return [{"stem": key, "files": groups[key]} for key in order]


def _build_entries(repo_doc: dict, files: list[dict], official: bool) -> list[dict]:
    repo = str(repo_doc.get("id") or "")
    repo_name = repo.split("/", 1)[-1]
    groups = _group_files(repo, files)
    multi = len(groups) > 1
    out = []
    for g in groups:
        files_sorted = [{"path": f["path"], "size": int(f.get("size") or 0)} for f in g["files"]]
        size = sum(f["size"] for f in files_sorted)
        stem = g["stem"]
        entry = {
            "id": f"{repo}|{stem}",
            "repo": repo,
            "author": repo.split("/", 1)[0] if "/" in repo else "",
            "official": official,
            "repo_name": repo_name,
            "stem": stem,
            "title": _entry_title(stem, repo_name, multi),
            "quant": _entry_quant(stem),
            "files": files_sorted,
            "size": size,
            "multi_part": len(files_sorted) > 1,
            "updated": repo_doc.get("lastModified") or "",
            "downloads": int(repo_doc.get("downloads") or 0),
            "likes": int(repo_doc.get("likes") or 0),
            "license": ((repo_doc.get("cardData") or {}).get("license") or "") if isinstance(repo_doc.get("cardData"), dict) else "",
            "tags": [t for t in (repo_doc.get("tags") or []) if isinstance(t, str) and not t.startswith(("base_model:", "license:", "region:"))][:8],
        }
        entry["specs"] = _entry_specs(entry)
        out.append(entry)
    return out


def _repo_files_from_summary(doc: dict) -> list[dict]:
    files = []
    for sib in doc.get("siblings") or []:
        if not isinstance(sib, dict):
            continue
        path = sib.get("rfilename") or sib.get("path")
        if not path:
            continue
        lfs = sib.get("lfs") if isinstance(sib.get("lfs"), dict) else {}
        size = sib.get("size") or lfs.get("size") or 0
        files.append({"path": path, "size": int(size or 0)})
    return files


class ModelLibrary:
    def __init__(self, settings, on_changed=None):
        self.settings = settings
        self.on_changed = on_changed
        self._lock = threading.Lock()
        self._fetch_lock = threading.Lock()
        self._mem: dict | None = None
        self._mem_base = ""
        self._mem_at = 0.0

    # ------------------------------------------------------------ 目录

    @property
    def use_mirror(self) -> bool:
        return bool(self.settings.get("hf_mirror", True))

    def hub_base(self) -> str:
        return _base_url(self.use_mirror)

    def _read_cache(self) -> dict | None:
        try:
            data = read_json(CATALOG_FILE, None)
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def catalog(self, *, refresh: bool = False) -> dict:
        """返回模型库目录（含本地安装状态）。refresh=True 强制联网刷新。"""
        base = self.hub_base()
        now = time.time()
        with self._lock:
            mem, mem_base, mem_at = self._mem, self._mem_base, self._mem_at
        if not refresh and mem and mem_base == base and now - mem_at < CATALOG_TTL:
            return self._finish(mem, base)
        if not refresh:
            disk = self._read_cache()
            if disk and disk.get("base") == base and now - float(disk.get("fetched_at") or 0) < CATALOG_TTL:
                with self._lock:
                    self._mem, self._mem_base, self._mem_at = disk, base, float(disk.get("fetched_at") or now)
                return self._finish(disk, base)
        with self._fetch_lock:
            # 等锁期间可能已被其它线程刷新
            with self._lock:
                mem, mem_base, mem_at = self._mem, self._mem_base, self._mem_at
            if not refresh and mem and mem_base == base and time.time() - mem_at < CATALOG_TTL:
                return self._finish(mem, base)
            try:
                data = self._fetch(base)
            except Exception as exc:  # noqa: BLE001
                stale = self._read_cache()
                if stale and stale.get("base") == base and (stale.get("official") or stale.get("community")):
                    stale["stale"] = True
                    stale["error"] = str(exc)
                    return self._finish(stale, base, error=str(exc))
                raise
            data["stale"] = False
            data["error"] = ""
            try:
                write_json(CATALOG_FILE, data)
            except Exception:
                pass
            with self._lock:
                self._mem, self._mem_base, self._mem_at = data, base, time.time()
            return self._finish(data, base)

    def _fetch(self, base: str) -> dict:
        official_docs = _get_json(f"{base}/api/models?author={OFFICIAL_AUTHOR}&limit=100&full=true&sort=downloads&direction=-1")
        community_docs = _get_json(f"{base}/api/models?search=basalt&limit=80&full=true&sort=downloads&direction=-1")
        if not isinstance(official_docs, list):
            official_docs = []
        if not isinstance(community_docs, list):
            community_docs = []

        repo_ids: list[str] = []
        official_set: set[str] = set()
        for d in official_docs:
            rid = str(d.get("id") or "")
            if rid and any(str(s.get("rfilename", "")).lower().endswith(_MODEL_EXT) for s in (d.get("siblings") or []) if isinstance(s, dict)):
                repo_ids.append(rid)
                official_set.add(rid)
        for d in community_docs:
            rid = str(d.get("id") or "")
            if not rid or rid in official_set or rid in repo_ids:
                continue
            if rid.split("/", 1)[0].lower() == OFFICIAL_AUTHOR:
                continue
            if not any(str(s.get("rfilename", "")).lower().endswith(_MODEL_EXT) for s in (d.get("siblings") or []) if isinstance(s, dict)):
                continue
            repo_ids.append(rid)

        detail: dict[str, dict] = {}

        def fetch_one(rid: str):
            try:
                doc = _get_json(f"{base}/api/models/{quote_path(rid)}?blobs=true", timeout=25.0)
                if isinstance(doc, dict):
                    detail[rid] = doc
            except Exception:  # noqa: BLE001
                detail[rid] = {}

        with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
            list(pool.map(fetch_one, repo_ids))

        official: list[dict] = []
        community: list[dict] = []
        for rid in repo_ids:
            doc = detail.get(rid) or {}
            files = _repo_files_from_summary(doc)
            # 概要里没有大小时，用列表接口里的 siblings 兜底
            if not any(f.get("size") for f in files):
                for d in official_docs + community_docs:
                    if d.get("id") == rid:
                        files = _repo_files_from_summary(d)
                        break
            merged = {"id": rid, "lastModified": doc.get("lastModified") or "", "downloads": doc.get("downloads") or 0,
                      "likes": doc.get("likes") or 0, "cardData": doc.get("cardData") or {}, "tags": doc.get("tags") or []}
            if not merged["lastModified"]:
                for d in official_docs + community_docs:
                    if d.get("id") == rid:
                        merged["lastModified"] = d.get("lastModified") or ""
                        merged["downloads"] = d.get("downloads") or merged["downloads"]
                        merged["likes"] = d.get("likes") or merged["likes"]
                        merged["cardData"] = d.get("cardData") or merged["cardData"]
                        merged["tags"] = d.get("tags") or merged["tags"]
                        break
            entries = _build_entries(merged, files, rid in official_set)
            (official if rid in official_set else community).extend(entries)

        official.sort(key=lambda e: (-e["downloads"], e["id"].lower()))
        community.sort(key=lambda e: (-e["downloads"], e["id"].lower()))
        community = community[:COMMUNITY_LIMIT]
        for i, e in enumerate(community):
            e["rank"] = i + 1
        return {"fetched_at": time.time(), "base": base, "mirror": base == MIRROR_BASE,
                "official": official, "community": community}

    # ------------------------------------------------------------ 本地状态

    def local_index(self) -> dict[str, dict]:
        """models/ 下的 .basalt 文件索引：文件名 -> {path, size}。"""
        mdir = self.settings.models_dir
        index: dict[str, dict] = {}
        if not mdir.is_dir():
            return index
        try:
            for p in mdir.rglob("*"):
                if p.is_file() and p.suffix.lower() == _MODEL_EXT:
                    try:
                        index[p.name.lower()] = {"path": str(p), "size": p.stat().st_size}
                    except OSError:
                        pass
        except Exception:  # noqa: BLE001
            pass
        return index

    def _annotate(self, entry: dict, local: dict[str, dict]) -> dict:
        e = dict(entry)
        total = 0
        have = 0
        mismatched = 0
        missing = 0
        parts = []
        for f in e.get("files") or []:
            name = Path(str(f.get("path"))).name
            loc = local.get(name.lower())
            if loc is None:
                missing += 1
                parts.append({"path": f["path"], "name": name, "size": f.get("size") or 0, "have": 0, "state": "missing"})
                continue
            total += 1
            have += 1
            size = int(f.get("size") or 0)
            ok = (not size) or int(loc["size"]) == size
            if not ok:
                mismatched += 1
            parts.append({"path": f["path"], "name": name, "size": size, "have": int(loc["size"]),
                          "state": "ok" if ok else "mismatch"})
        if have == 0:
            state = "none"
        elif missing == 0 and mismatched == 0:
            state = "installed"
        elif missing > 0:
            state = "partial"
        else:
            state = "outdated"
        e["local"] = {"state": state, "have": have, "total": len(e.get("files") or []), "parts": parts}
        e["installed"] = state == "installed"
        e["has_update"] = state == "outdated"
        return e

    def _finish(self, data: dict, base: str, error: str = "") -> dict:
        local = self.local_index()
        out = dict(data)
        out["base"] = base
        out["mirror"] = base == MIRROR_BASE
        out["official"] = [self._annotate(e, local) for e in (data.get("official") or [])]
        out["community"] = [self._annotate(e, local) for e in (data.get("community") or [])]
        if error:
            out["error"] = error
        all_entries = out["official"] + out["community"]
        out["counts"] = {
            "official": len(out["official"]),
            "community": len(out["community"]),
            "installed": sum(1 for e in all_entries if e["installed"]),
            "updates": sum(1 for e in all_entries if e["has_update"]),
        }
        return out

    # ------------------------------------------------------------ 下载

    def find_entry(self, entry_id: str) -> dict | None:
        data = self.catalog()
        for e in (data.get("official") or []) + (data.get("community") or []):
            if e.get("id") == entry_id:
                return e
        return None

    def start_download(self, job, entry: dict) -> dict:
        """在后台任务中下载模型（job 由 JobManager 传入）。阻塞直到完成，返回结果。"""
        base = self.hub_base()
        mdir = self.settings.models_dir
        mdir.mkdir(parents=True, exist_ok=True)
        base_resolved = mdir.resolve()
        files = [f for f in (entry.get("files") or []) if f.get("path")]
        if not files:
            raise NetError("该模型没有可下载的 .basalt 文件", "NO_FILES")
        total_bytes = sum(int(f.get("size") or 0) for f in files)
        done_bytes = 0
        results = []
        for idx, f in enumerate(files):
            rel = str(f["path"]).replace("\\", "/").lstrip("/")
            dest = (mdir / rel).resolve()
            try:
                dest.relative_to(base_resolved)
            except ValueError as exc:
                raise NetError("模型文件路径越界，已拒绝下载", "BAD_PATH") from exc
            expected = int(f.get("size") or 0)
            name = dest.name
            if dest.is_file() and (not expected or dest.stat().st_size == expected):
                done_bytes += expected or dest.stat().st_size
                results.append({"path": rel, "skipped": True})
                job.log(f"已存在，跳过：{name}")
                continue
            job.check_cancel()
            dest.parent.mkdir(parents=True, exist_ok=True)
            url = f"{base}/{quote_path(entry['repo'])}/resolve/main/{quote_path(rel)}?download=true"
            job.set(step=name, message=f"正在下载 {name}（{idx + 1}/{len(files)}）", force=True)
            base_done = done_bytes
            t0 = time.time()

            def progress(done: int, _total: int, speed: float, _name=name, _idx=idx, _base=base_done):
                overall = ((_base + done) / total_bytes * 100.0) if total_bytes else 0.0
                sp = f"{speed / 1048576:.1f} MB/s" if speed else ""
                msg = f"正在下载 {_name}（{_idx + 1}/{len(files)}）· {done / 1073741824:.2f} GB"
                if sp:
                    msg += f" · {sp}"
                job.advance(overall, msg)

            try:
                size, _sha = download(url, dest, progress=progress, cancel=job.cancel_event, timeout=60.0)
            except NetError as exc:
                if exc.code == "CANCELLED" or job.cancel_event.is_set():
                    raise Cancelled() from exc
                raise
            done_bytes += size or expected
            results.append({"path": rel, "size": size, "skipped": False})
            job.log(f"下载完成：{name}（{size / 1073741824:.2f} GB，用时 {time.time() - t0:.0f}s）")
        job.set(percent=100.0, step="完成", message="模型下载完成", force=True)
        try:
            if self.on_changed:
                self.on_changed()
        except Exception:  # noqa: BLE001
            pass
        return {"entry": entry.get("id"), "repo": entry.get("repo"), "title": entry.get("title"),
                "files": results, "dir": str(mdir)}
