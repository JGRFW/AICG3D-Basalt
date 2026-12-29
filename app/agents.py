"""Agent 一键配对：把当前 Basalt 的 OpenAI 兼容端点写入本机 Agent 工具的配置。

支持：
- DeepSeek Harness（DSH）：修改 `~/.dsh/profiles/{desktop,web}/cordis.patch.yml` 中
  `llm-pi-ai` 节点的自定义 provider 与默认模型；
- WorkBuddy：合并 `~/.workbuddy/models.json` 中的自定义模型条目（标记 `_basaltConsoleManaged`）。

所有修改先写带时间戳的备份，保持幂等，不触碰用户已有其它 provider / 自定义模型。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path

from .errors import LauncherError

DSH_PROVIDER_API_KEY_ENV = "BASALT_API_KEY"
DSH_PROVIDER_ID = "basalt"
DSH_PROFILES = ("desktop", "web")
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1", "[::1]")
# 本机 Basalt 内核不校验 Key，但 DeepSeek Harness / WorkBuddy 的客户端会要求存在一个 Key，
# 配对时统一写入这个固定值，保证 Agent 配对后即可直接调用。
AGENT_PAIR_API_KEY = "123456"


# ------------------------------------------------------------------ 小工具

def _home() -> Path:
    return Path(os.environ.get("USERPROFILE") or os.path.expanduser("~"))


def dsh_home() -> Path:
    env = os.environ.get("DSH_HOME")
    return Path(env).expanduser() if env else _home() / ".dsh"


def workbuddy_home() -> Path:
    env = os.environ.get("WORKBUDDY_HOME")
    return Path(env).expanduser() if env else _home() / ".workbuddy"


def _stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"


def _backup(path: Path) -> str:
    bak = path.with_name(path.name + f".bak-{_stamp()}")
    shutil.copy2(path, bak)
    return str(bak)


def _is_local_url(url: str) -> bool:
    try:
        from urllib.parse import urlsplit

        host = (urlsplit(str(url or "")).hostname or "").lower()
        return host in ("127.0.0.1", "localhost", "::1")
    except Exception:  # noqa: BLE001
        return False


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def _load_yaml():
    try:
        import yaml  # type: ignore
    except Exception as exc:  # noqa: BLE001
        raise LauncherError("缺少 PyYAML 组件，无法写入 DeepSeek Harness 配置（请使用 exe 版本或 pip install pyyaml）",
                            "NO_YAML") from exc
    return yaml


def _load_yaml_doc(text: str):
    yaml = _load_yaml()

    class _Loader(yaml.SafeLoader):
        pass

    def _unknown(loader, tag_suffix, node):  # noqa: ANN001
        raise LauncherError(f"配置文件包含自定义 YAML 标签（{tag_suffix}），无法自动修改，请手动配置", "YAML_TAG")

    _Loader.add_multi_constructor("!", _unknown)
    _Loader.add_multi_constructor("tag:yaml.org,2002:", _unknown)
    try:
        return yaml.load(text, Loader=_Loader)
    except LauncherError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise LauncherError(f"YAML 解析失败：{exc}", "YAML_INVALID") from exc


def _dump_yaml_doc(data, header: str = "") -> str:
    yaml = _load_yaml()
    body = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False, width=200)
    if header:
        return header.rstrip("\n") + "\n" + body
    return body


def _leading_comments(text: str) -> str:
    lines = []
    for line in text.splitlines():
        if line.startswith("#") or (not line.strip() and lines):
            lines.append(line)
        elif not line.strip():
            continue
        else:
            break
    return "\n".join(lines).rstrip("\n")


# ------------------------------------------------------------------ DeepSeek Harness

def _dsh_profiles(home: Path) -> list[Path]:
    out = []
    pdir = home / "profiles"
    if not pdir.is_dir():
        return out
    for name in DSH_PROFILES:
        d = pdir / name
        if d.is_dir() and (d / "cordis.patch.yml").is_file():
            out.append(d)
    return out


def _dsh_provider_id(providers: dict) -> str:
    if DSH_PROVIDER_ID in providers:
        return DSH_PROVIDER_ID
    for pid, p in providers.items():
        if not isinstance(p, dict):
            continue
        if str(pid).lower().startswith("basalt") and _is_local_url(p.get("baseURL", "")):
            return str(pid)
    return DSH_PROVIDER_ID


def _dsh_model_entry(existing: dict | None, model_id: str, context: int | None) -> dict:
    entry = dict(existing or {})
    entry["id"] = model_id
    entry["name"] = model_id
    if context:
        entry["contextWindow"] = int(context)
    entry.setdefault("input", ["text", "image"])
    entry.setdefault("maxOutputTokens", 32768)
    return entry


def _unquote_yaml_scalar(raw: str) -> str:
    s = (raw or "").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        return s[1:-1]
    return s


def _dsh_ensure_env_file(home: Path, env_name: str, api_key: str) -> str:
    """写入或更新 ~/.dsh/.env 中的 apiKeyEnv 值。返回 kept / written / updated。"""
    env_file = home / ".env"
    old = env_file.read_text(encoding="utf-8", errors="replace") if env_file.is_file() else ""
    pat = re.compile(rf"^\s*(?:export\s+)?{re.escape(env_name)}\s*=\s*(.*?)\s*$")
    out, found, changed = [], False, False
    for line in old.splitlines(keepends=True):
        raw = line.rstrip("\r\n")
        nl = line[len(raw):] or "\n"
        m = pat.match(raw)
        if m and not found:
            found = True
            if _unquote_yaml_scalar(m.group(1)) == api_key:
                out.append(line)
            else:
                out.append(f"{env_name}={api_key}{nl}")
                changed = True
        else:
            out.append(line)
    if not found:
        sep = "" if (not old or old.endswith("\n")) else "\n"
        out.append(f"{sep}{env_name}={api_key}\n")
        changed = True
    if not changed:
        return "kept"
    if env_file.is_file() and old:
        _backup(env_file)
    _atomic_write(env_file, "".join(out))
    return "written" if not found else "updated"


def _dsh_ensure_credential_ref(home: Path, env_name: str, api_key: str) -> str:
    """DSH 的凭据引用文件里若已有该 Key，一并更新为可调用的真实值（保留其它字段/记录）。"""
    cred = home / ".credentials.yaml"
    if not cred.is_file():
        return "missing"
    try:
        text = cred.read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return "unreadable"
    lines = text.splitlines(keepends=True)
    refs_idx = None
    for i, line in enumerate(lines):
        if re.match(r"^refs\s*:\s*(?:#.*)?$", line.rstrip("\r\n")):
            refs_idx = i
            break
    if refs_idx is None:
        return "no_refs"
    end = len(lines)
    for j in range(refs_idx + 1, len(lines)):
        raw = lines[j].rstrip("\r\n")
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if not raw[0].isspace():
            end = j
            break
    key_re = re.compile(rf"^(\s+){re.escape(env_name)}\s*:\s*(.*?)\s*$")
    found = None
    for j in range(refs_idx + 1, end):
        m = key_re.match(lines[j].rstrip("\r\n"))
        if m:
            found = (j, m)
            break
    quoted = json.dumps(str(api_key))
    if found:
        j, m = found
        if _unquote_yaml_scalar(m.group(2)) == str(api_key):
            return "kept"
        raw = lines[j]
        nl = raw[len(raw.rstrip("\r\n")):] or "\n"
        lines[j] = f"{m.group(1)}{env_name}: {quoted}{nl}"
        action = "updated"
    else:
        lines.insert(refs_idx + 1, f"  {env_name}: {quoted}\n")
        action = "written"
    _backup(cred)
    _atomic_write(cred, "".join(lines))
    return action


def _dsh_ensure_env(home: Path, env_name: str, api_key: str) -> str:
    """确保 apiKeyEnv 有可用的 Key 值（.env 与 .credentials.yaml 同步）。返回动作说明。"""
    env_action = _dsh_ensure_env_file(home, env_name, api_key)
    cred_action = _dsh_ensure_credential_ref(home, env_name, api_key)
    if env_action == "kept" and cred_action in ("kept", "missing", "no_refs", "unreadable"):
        return "kept"
    if env_action == "updated" or cred_action == "updated":
        return "updated"
    return "written"


def _pair_dsh_profile(path: Path, url: str, model_id: str, context: int | None, api_key: str) -> dict:
    text = path.read_text(encoding="utf-8")
    header = _leading_comments(text)
    data = _load_yaml_doc(text)
    if data is None:
        data = []
    if not isinstance(data, list):
        raise LauncherError(f"{path.name} 结构不是补丁列表，无法自动写入", "YAML_SHAPE")
    action = "updated"

    # llm-pi-ai
    node = next((x for x in data if isinstance(x, dict) and x.get("id") == "llm-pi-ai"), None)
    if node is None:
        node = {"id": "llm-pi-ai", "name": "@deepseek-ai/dsh-llm-pi-ai", "config": {}}
        data.append(node)
        action = "created"
    config = node.get("config")
    if not isinstance(config, dict):
        config = {}
        node["config"] = config
    providers = config.get("providers")
    if not isinstance(providers, dict):
        providers = {}
        config["providers"] = providers
    pid = _dsh_provider_id(providers)
    old = providers.get(pid) if isinstance(providers.get(pid), dict) else {}
    api_key_env = str(old.get("apiKeyEnv") or DSH_PROVIDER_API_KEY_ENV)
    existing_models = old.get("models") if isinstance(old.get("models"), list) else []
    old_model = next((m for m in existing_models if isinstance(m, dict) and m.get("id") == model_id), None)
    # 切换到新模型时沿用上一条模型条目的输出上限、输入模态与推理档位等字段
    template = old_model or next((m for m in existing_models if isinstance(m, dict)), None)
    new_models = [_dsh_model_entry(template, model_id, context)]
    provider = dict(old)
    provider["api"] = "openai-completions"
    provider["baseURL"] = url
    provider["apiKeyEnv"] = api_key_env
    provider["models"] = new_models
    providers[pid] = provider

    # agent-default-model
    dm = next((x for x in data if isinstance(x, dict) and x.get("id") == "agent-default-model"), None)
    if dm is None:
        dm = {"id": "agent-default-model", "name": "@deepseek-ai/dsh-agent-default-model", "config": {}}
        data.append(dm)
    if not isinstance(dm.get("config"), dict):
        dm["config"] = {}
    dm["config"]["provider"] = pid
    dm["config"]["model"] = model_id

    backup = _backup(path)
    _atomic_write(path, _dump_yaml_doc(data, header))
    env_action = _dsh_ensure_env(dsh_home(), api_key_env, api_key)
    return {"profile": path.parent.name, "path": str(path), "action": action, "backup": backup,
            "provider": pid, "apiKeyEnv": api_key_env, "apiKey": api_key, "env": env_action}


def dsh_status() -> dict:
    home = dsh_home()
    profiles = _dsh_profiles(home)
    info = {"installed": bool(profiles), "home": str(home), "profiles": [], "provider": "", "model": "",
            "url": "", "paired": False, "config_files": [str(p / "cordis.patch.yml") for p in profiles]}
    if not profiles:
        return info
    url_hit = ""
    model_hit = ""
    for prof in profiles:
        try:
            data = _load_yaml_doc((prof / "cordis.patch.yml").read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(data, list):
            continue
        for x in data:
            if not isinstance(x, dict):
                continue
            if x.get("id") == "llm-pi-ai" and isinstance(x.get("config"), dict):
                provs = x["config"].get("providers") if isinstance(x["config"].get("providers"), dict) else {}
                for pid, p in provs.items():
                    if not isinstance(p, dict):
                        continue
                    burl = str(p.get("baseURL") or "")
                    if str(pid).lower().startswith("basalt") and _is_local_url(burl):
                        models = p.get("models") if isinstance(p.get("models"), list) else []
                        first = models[0] if models and isinstance(models[0], dict) else {}
                        url_hit = burl
                        model_hit = str(first.get("id") or info.get("model") or "")
                        info["provider"] = str(pid)
            if x.get("id") == "agent-default-model" and isinstance(x.get("config"), dict):
                cfg = x["config"]
                if str(cfg.get("provider") or "").lower().startswith("basalt"):
                    info["default"] = {"provider": cfg.get("provider"), "model": cfg.get("model")}
        info["profiles"].append({"name": prof.name, "path": str(prof / "cordis.patch.yml")})
    info["url"] = url_hit
    if model_hit:
        info["model"] = model_hit
    info["paired"] = bool(url_hit) and bool(info.get("default"))
    return info


def pair_dsh(url: str, model_id: str, context: int | None, api_key: str = AGENT_PAIR_API_KEY) -> dict:
    home = dsh_home()
    profiles = _dsh_profiles(home)
    if not profiles:
        raise LauncherError("未检测到 DeepSeek Harness（缺少 ~/.dsh/profiles 下的 desktop / web 配置）", "DSH_MISSING")
    results = []
    for prof in profiles:
        results.append(_pair_dsh_profile(prof / "cordis.patch.yml", url, model_id, context, api_key))
    return {"agent": "deepseek-harness", "url": url, "model": model_id, "provider": results[0]["provider"],
            "apiKey": api_key, "targets": results, "home": str(home)}


# ------------------------------------------------------------------ WorkBuddy

_WB_TEMPLATE = {
    "vendor": "Custom",
    "apiKey": AGENT_PAIR_API_KEY,
    "supportsToolCall": True,
    "supportsImages": True,
    "supportsReasoning": True,
    "useCustomProtocol": False,
    "reasoning": {"defaultEffort": "high", "supportedEfforts": ["low", "high", "xhigh"], "canDisableThinking": False},
    "maxOutputTokens": 65536,
}
_WB_MAX_INPUT_CAP = 524000


def _wb_managed(entry: dict) -> bool:
    return bool(isinstance(entry, dict) and entry.get("_basaltConsoleManaged"))


def _wb_basalt_entry(entry: dict, url: str = "", model_id: str = "") -> bool:
    """是否为启动器写入的 Basalt 自定义模型条目。

    WorkBuddy 保存 models.json 时可能会丢弃 `_basaltConsoleManaged` 标记，
    因此同时按「本机地址 + 当前模型 ID / 当前 API 地址」识别，避免重复配对产生重复条目。
    """
    if not isinstance(entry, dict):
        return False
    if _wb_managed(entry):
        return True
    eurl = str(entry.get("url") or "")
    if not _is_local_url(eurl):
        return False
    if model_id and str(entry.get("id") or "") == str(model_id):
        return True
    if url and eurl.rstrip("/") == str(url).rstrip("/"):
        return True
    return False


def wb_status(url: str = "", model_id: str = "") -> dict:
    home = workbuddy_home()
    path = home / "models.json"
    info = {"installed": home.is_dir() and path.is_file(), "path": str(path), "paired": False, "model": "",
            "url": "", "entries": []}
    if not info["installed"]:
        info["path"] = str(path)
        return info
    try:
        items = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        info["error"] = "models.json 解析失败"
        return info
    if not isinstance(items, list):
        info["error"] = "models.json 结构不是数组"
        return info
    for it in items:
        if _wb_basalt_entry(it, url, model_id):
            info["entries"].append({"id": it.get("id"), "url": it.get("url")})
            if _is_local_url(it.get("url", "")) and it.get("id"):
                info["paired"] = True
                info["model"] = str(it.get("id"))
                info["url"] = str(it.get("url"))
    return info


def pair_workbuddy(url: str, model_id: str, context: int | None, api_key: str = AGENT_PAIR_API_KEY) -> dict:
    home = workbuddy_home()
    path = home / "models.json"
    if not home.is_dir():
        raise LauncherError("未检测到 WorkBuddy（缺少 ~/.workbuddy 目录）", "WORKBUDDY_MISSING")
    items = []
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise LauncherError(f"WorkBuddy 的 models.json 解析失败：{exc}", "WB_INVALID") from exc
        if isinstance(raw, list):
            items = raw
        elif isinstance(raw, dict) and isinstance(raw.get("models"), list):
            items = raw["models"]
        else:
            raise LauncherError("WorkBuddy 的 models.json 结构不受支持", "WB_SHAPE")

    template = next((it for it in items if _wb_managed(it)), None)
    new_entry = dict(_WB_TEMPLATE)
    if isinstance(template, dict):
        for k, v in template.items():
            if k not in ("_basaltConsoleManaged", "id", "name", "url", "maxInputTokens"):
                new_entry[k] = v
    new_entry["_basaltConsoleManaged"] = True
    new_entry["id"] = model_id
    new_entry["name"] = model_id
    new_entry["url"] = url
    new_entry["apiKey"] = api_key
    if context:
        new_entry["maxInputTokens"] = int(min(int(context), _WB_MAX_INPUT_CAP))
    if not isinstance(new_entry.get("reasoning"), dict):
        new_entry["reasoning"] = dict(_WB_TEMPLATE["reasoning"])

    kept = []
    insert_at = None
    replaced = 0
    for it in items:
        if _wb_basalt_entry(it, url, model_id):
            replaced += 1
            if insert_at is None:
                insert_at = len(kept)
            continue
        kept.append(it)
    if insert_at is None:
        insert_at = len(kept)
    kept.insert(insert_at, new_entry)

    backup = _backup(path) if path.is_file() else ""
    _atomic_write(path, json.dumps(kept, ensure_ascii=False, indent=2) + "\n")
    return {"agent": "workbuddy", "url": url, "model": model_id, "apiKey": api_key, "path": str(path),
            "backup": backup, "replaced": replaced, "total": len(kept)}


# ------------------------------------------------------------------ 汇总

def agents_status(api_url: str = "", model_id: str = "") -> dict:
    return {"deepseek-harness": dsh_status(), "workbuddy": wb_status(api_url, model_id)}


def pair_agent(agent: str, url: str, model_id: str, context: int | None = None) -> dict:
    agent = str(agent or "").strip().lower()
    if not url or not re.match(r"^https?://", url):
        raise LauncherError("API 地址无效", "BAD_URL")
    if not model_id:
        raise LauncherError("无法确定模型 ID（请先选择模型并启动引擎）", "NO_MODEL")
    if agent in ("deepseek-harness", "dsh", "deepseek"):
        return pair_dsh(url, model_id, context)
    if agent in ("workbuddy", "wb"):
        return pair_workbuddy(url, model_id, context)
    raise LauncherError(f"不支持的 Agent：{agent}", "BAD_AGENT")
