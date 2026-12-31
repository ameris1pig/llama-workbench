#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Local LLM workbench backend.

Reads process / RAM / GPU state and starts or stops llama-server instances.
Listens on 0.0.0.0 so other LAN machines can open the page; set the
environment variable WB_BIND=127.0.0.1 to restrict it to this machine only.
No third-party dependencies.
"""
import ctypes
import bench_all
import engine_storage
import engine_versions
import update_guard
import model_download, model_library
import lan_tls
import ssl
import json
import os
import platform
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from datetime import datetime

if sys.version_info < (3, 9):
    print("FATAL: 需要 Python 3.9+，当前是 %s" % sys.version.split()[0], flush=True)
    sys.exit(1)
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

if __package__:
    from . import performance
else:
    import performance

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
WB_META = json.loads((HERE / "version.json").read_text(encoding="utf-8"))
WB_VERSION = str(WB_META.get("version") or "0.0.0")
WB_GITHUB = str(WB_META.get("github") or "").strip().rstrip("/")
_WB_UPDATE_CACHE = {"ts": 0, "data": None}


def _ver_parts(text):
    text = re.sub(r"^[vV]\s*", "", str(text or ""))
    out = []
    for part in re.split(r"[^0-9]+", text):
        if part:
            out.append(int(part))
    return out or [0]


def _ver_newer(latest, current):
    a, b = _ver_parts(latest), _ver_parts(current)
    n = max(len(a), len(b))
    a += [0] * (n - len(a))
    b += [0] * (n - len(b))
    return a > b


def _github_slug():
    slug = WB_GITHUB
    if slug.startswith("https://github.com/"):
        slug = slug[len("https://github.com/"):]
    return slug.strip("/")


def workbench_update(force=False):
    now = time.time()
    if not force and _WB_UPDATE_CACHE["data"] and now - _WB_UPDATE_CACHE["ts"] < 600:
        return _WB_UPDATE_CACHE["data"]
    info = {"ok": True, "current": WB_VERSION, "latest": WB_VERSION,
            "newer": False, "url": WB_GITHUB, "tag": ""}
    slug = _github_slug()
    if slug != update_guard.REPO:
        return dict(ok=False, error='非官方更新源')
    if slug and '/' in slug:
        api = "https://api.github.com/repos/%s/releases/latest" % slug
        req = urllib.request.Request(api, headers={"User-Agent": "llama-workbench", "Accept": "application/vnd.github+json"})
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                body = json.loads(resp.read().decode("utf-8", "replace"))
            info.update(update_guard.release(body))
            info['newer'] = _ver_newer(info['latest'], WB_VERSION)
        except Exception as e:
            info.update(ok=False, error=str(e))
    _WB_UPDATE_CACHE.update(ts=now, data=info)
    return info


_ADMIN_GATE = threading.Lock()


def _supervise_update(prepared, rollback):
    # The main serving loop can finish; this non-daemon thread remains the supervisor.
    time.sleep(0.9)
    try:
        _HTTPD.shutdown()
        _HTTPD.server_close()
        update_guard.switch(ROOT, WORKBENCH_PORT, prepared, rollback)
    except Exception as error:
        print('升级异常，备份已保留：', error, flush=True)


def apply_workbench_update(rollback=False, expected=None):
    if not _RESTART_LOCK.acquire(blocking=False):
        return dict(ok=False, error='正在更新、重启或关闭')
    started = False
    pending = None
    try:
        if model_download.job.get('running') or any(j.get('state') in ('queued','running') for j in ENGINE_JOBS.copy().values()):
            return dict(ok=False, error='请等待模型下载或引擎任务结束')
        if any(not p.get('ready_seen') for p in PENDING.copy().values()):
            return dict(ok=False, error='请等待模型启动完成')
        if BIND_HOST not in ('127.0.0.1', '0.0.0.0', 'localhost'):
            return dict(ok=False, error='当前绑定地址无法进行本机健康检查，请使用离线升级包')
        info = None if rollback else workbench_update(force=True)
        if info is not None:
            if not info['ok']:
                return info
            if not info['newer']:
                return dict(ok=True, already=True, latest=WB_VERSION)
            if expected and expected != info['latest']:
                return dict(ok=False, error='发布版本已变化，请刷新后确认')
        prepared = update_guard.prepare(ROOT, WB_VERSION, info)
        store, folder, plan, marker = prepared
        update_guard.write_json(store / 'pending.json', marker)
        pending = store / 'pending.json'
        threading.Thread(target=_supervise_update, args=(prepared, rollback), daemon=False).start()
        started = True
        return dict(ok=True, old_pid=os.getpid(), latest=marker['new'], previous=WB_VERSION)
    except Exception as exc:
        return dict(ok=False, error=str(exc))
    finally:
        if not started:
            _RESTART_LOCK.release()
            if pending:
                pending.unlink(missing_ok=True)


# Windows 下后端可能以无控制台方式运行（重启按钮/分离启动），
# 所有临时子进程都加 CREATE_NO_WINDOW，避免每 2 秒轮询弹出终端窗口。
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def pick_runtime():
    """自动选用版本号最高的 llama-b* 运行时；可用 WB_RUNTIME 覆盖。"""
    env = os.environ.get("WB_RUNTIME", "").strip()
    if env and (Path(env) / "llama-server.exe").exists():
        return Path(env)
    selected = engine_storage._json(HERE/'llama-active.json').get('folder')
    if isinstance(selected,str) and re.fullmatch(r'llama-b\d+-cu124',selected) and engine_versions.llama_ok(ROOT/selected):
        return ROOT/selected
    cands = []
    for d in ROOT.glob("llama-b*"):
        if (d / ".incomplete").exists() or d.name.endswith('.incomplete') or '.old-' in d.name:
            continue
        if (d / "llama-server.exe").exists():
            m = re.search(r"llama-b(\d+)", d.name)
            cands.append((int(m.group(1)) if m else 0, d))
    if cands:
        cands.sort(reverse=True)
        return cands[0][1]
    return ROOT / "llama-b12359-cu124"


RUNTIME = pick_runtime()
EXE = RUNTIME / "llama-server.exe"
os.environ["PATH"] = str(RUNTIME) + os.pathsep + os.environ.get("PATH", "")
# 模型库根目录：WB_MODELS 环境变量 > workbench/config.json > 相邻或内置 MODELS
CONFIG_FILE = HERE / "config.json"


def _load_models_dir():
    env = os.environ.get("WB_MODELS", "").strip()
    if env:
        return Path(env)
    try:
        d = json.loads(CONFIG_FILE.read_text(encoding="utf-8")) or {}
        v = str(d.get("models_dir") or "").strip()
        if v:
            return Path(v)
    except Exception:
        pass
    for candidate in (ROOT.parent / "MODELS", ROOT / "MODELS"):
        if candidate.is_dir():
            return candidate
    return ROOT / "MODELS"


MODELS = _load_models_dir()

from access import Access
ACCESS = Access(CONFIG_FILE)
LOGDIR = ROOT / "logs" / "workbench"
HTML = HERE / "index.html"
LAN_IP_FALLBACK = "127.0.0.1"
DEFAULT_PORT = 8090
WORKBENCH_PORT = DEFAULT_PORT
# 0.0.0.0 = 局域网内其他电脑可访问；WB_BIND=127.0.0.1 则仅本机
BIND_HOST = os.environ.get("WB_BIND", "0.0.0.0").strip() or "0.0.0.0"


def detect_lan_ip():
    """Best-effort primary LAN IPv4. Sends no packets (UDP connect is local)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 9))
            ip = s.getsockname()[0]
        finally:
            s.close()
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except Exception:
        pass
    return LAN_IP_FALLBACK


LAN_IP = detect_lan_ip()

# 控制台上下文刻度（8 档，8K → 1M）：加载前选择，仅对 ctx_selectable=True 的模型生效
# 512K / 1M 需 YaRN 扩展，系数沿用已验证的 Strata 配置。
CTX_STOPS = [("8", 8192), ("16", 16384), ("32", 32768), ("64", 65536),
             ("128", 131072), ("256", 262144), ("512", 524288), ("1024", 1048576)]
CTX_PRESETS = dict(CTX_STOPS)
CTX_ROPE = {"512": ("yarn", "2"), "1024": ("yarn", "4")}

# ---- Strata 引擎（独立运行时，仅 Qwen4 可用；强制双卡，首次加载约 3–5 分钟）----
LOCALAPP = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
USERPROFILE = Path(os.environ.get("USERPROFILE", Path.home()))
STRATA_LOCAL = Path(os.environ.get("WB_STRATA_LOCAL", str(LOCALAPP / "Strata")))
MAG_LOCAL = Path(os.environ.get("WB_MAG_LOCAL", str(USERPROFILE / ".magnitude")))


def default_strata_cmd():
    env = os.environ.get("WB_STRATA_CMD", "").strip()
    return Path(env) if env else STRATA_LOCAL / "terminal" / "current" / "bin" / "strata.cmd"


def installed_mag_cmd():
    env = os.environ.get("WB_MAG_CMD", "").strip()
    return Path(env) if env else LOCALAPP / "Programs" / "Magnitude CLI" / "magnitude.exe"


def default_mag_cmd():
    version = engine_storage._json(HERE/'magnitude-active.json').get('folder')
    if not os.environ.get('WB_MAG_CMD') and isinstance(version,str) and engine_versions.mag_ready(MAG_LOCAL,version):
        return engine_versions.mag_backup(MAG_LOCAL,version)
    return installed_mag_cmd()


STRATA_CMD = default_strata_cmd()
STRATA_TEMPLATE = Path(os.environ.get("WB_STRATA_TEMPLATE", str(HERE / "strata-template.json")))
STRATA_PROFILE = LOGDIR / "strata-qwen4.json"

# ---- Magnitude 引擎（独立服务 127.0.0.1:10100；自动占用显卡并按模型调优）----
MAG_CMD = default_mag_cmd()
MAG_PORT = int(os.environ.get("WB_MAG_PORT", "10100"))
MAG_LOG = LOGDIR / "magnitude.log"
MAG_HUB = Path(os.environ.get("WB_MAG_HUB", str(MAG_LOCAL / "models" / "hub")))
MAG_IQL_FILE = MAG_HUB / "models--ISTA-DASLab--Qwen4-35B-A3B-GSQ-RCO-GGUF" / "snapshots" / \
    "97be0ad8caca2bdc547333da095d8551bc8019c2" / "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf"
MAG_STATE = {"ts": 0.0, "data": None}
MAG_READY_TAGS = ("loaded", "ready", "active")
MAG_LOADING_TAGS = ("loading", "starting", "resuming", "preparing")
MAG_INACTIVE_TAGS = ("unloaded", "stopped", "failed", "error")

DSPINE_REPO = "https://github.com/Ajay9o9/llama.cpp.git"
DSPINE_STATE = ROOT / "dspine-runtime" / "active.json"
DSPINE_LATEST = ""


def _dspine_paths():
    base = DSPINE_STATE.parent
    try:
        data = json.loads(DSPINE_STATE.read_text(encoding="utf8"))
        paths = []
        for key in ("active", "previous"):
            name = data[key]
            if not re.fullmatch(r"base|[0-9a-f]{40}", name):
                raise ValueError(name)
            paths.append((base if name == "base" else base / name) / "llama-server.exe")
        if paths[0].is_file():
            return paths
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return [base / "llama-server.exe", None]


DSPINE_EXE, DSPINE_PREVIOUS = _dspine_paths()
DSPINE_DRAFT = "aj9o9__Qwen3.8-27B-DSpine-b16-GGUF/Qwen3.8-27B-DSpine-b16-Q4_K_M.gguf"


# builtin_models.py
"""Each call returns a fresh, independently mutable catalog."""
MUSE_RELEASE = "Muse-Glimmer-1.5-30B-Uncensored-HauhauCS-Aggressive"


def builtin_catalog(mag_iql_file, dspine_draft):
    # 每项：id / name / alias / port / file / mmproj / ctx / max_ctx /
    #       vision / tg / role / extra / ctx_selectable / weight_bytes
    #       （可选）pin_gpu 固定显卡（忽略界面选择）/ ctx_safe 本机推荐上下文上限
    # extra 中不写 -c，由启动参数按控制台所选上下文统一追加。
    catalog = [
        {
            "id": "qwen4-35b-a3b",
            "name": "Qwen4-35B-A3B (Ultra IQ1_M)",
            "alias": "qwen4-35b-a3b",
            "port": 8080,
            "file": "unsloth__Qwen4-35B-A3B-GGUF/Qwen4-35B-A3B-UD-IQ1_M-00001-of-00002.gguf",
            "mmproj": "unsloth__Qwen4-35B-A3B-GGUF/mmproj-F16.gguf",
            "ctx": 262144,
            "max_ctx": 1048576,
            "vision": True,
            "tg": None,
            "role": "170 ts 草稿·摘要（1-bit，质量有限，不建议编程主力）",
            "extra": ["-ngl", "999", "-fa", "on", "--jinja", "-np", "1",
                      "-ctk", "q8_0", "-ctv", "q8_0",
                      "--temp", "0.7", "--top-p", "0.8", "--top-k", "20",
                      "--repeat-penalty", "1.05"],
            "ctx_selectable": True,
            "weight_bytes": 22346033948,
            "ctx_safe": 262144,
            "engines": ["llamacpp", "strata", "magnitude"],
            "magnitude_id": "local:qwen4-35b-a3b-iq1_m:18857d309e2d",
        },
        {
            "id": "qwen4-35b-a3b-iq4xs",
            "name": "Qwen4-35B-A3B (UD-IQ4_XS)",
            "alias": "qwen4-35b-a3b-iq4xs",
            "port": 8081,
            "file": "unsloth__Qwen4-35B-A3B-GGUF/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf",
            "mmproj": "unsloth__Qwen4-35B-A3B-GGUF/mmproj-F16.gguf",
            "ctx": 262144,
            "max_ctx": 1048576,
            "vision": True,
            "tg": None,
            "role": "120 ts 质量优先（29.8G，建议走 Magnitude 分层）",
            "extra": ["-ngl", "999", "-fa", "on", "--jinja", "-np", "1",
                      "-ctk", "q8_0", "-ctv", "q8_0",
                      "--temp", "0.7", "--top-p", "0.8", "--top-k", "20",
                      "--repeat-penalty", "1.05"],
            "ctx_selectable": True,
            "weight_bytes": 32036540704,
            "ctx_safe": 262144,
            "engines": ["llamacpp", "magnitude"],
            "magnitude_id": "local:qwen4-35b-a3b-iq4_xs:177c4638b254",
        },
        {
            "id": "qwen4-35b-a3b-mag-iq3",
            "name": "Qwen4-35B-A3B (GSQ-RCO IQ3_XXS)",
            "alias": "qwen4-35b-a3b-iq3",
            "port": 0,
            "file": "ISTA-DASLab__Qwen4-35B-A3B-GSQ-RCO-GGUF/" + mag_iql_file.name,
            "mmproj": None,
            "ctx": 1048576,
            "max_ctx": 1048576,
            "vision": True,
            "tg": None,
            "role": "265 ts 旗舰推理 · Magnitude 专用",
            "extra": [],
            "ctx_selectable": False,
            "weight_bytes": 38991587968,
            "ctx_safe": 262144,
            "engines": ["magnitude"],
            "magnitude_id": "hf:ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF/Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf",
        },
        {
            "id": "muse-glimmer-15-30b",
            "name": "Muse Glimmer 1.5 30B (UD-Q4_K_XL)",
            "alias": "muse-glimmer-1.5-30b",
            "port": 8086,
            "file": "unsloth__Muse-Glimmer-1.5-30B-GGUF/Muse-Glimmer-1.5-30B-UD-Q4_K_XL.gguf",
            "draft": "unsloth__Muse-Glimmer-1.5-30B-GGUF/dflash-Muse-Glimmer-1.5-30B-Q4_K_M.gguf",
            "draft_min": 2,
            "draft_max": 16,
            "draft_default": 6,
            "mmproj": "unsloth__Muse-Glimmer-1.5-30B-GGUF/mmproj-Muse-Glimmer-1.5-30B-Q8_0.gguf",
            "ctx": 262144,
            "max_ctx": 262144,
            "vision": True,
            "tg": None,
            "role": "100 ts 稠密多模态 Agent · 编程主力之一",
            "extra": ["-ngl", "999", "-fa", "on", "--jinja", "-np", "1",
                      "-ctk", "q8_0", "-ctv", "q8_0",
                      "--no-mmproj-offload",
                      "--temp", "1.0", "--top-p", "0.95", "--top-k", "64"],
            "ctx_selectable": True,
            "weight_bytes": 15686273120,
            "ctx_safe": 262144,
            "engines": ["llamacpp"],
        },
        {
            "id": "qwen4-35b-a3b-uncensored",
            "name": "Qwen4-35B-A3B Uncensored (Q4X-r4)",
            "alias": "qwen4-35b-a3b-uncensored",
            "port": 8082,
            "file": "matheusbgodoi__Qwen4-35B-A3B-Uncensored-GGUF/Qwen4-35B-A3B-Q4X-r4-uncensored.gguf",
            "ple": "matheusbgodoi__Qwen4-35B-A3B-Uncensored-GGUF/Qwen4-35B-A3B-engram-Q8_0.gguf",
            "mmproj": "matheusbgodoi__Qwen4-35B-A3B-Uncensored-GGUF/Qwen4-35B-A3B-mmproj-F16.gguf",
            "ctx": 262144,
            "max_ctx": 262144,
            "vision": True,
            "tg": None,
            "role": "120 ts 未审查 · 262K 上下文、视觉（单卡）",
            "extra": ["-ngl", "999", "-fit", "off", "-fa", "on", "--jinja", "-np", "1",
                      "-ctk", "q8_0", "-ctv", "q8_0", "-b", "2048", "-ub", "256",
                      "--spec-type", "draft-mtp,ngram-mod", "--spec-draft-n-max", "1",
                      "--spec-draft-n-ubatch", "64", "-t", "8", "--cache-ram", "4096",
                      "--no-mmproj-offload",
                      "--temp", "1.0", "--top-p", "0.95", "--top-k", "20", "--min-p", "0.0"],
            "ctx_selectable": False,
            "weight_bytes": 19173163328,
            "ctx_safe": 262144,
            "engines": ["llamacpp"],
        },
        {
            "id": "qwen38-27b",
            "name": "Qwen3.8-27B (UD-Q5_K_XL)",
            "alias": "qwen3.8-27b",
            "port": 8083,
            "file": "unsloth__Qwen3.8-27B-GGUF/Qwen3.8-27B-UD-Q5_K_XL.gguf",
            "mmproj": "unsloth__Qwen3.8-27B-GGUF/mmproj-F16.gguf",
            "ctx": 262144,
            "max_ctx": 262144,
            "vision": True,
            "tg": None,
            "role": "30 ts 稠密 · 质量优先（慢，适合审阅/长文）",
            "extra": ["-ngl", "999", "-fa", "on", "--jinja", "-np", "1",
                      "-ctk", "q8_0", "-ctv", "q8_0",
                      "--temp", "1.0", "--top-p", "0.95", "--top-k", "20",
                      "--min-p", "0.0", "--repeat-penalty", "1.0"],
            "ctx_selectable": True,
            "weight_bytes": 20976962464,
            "ctx_safe": 262144,
            "engines": ["llamacpp"],
        },
        {
            "id": "qwen38-27b-uncensored",
            "name": "Qwen3.8-27B Uncensored (Q4_K_M)",
            "alias": "qwen3.8-27b-uncensored",
            "port": 8087,
            "file": "JonathanColetti__Qwen3.8-27B-Uncensored-GGUF/Qwen3.8-27B-Uncensored-Q4_K_M.gguf",
            "mmproj": "JonathanColetti__Qwen3.8-27B-Uncensored-GGUF/mmproj-Qwen3.8-27B-Uncensored-F16.gguf",
            "ctx": 65536,
            "max_ctx": 262144,
            "vision": True,
            "tg": None,
            "role": "80 ts 未审查 · 编程/长文主力（单卡）",
            "extra": ["-ngl", "999", "-fa", "on", "--jinja", "-np", "1",
                      "-ctk", "q4_0", "-ctv", "q4_0",
                      "--spec-type", "draft-mtp", "--spec-draft-n-max", "2",
                      "--no-mmproj-offload",
                      "--temp", "1.0", "--top-p", "0.95", "--top-k", "20",
                      "--min-p", "0.0", "--repeat-penalty", "1.0"],
            "ctx_selectable": True,
            "weight_bytes": 16810714528,
            "ctx_safe": 262144,
            "engines": ["llamacpp"],
        },
        {
            "id": "qwen35-9b", "name": "Qwen3.5-9B (Q5_K_M)", "alias": "qwen3.5-9b",
            "port": 8084, "file": "unsloth__Qwen3.5-9B-GGUF/Qwen3.5-9B-Q5_K_M.gguf",
            "mmproj": "unsloth__Qwen3.5-9B-GGUF/mmproj-F16.gguf",
            "ctx": 32768, "max_ctx": 262144, "ctx_selectable": True,
            "vision": False, "tg": None, "role": "轻量多模态助手",
            "extra": ["-ngl", "999", "-fa", "on", "--jinja", "-np", "1", "-ctk", "q8_0", "-ctv", "q8_0"],
            "weight_bytes": 6577841376, "engines": ["llamacpp"],
        },
        {
            "id": "qwen3-embedding-4b", "name": "Qwen3-Embedding-4B (Q4_K_M)",
            "alias": "qwen3-embedding-4b", "port": 8088,
            "file": "Qwen__Qwen3-Embedding-4B-GGUF/Qwen3-Embedding-4B-Q4_K_M.gguf",
            "mmproj": None, "ctx": 8192, "max_ctx": 32768, "ctx_selectable": True,
            "embedding": True, "vision": False, "tg": None, "role": "向量检索 · /v1/embeddings",
            "extra": ["-ngl", "999", "-np", "1", "--embedding", "--pooling", "last", "-b", "2048", "-ub", "2048"],
            "weight_bytes": 2496703776, "engines": ["llamacpp"],
        },
    ]


    def dspine_profile(quant, port, ctx, n):
        base = next(c for c in catalog if c["id"] == "qwen38-27b")
        mid = "qwen38-27b-dspine-" + quant[:2].lower()
        return dict(base, id=mid, alias=mid, port=port, dspine=True,
                    name=f"Qwen3.8-27B (UD-{quant} · DSpine)",
                    file=base["file"].replace("Q5_K_XL", quant), weight_bytes=None,
                    ctx=ctx, max_ctx=65536, ctx_safe=ctx, vision=False, mmproj=None,
                    draft=dspine_draft, draft_min=1, draft_max=15, draft_default=n,
                    role="DSpine · 仅文本", extra=base["extra"] + [
                        "--spec-type", "draft-dflash", "--spec-draft-ngl", "999",
                        "--spec-draft-type-k", "q8_0", "--spec-draft-type-v", "q8_0"])


    catalog.append(dspine_profile("Q4_K_M", 8092, 8192, 12))
    catalog.append({
        "id": "muse-glimmer-15-30b-uncensored", "name": "Muse Glimmer 1.5 30B Uncensored (HauhauCS Q4_K_P)",
        "alias": "muse-glimmer-1.5-uncensored", "port": 8085,
        "file": f"HauhauCS__{MUSE_RELEASE}/{MUSE_RELEASE}-Q4_K_P.gguf",
        "mmproj": f"HauhauCS__{MUSE_RELEASE}/mmproj-{MUSE_RELEASE}-f16.gguf",
        "ctx": 8192, "max_ctx": 262144, "ctx_selectable": True,
        "vision": True, "tg": None, "role": "HauhauCS Aggressive · 多模态",
        "extra": ["-ngl", "999", "-fa", "on", "--jinja", "-np", "1",
                  "--no-mmproj-offload"],
        "weight_bytes": 18441129344, "engines": ["llamacpp"],
    })
    return catalog


CATALOG = builtin_catalog(MAG_IQL_FILE, DSPINE_DRAFT)

# ---- 用户自定义模型目录（models_extra.json 覆盖层）----
# 内置 CATALOG 之上叠加用户在控制台「编辑模型列表」中新增/删除的条目；
# 配置只提供启动参数，列表以模型库实际文件为准。
MODELS_EXTRA_FILE = HERE / "models_extra.json"
_MODELS_EXTRA = {"mtime": None, "data": None}
_MODELS_LOCK = threading.RLock()
BASE_CATALOG = list(CATALOG)


def _load_models_extra():
    try:
        st = MODELS_EXTRA_FILE.stat()
    except OSError:
        _MODELS_EXTRA.update(mtime=None, data=None)
        return {"remove": [], "add": []}
    if _MODELS_EXTRA["data"] is not None and _MODELS_EXTRA["mtime"] == st.st_mtime:
        return _MODELS_EXTRA["data"]
    try:
        d = json.loads(MODELS_EXTRA_FILE.read_text(encoding="utf-8")) or {}
    except Exception:
        d = {}
    if not isinstance(d, dict):
        d = {}
    d.setdefault("remove", [])
    d.setdefault("add", [])
    _MODELS_EXTRA.update(mtime=st.st_mtime, data=d)
    return d


def _save_models_extra(d):
    tmp = MODELS_EXTRA_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(MODELS_EXTRA_FILE)
    _MODELS_EXTRA.update(mtime=MODELS_EXTRA_FILE.stat().st_mtime, data=d)


def _profiles():
    profiles = list(BASE_CATALOG)
    additions = _load_models_extra().get('add', [])
    if not isinstance(additions, list):
        print('models_extra.json: add 应为数组，已忽略')
        return profiles
    for index, entry in enumerate(additions):
        try:
            if not isinstance(entry, dict) or not _valid_rel_gguf(entry.get('file')):
                raise ValueError('权重路径无效')
            row = dict(entry)
            for field in ('file', 'mmproj', 'draft', 'ple'):
                if row.get(field) is not None:
                    if not _valid_rel_gguf(row[field]):
                        raise ValueError(field + ' 路径无效')
                    row[field] = row[field].strip().replace(chr(92), '/')
            port = _int_field(row.get('port'))
            if port is None or not 1024 <= port <= 65535 or port in (WORKBENCH_PORT, MAG_PORT):
                raise ValueError('端口无效')
            row['port'] = port
            for field in ('ctx', 'max_ctx', 'ctx_safe', 'weight_bytes'):
                if row.get(field) is not None:
                    number = _int_field(row[field])
                    if number is None or number <= 0:
                        raise ValueError(field + ' 数值无效')
                    row[field] = number
            if row.get('ctx') and row.get('max_ctx') and row['ctx'] > row['max_ctx']:
                raise ValueError('默认上下文超过上限')
            for field in ('id','name','alias','role'):
                if row.get(field) is not None and not isinstance(row[field], str):
                    raise ValueError(field + ' 应为字符串')
            for field in ('vision','ctx_selectable'):
                if row.get(field) is not None and not isinstance(row[field], bool):
                    raise ValueError(field + ' 应为布尔值')
            for field in ('engines','extra'):
                value = row.get(field, [])
                if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
                    raise ValueError(field + ' 应为字符串列表')
            profiles.append(row)
        except (ValueError, OverflowError) as exc:
            print(f'models_extra.json: 忽略 add[{index}]：{exc}')
    return profiles


def _refresh_catalog():
    rows = model_library.scan(MODELS, _profiles(), (WORKBENCH_PORT, MAG_PORT))
    CATALOG[:] = rows


def _remove_model(payload):
    mid = payload.get('id')
    files, stamp = model_library.plan(MODELS, CATALOG, mid)
    if payload['action'] == 'preview-remove':
        return dict(ok=True, files=list(map(str, files)), stamp=stamp)
    if payload.get('stamp') != stamp:
        raise ValueError('文件已变化，请重新确认')
    procs = _psutil_procs()
    if (procs is None or model_download.job.get('running') or
            any(r.get('mid') == mid or not r.get('ready_seen') for r in list(PENDING.values()))):
        raise ValueError('无法核实占用，或有模型正在启动、下载，请稍后再试')
    target = next(c for c in CATALOG if c['id'] == mid)
    for proc in procs:
        cmd = proc.get('cmd','').casefold()
        if (not cmd or any(p.name.casefold() in cmd for p in files)
                or target['alias'].casefold() in cmd or str(target['port']) in cmd.split()
                or (is_strata_cmd(cmd) and (target.get('strata_bundle') or target['file'] == model_library.ULTRA))):
            raise ValueError('模型正在使用，请先停止对应实例')
    if mag_state(force=True).get('active'):
        raise ValueError('Magnitude 正在使用模型，请先停止对应实例')
    if model_library.plan(MODELS, CATALOG, mid)[1] != stamp:
        raise ValueError('文件已变化，请重新确认')
    removed = []
    try:
        for p in files:
            p.unlink()
            removed.append(p.name)
    except OSError as exc:
        raise ValueError(f'已删除 {len(removed)} 个文件，删除失败：{exc}') from exc
    finally:
        _refresh_catalog()
    return dict(ok=True, msg=f'已删除 {len(removed)} 个模型文件', models=catalog())


def _valid_rel_gguf(p):
    if not isinstance(p, str) or not p.strip():
        return False
    p = p.strip().replace("\\", "/")
    if p.startswith("/") or ":" in p:
        return False
    if any(seg in ("", ".", "..") for seg in p.split("/")):
        return False
    return p.lower().endswith(".gguf")


def _int_field(v):
    if isinstance(v, bool):
        return None
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):
        return None


def models_edit(payload):
    action = payload.get('action')
    try:
        if action in ('remove', 'preview-remove'):
            with LOCK, _MODELS_LOCK, model_download.lock:
                _refresh_catalog()
                return _remove_model(payload)
        with _MODELS_LOCK:
            before = {c['file'] for c in CATALOG}
            _refresh_catalog()
            if action == 'refresh':
                after = {c['file'] for c in CATALOG}
                return dict(ok=True, models=catalog(), msg=f'共 {len(after)} 个模型，新增 {len(after-before)} 个，移除 {len(before-after)} 个')
            return _add_model(payload)
    except (OSError, ValueError) as exc:
        return dict(ok=False, error=str(exc), models=catalog())


def _add_model(payload):
    action = payload.get('action')
    if action == 'add':
        m = payload.get("model") or {}
        if not isinstance(m, dict):
            return {"ok": False, "error": "模型数据无效"}
        mid = str(m.get("id") or "").strip()
        name = str(m.get("name") or "").strip()
        alias = str(m.get("alias") or mid).strip()
        port = _int_field(m.get("port"))
        file = str(m.get("file") or "").strip().replace("\\", "/")
        mmproj = str(m.get("mmproj") or "").strip().replace("\\", "/") or None
        ctx = _int_field(m.get("ctx"))
        max_ctx = _int_field(m.get("max_ctx"))
        if not re.match(r"^[a-z0-9][a-z0-9-]{1,47}$", mid):
            return {"ok": False, "error": "标识需为 2–48 个小写字母/数字/连字符，如 qwen3-8b"}
        if not name or len(name) > 80:
            return {"ok": False, "error": "请填写模型名称（不超过 80 个字符）"}
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", alias) or len(alias) > 64:
            return {"ok": False, "error": "别名只能用字母、数字、点、下划线、连字符"}
        if port is None or not 1024 <= port <= 65535:
            return {"ok": False, "error": "端口需为 1024–65535 的整数"}
        if port in (WORKBENCH_PORT, MAG_PORT):
            return {"ok": False, "error": "端口 %d 已被工作台 / Magnitude 占用" % port}
        if any(c.get("port") == port for c in CATALOG + _profiles()):
            return {"ok": False, "error": "端口 %d 已被其他模型使用" % port}
        if not _valid_rel_gguf(file):
            return {"ok": False, "error": "权重文件需为模型库内的相对路径 .gguf，如 unsloth__X/model.gguf"}
        if mmproj is not None and not _valid_rel_gguf(mmproj):
            return {"ok": False, "error": "视觉投影文件需为模型库内的相对路径 .gguf"}
        if ctx is None or not 1024 <= ctx <= 1048576 or ctx % 1024:
            return {"ok": False, "error": "上下文需为 1024–1048576 且为 1024 的倍数"}
        if max_ctx is None or max_ctx < ctx or max_ctx > 1048576 or max_ctx % 1024:
            return {"ok": False, "error": "最大上下文需不小于上下文、为 1024 的倍数"}
        if any(c.get("id") == mid for c in CATALOG + _profiles()):
            return {"ok": False, "error": "标识「%s」已存在" % mid}
        if not any(c['file'] == file for c in CATALOG):
            return dict(ok=False, error='请先将完整 GGUF 权重放入模型库')
        if any(c['file'] == file for c in _profiles()):
            return dict(ok=False, error='此文件已有启动配置')
        if mmproj and (not model_library.AUX.search(Path(mmproj).name) or 'mmproj' not in Path(mmproj).name.lower() or not (MODELS/mmproj).is_file()):
            return dict(ok=False, error='请选择库内已有的 mmproj 视觉文件')
        wb = _int_field(m.get("weight_bytes"))
        mp = MODELS / file
        if mp.is_file():
            wb = mp.stat().st_size
        entry = {
            "id": mid, "name": name, "alias": alias, "port": port, "file": file,
            "mmproj": mmproj, "ctx": ctx, "max_ctx": max_ctx,
            "vision": bool(m.get("vision")) and bool(mmproj), "tg": None,
            "role": str(m.get("role") or "")[:80],
            "extra": ["-ngl", "999", "-fa", "on", "--jinja", "-np", "1",
                      "-ctk", "q8_0", "-ctv", "q8_0",
                      "--temp", "1.0", "--top-p", "0.95", "--top-k", "20",
                      "--min-p", "0.0", "--repeat-penalty", "1.0"],
            "ctx_selectable": bool(m.get("ctx_selectable")),
            "weight_bytes": wb or None,
            "ctx_safe": min(ctx, 262144),
            "engines": ["llamacpp"], "custom": True,
        }
        extra = _load_models_extra()
        extra.setdefault("add", []).append(entry)
        _save_models_extra(extra)
        _refresh_catalog()
        return {"ok": True, "msg": "已添加模型「%s」" % name, "models": catalog()}
    return dict(ok=False, error='未知操作')


try:
    _refresh_catalog()
except OSError as exc:
    CATALOG.clear()
    print('模型库读取失败', exc)

LOCK = threading.Lock()

# Verified with: llama-server.exe --list-devices
# "both" = omit --device (llama.cpp auto split across both cards, same as the .bat files).
GPU_MODES = {"both": None, "cuda0": "CUDA0", "cuda1": "CUDA1"}
RUNTIME_INFO = {}  # pid -> {"gpu_mode": str, "id": str}  (instances started by this workbench)

# host_probe.py
"""Windows process, GPU, firewall and system probes."""
import ctypes
import json
import os
import platform
import re
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

NO_WINDOW = 0x08000000 if os.name == 'nt' else 0

_FW = {"ts": 0.0, "v": False}
_FW9 = {"ts": 0.0, "v": False}

PS_PROCS = r"""
$p = @();
$p += @(Get-CimInstance Win32_Process -Filter "Name='llama-server.exe'" | ForEach-Object {
  [pscustomobject]@{
    pid     = [int]$_.ProcessId
    ppid    = [int]$_.ParentProcessId
    cmd     = [string]$_.CommandLine
    rss     = [long]$_.WorkingSetSize
    started = $(if ($_.CreationDate) { $_.CreationDate.ToString('yyyy-MM-dd HH:mm:ss') } else { '' })
  }
});
$p += @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object {
  $_.CommandLine -like '*strata.py*serve*--profile*'
} | ForEach-Object {
  [pscustomobject]@{
    pid     = [int]$_.ProcessId
    ppid    = [int]$_.ParentProcessId
    cmd     = [string]$_.CommandLine
    rss     = [long]$_.WorkingSetSize
    started = $(if ($_.CreationDate) { $_.CreationDate.ToString('yyyy-MM-dd HH:mm:ss') } else { '' })
  }
});
ConvertTo-Json -InputObject $p -Compress -Depth 3
"""


def ps_json(script, timeout=10):
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
            creationflags=NO_WINDOW,
        )
        return r.stdout.strip()
    except Exception:
        return ""


def _psutil_procs():
    """用 psutil 枚举目标进程（不创建子进程，沙箱/受限环境下也可靠）。"""
    try:
        import psutil
    except Exception:
        return None
    out = []
    for p in psutil.process_iter(["pid", "ppid", "name", "cmdline", "memory_info", "create_time"]):
        try:
            info = p.info
            nm = (info.get("name") or "").lower()
            cmd = " ".join(info.get("cmdline") or [])
            is_llama = nm == "llama-server.exe"
            is_strata = nm in ("python.exe", "pythonw.exe") and bool(STRATA_PAT.search(cmd))
            if not (is_llama or is_strata):
                continue
            mi = info.get("memory_info")
            out.append({
                "pid": info["pid"], "ppid": info.get("ppid"), "cmd": cmd,
                "rss": int(mi.rss) if mi else 0,
                "started": datetime.fromtimestamp(info.get("create_time") or 0).strftime("%Y-%m-%d %H:%M:%S"),
            })
        except Exception:
            continue
    return out


def _strata_root(pid, by_pid, strata):
    """沿父进程链找出最外层的 strata python（没有 strata 祖先的那个）。"""
    cur, seen, root = pid, set(), pid
    for _ in range(8):
        if cur in seen:
            break
        seen.add(cur)
        pp = (by_pid.get(cur) or {}).get("ppid")
        if pp in strata:
            root, cur = pp, pp
        else:
            break
    return root


def _dedup_strata(procs):
    """Strata 启动链会同时出现外层 terminal python 与内层 control python，
    两者命令行都含 `strata.py serve --profile`，会被误判成两个实例。
    沿父子链只保留最外层（taskkill /T 从根可连带清理整条链），
    并把内层内存占用合并到根上，避免显示的内存骤降。"""
    by_pid = {p["pid"]: p for p in procs if p.get("pid")}
    strata = {pid for pid, p in by_pid.items() if is_strata_cmd(p.get("cmd"))}
    if len(strata) < 2:
        return procs
    roots = {}
    for pid in strata:
        roots.setdefault(_strata_root(pid, by_pid, strata), 0)
    drop = set()
    for pid in strata:
        root = _strata_root(pid, by_pid, strata)
        if root != pid:
            drop.add(pid)
            roots[root] += (by_pid[pid].get("rss") or 0)
    out = []
    for p in procs:
        pid = p.get("pid")
        if pid in drop:
            continue
        if pid in roots and roots[pid]:
            p = dict(p, rss=(p.get("rss") or 0) + roots[pid])
        out.append(p)
    return out


_PROBE_TTL_CACHE = {}   # name -> (ts, value)；PowerShell / nvidia-smi 每次轮询都跑一遍太重，3 秒内复用
def _ttl_cache(name, ttl, fn):
    hit = _PROBE_TTL_CACHE.get(name)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    v = fn()
    _PROBE_TTL_CACHE[name] = (time.time(), v)
    return v


def get_procs():
    return _ttl_cache('procs', 3.0, _get_procs_uncached)


def _get_procs_uncached():
    ps = _psutil_procs()
    if ps is not None:
        return _dedup_strata(ps)
    raw = ps_json(PS_PROCS)
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        return _dedup_strata([x for x in data if isinstance(x, dict) and x.get("pid")])
    except Exception:
        return []


def smi(query, timeout=6):
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-%s=%s" % ("compute-apps" if query.startswith("pid") else "gpu", query),
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
            creationflags=NO_WINDOW,
        )
        return [ln.strip() for ln in r.stdout.strip().splitlines() if ln.strip()]
    except Exception:
        return []


def as_num(v):
    try:
        return float(str(v).strip())
    except Exception:
        return 0.0


def _nvml_gpus():
    """nvidia-smi 不可用时的备选：直接调 nvml.dll（不创建子进程）。"""
    out = []
    try:
        import ctypes

        class Mem(ctypes.Structure):
            _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong),
                        ("used", ctypes.c_ulonglong)]

        class Util(ctypes.Structure):
            _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]

        dll = ctypes.WinDLL("nvml.dll")
        if dll.nvmlInit_v2() != 0:
            return []
        n = ctypes.c_uint(0)
        if dll.nvmlDeviceGetCount_v2(ctypes.byref(n)) != 0:
            return []
        for i in range(n.value):
            h = ctypes.c_void_p()
            if dll.nvmlDeviceGetHandleByIndex_v2(ctypes.c_uint(i), ctypes.byref(h)) != 0:
                continue
            nb = ctypes.create_string_buffer(96)
            if dll.nvmlDeviceGetName(h, nb, ctypes.c_uint(96)) != 0:
                continue
            name = nb.value.decode("utf-8", "replace")
            ub = ctypes.create_string_buffer(96)
            uuid = ub.value.decode("utf-8", "replace")
            if dll.nvmlDeviceGetUUID(h, ub, ctypes.c_uint(96)) == 0:
                uuid = ub.value.decode("utf-8", "replace")
            m = Mem()
            mem_used = mem_total = 0.0
            if dll.nvmlDeviceGetMemoryInfo(h, ctypes.byref(m)) == 0:
                mem_used, mem_total = m.used / 1048576.0, m.total / 1048576.0
            u = Util()
            util = 0.0
            if dll.nvmlDeviceGetUtilizationRates(h, ctypes.byref(u)) == 0:
                util = float(u.gpu)
            t = ctypes.c_uint(0)
            temp = 0.0
            if dll.nvmlDeviceGetTemperature(h, ctypes.c_uint(0), ctypes.byref(t)) == 0:
                temp = float(t.value)
            out.append({"index": i, "uuid": uuid, "name": name, "mem_used": mem_used,
                        "mem_total": mem_total, "util": util, "temp": temp})
    except Exception:
        return []
    return out


def get_gpus():
    return _ttl_cache('gpus', 3.0, _get_gpus_uncached)


def _get_gpus_uncached():
    out = []
    for ln in smi("index,uuid,name,memory.used,memory.total,utilization.gpu,temperature.gpu"):
        p = [x.strip() for x in ln.split(",")]
        if len(p) < 7:
            continue
        out.append({
            "index": int(as_num(p[0])), "uuid": p[1], "name": p[2],
            "mem_used": as_num(p[3]), "mem_total": as_num(p[4]),
            "util": as_num(p[5]), "temp": as_num(p[6]),
        })
    return out or _nvml_gpus()


def get_gpu_procs():
    return _ttl_cache('gpu_procs', 3.0, _get_gpu_procs_uncached)


def _get_gpu_procs_uncached():
    out = []
    for ln in smi("pid,process_name,gpu_uuid,used_memory"):
        p = [x.strip() for x in ln.split(",")]
        if len(p) < 4:
            continue
        used = p[3]
        out.append({"pid": int(as_num(p[0])), "name": p[1], "uuid": p[2],
                    "mem_mib": 0 if used in ("[N/A]", "N/A", "") else as_num(used)})
    return out


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def get_ram():
    m = MEMORYSTATUSEX()
    m.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return {"total": m.ullTotalPhys, "used": m.ullTotalPhys - m.ullAvailPhys,
            "free": m.ullAvailPhys, "pct": m.dwMemoryLoad}


def parse_cmd(cmd):
    cmd = cmd or ""

    def grab(pat, default=""):
        m = re.search(pat, cmd)
        return m.group(1) if m else default

    return {
        "port": int(as_num(grab(r"--port\s+(\d+)", "0"))),
        "alias": grab(r"--alias\s+(\S+)"),
        "model_file": grab(r"-m\s+\"?([^\"\s]+\.gguf)\"?"),
        "ctx": int(as_num(grab(r"-c\s+(\d+)", "0"))),
    }


STRATA_PAT = re.compile(r"strata\.py\b.*\bserve\b.*--profile\s+\"?([^\"]+\.json)\"?", re.I)


def is_strata_cmd(cmd):
    return bool(STRATA_PAT.search(cmd or ""))


def parse_strata_cmd(cmd):
    """从 strata serve 命令行读 profile，还原出与 llama-server 相同的字段。"""
    m = STRATA_PAT.search(cmd or "")
    d = {}
    if m:
        prof = Path(m.group(1))
        if prof.exists():
            try:
                d = json.loads(prof.read_text(encoding="utf-8"))
            except Exception:
                d = {}
    args = d.get("args") or []
    ctx = 0
    if "--max-context" in args:
        try:
            ctx = int(args[args.index("--max-context") + 1])
        except Exception:
            ctx = 0
    return {
        "port": int(as_num(d.get("port") or 0)),
        "alias": str(d.get("model_name") or "qwen4-35b-a3b-ultra"),
        "model_file": "(Strata Ultra)",
        "ctx": ctx,
        "vision": "--vision" in args,
        "engine": "strata",
    }



def _netsh(args, timeout=8):
    """netsh 输出的编码随宿主控制台代码页变化（UTF-8 或 GBK），按替换字符数择优解码。"""
    r = subprocess.run(["netsh"] + args, capture_output=True, timeout=timeout,
                       creationflags=NO_WINDOW)
    raw = (r.stdout or b"") + (r.stderr or b"")
    a = raw.decode("utf-8", "replace")
    b = raw.decode("gbk", "replace")
    return a if a.count("\ufffd") <= b.count("\ufffd") else b


_PROF = {"ts": 0.0, "v": ""}


def _active_profile_cn():
    """当前网卡生效的防火墙配置文件（域 / 专用 / 公用），结果缓存 60 秒。"""
    if _PROF["ts"] and time.time() - _PROF["ts"] < 60:
        return _PROF["v"]
    v = ""
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "(Get-NetConnectionProfile | Select-Object -First 1).NetworkCategory"],
            capture_output=True, timeout=8, creationflags=NO_WINDOW)
        txt = (r.stdout or b"").decode("utf-8", "replace").strip().splitlines()
        first = txt[0].strip() if txt else ""
        v = {"Public": "公用", "Private": "专用", "DomainAuthenticated": "域"}.get(first, "")
    except Exception:
        pass
    if not v:
        try:
            out = _netsh(["advfirewall", "show", "currentprofile", "state"])
            for key, tag in (("域配置文件", "域"), ("专用配置文件", "专用"), ("公用配置文件", "公用")):
                if key in out:
                    v = tag
                    break
        except Exception:
            pass
    _PROF.update(ts=time.time(), v=v or _PROF["v"])
    return _PROF["v"]


def _rule_covers_active(name, port_token):
    """用 PowerShell 的 NetSecurity cmdlet 读规则，避免解析 netsh 的中文输出。
    返回：规则存在 / 已启用 / Allow / Inbound / 端口匹配 / Profile 覆盖当前网络。"""
    ps = (
        "$r = Get-NetFirewallRule -DisplayName '" + name + "' -ErrorAction SilentlyContinue; "
        "if (-not $r) { 'MISSING' } else { "
        "$p = (($r | Get-NetFirewallPortFilter).LocalPort | Select-Object -Unique) -join ','; "
        "'{0}|{1}|{2}|{3}|{4}' -f $r.Enabled,$r.Action,$r.Direction,$r.Profile,$p }"
    )
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, timeout=10, creationflags=NO_WINDOW)
        txt = (r.stdout or b"").decode("utf-8", "replace").strip()
    except Exception:
        return None
    if not txt:
        return None
    line = [x for x in txt.splitlines() if x.strip()][-1]
    if line.startswith("MISSING"):
        return False
    f = line.split("|")
    if len(f) < 5:
        return False
    enabled, action, direction, profile, ports = f[:5]
    if (enabled.strip().lower() != "true" or action.strip().lower() != "allow"
            or direction.strip().lower() != "inbound" or port_token not in ports):
        return False
    active = _active_profile_cn()
    if not active:
        return True          # 查不到网络类别就按"已放行"处理，避免误报
    en = {"公用": "Public", "专用": "Private", "域": "Domain"}.get(active, "")
    return ("Any" in profile) or (en and en in profile)


def firewall_state():
    """分别判断旧范围 8080-8083 与新增 8084/8085 规则。

    ok   = 旧规则覆盖当前网络（保持原有 firewall_ok 语义）
    full = 两条规则都覆盖，即 8080-8085 全部可用于局域网
    """
    if _FW["ts"] and time.time() - _FW["ts"] < 300:
        return _FW["v"]
    old = _rule_covers_active("llama-api-8080-8083", "8080-8083")
    new = _rule_covers_active("llama-api-8084-8085", "8084-8085")
    old = True if old is None else old       # 查询失败（权限/超时）不误报为未放行
    new = True if new is None else new
    v = {"ok": old, "full": old and new}
    _FW.update(ts=time.time(), v=v)
    return v


def workbench_fw_ok():
    """工作台 8090 是否对当前网络配置文件真正放行。"""
    if _FW9["ts"] and time.time() - _FW9["ts"] < 300:
        return _FW9["v"]
    ok = _rule_covers_active("llama-workbench-8090", "8090")
    ok = True if ok is None else ok
    _FW9.update(ts=time.time(), v=ok)
    return ok



def _win_cpu_name():
    """Windows 下取 CPU 型号（WMI），失败返回空串。"""
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-CimInstance Win32_Processor | Select-Object -First 1).Name"],
            capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW)
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""


def _win_baseboard():
    """Windows 下取主板厂商 + 型号（WMI），失败返回空串。"""
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "$b = Get-CimInstance Win32_BaseBoard | Select-Object -First 1; \"$($b.Manufacturer) $($b.Product)\""],
            capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW)
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""
def _mem_stats():
    """返回 (total, used, pct) 字节口径，psutil 不可用时用 get_ram。"""
    try:
        import psutil
        m = psutil.virtual_memory()
        return m.total, m.used, round(m.percent, 1)
    except Exception:
        r = get_ram()
        return r["total"], r["used"], r["pct"]


def _disk_stats():
    roots = []
    if os.name == "nt":
        try:
            mask = ctypes.windll.kernel32.GetLogicalDrives()
            for i, letter in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ"):
                if mask & (1 << i):
                    if ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(letter + ":")) == 3:
                        roots.append(letter + ":\\")
        except Exception:
            roots = []
    if not roots:
        roots = ["\\"] if os.name == "nt" else ["/"]
    out = []
    for r in roots:
        try:
            t = shutil.disk_usage(r)
            out.append({"root": r, "total": t.total, "used": t.used,
                        "free": t.free, "pct": round(100.0 * t.used / t.total, 1) if t.total else 0.0})
        except Exception:
            continue
    return out


def _sys_overview_compute():
    cpu_name = _win_cpu_name() if os.name == "nt" else platform.processor()
    phys = None
    try:
        import psutil
        phys = psutil.cpu_count(logical=False)
    except Exception:
        phys = None
    logical = os.cpu_count() or 0
    total, used, pct = _mem_stats()
    sys_name = platform.system() or "未知"
    rel = platform.release() or ""
    ver = platform.version() or ""
    if sys_name.lower() == "windows":
        try:
            build = int(ver.split(".")[2]) if ver.count(".") >= 2 else 0
        except Exception:
            build = 0
        if build >= 22000:
            os_ver = "Windows 11"
        elif build >= 10240:
            os_ver = "Windows 10"
        elif rel:
            os_ver = "Windows " + rel
        else:
            os_ver = "Windows"
        if ver:
            os_ver += " · " + ver
    else:
        os_ver = (rel + " " + ver).strip() or "未知"
    return {
        "board": _win_baseboard() if os.name == "nt" else "",
        "cpu": cpu_name or "未知", "cpu_phys": phys, "cpu_logical": logical,
        "mem_total": total, "mem_used": used, "mem_pct": pct,
        "platform": sys_name + (" · " + platform.machine() if platform.machine() else ""),
        "os_version": os_ver,
        "disks": _disk_stats(),
    }


def _sys_overview():
    return _ttl_cache('sys_overview', 60.0, _sys_overview_compute)


_VER = {"ts": 0.0, "v": ""}

# Windows/WDDM 下 nvidia-smi --query-compute-apps=used_memory 恒返回 0，
# 无法按进程取显存。改为在启动瞬间记录每张卡的已用量作基线，用差值估算本实例占用。
BASE_FILE = LOGDIR / "gpu_baseline.json"
_BASE = {"ts": 0.0, "mem": {}}
BASE_TTL = 86400  # 超过一天的基线不再可信

# 加载阶段标记（按 llama-server 实际日志顺序），用于在没有进度条的情况下给出阶段提示
# 按 b12359 精简日志的实际顺序（兼容旧版关键词）
STAGES = [
    ("读取权重", ["loading model", "load_model: loading model", "loaded meta data"]),
    ("分配显存 / 构建上下文", ["load_tensors", "fitting params to device memory",
                              "loaded multimodal model", "control-looking token"]),
    ("预热 / 初始化槽位", ["initializing, n_slots", "initializing slots",
                          "warming up the model", "llama_context: n_ctx_seq"]),
    ("监听端口", ["model loaded", "server is listening", "listening on"]),
]


def _load_base():
    try:
        d = json.loads(BASE_FILE.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("mem"), dict):
            _BASE.update(ts=float(d.get("ts") or 0), mem=d["mem"])
    except Exception:
        pass


def _save_base():
    try:
        LOGDIR.mkdir(parents=True, exist_ok=True)
        BASE_FILE.write_text(json.dumps({"ts": _BASE["ts"], "mem": _BASE["mem"]}), encoding="utf-8")
    except Exception:
        pass


_load_base()

def _find_strata_vision_exe():
    """定位 Strata 视觉组件（版本目录随引擎升级变化）。"""
    current,_ = engine_versions.shape_info(STRATA_LOCAL)
    return current/'strata-vision.exe' if current else None


def _strata_expert_profile(path, version=None):
    """Prefer the user's existing Qwen4 profile, then Control's calibrated STRP v1 table."""
    if path.is_file():
        return path
    if version is None:
        version = _strata_version()[0]
    if version and re.fullmatch(r'\d+\.\d+\.\d+', version):
        fallback = STRATA_LOCAL / 'components' / 'control' / version / 'data' / 'qwen4_strp_ranks.bin'
        try:
            import struct
            if fallback.stat().st_size == 81944:
                with fallback.open('rb') as src:
                    if struct.unpack('<4s5I', src.read(24)) == (b'STRP', 1, 40, 256, 10240, 10240):
                        return fallback
        except (OSError, struct.error):
            pass
    return None


def strata_write_profile(c, ctx_key=None, vision=None):
    """按当前上下文 / 视觉开关改写 Strata profile（模板为内置占位模板）。"""
    if not STRATA_TEMPLATE.exists():
        raise RuntimeError("Strata profile 模板不存在: %s" % STRATA_TEMPLATE)
    vision_exe = _find_strata_vision_exe()
    # 模板是 JSON 文本，占位符位于字符串内部；Windows 反斜杠必须转义，否则 json.loads 报 Invalid \escape
    def _js(p):
        return json.dumps(str(p))[1:-1]
    raw = (STRATA_TEMPLATE.read_text(encoding="utf-8")
           .replace("__MODELS__", _js(MODELS))
           .replace("__STRATA_ROOT__", _js(STRATA_CMD.parent.parent))
           .replace("__STRATA_LOCAL__", _js(STRATA_LOCAL))
           .replace("__LOGDIR__", _js(LOGDIR))
           .replace("__VISION_EXE__", _js(vision_exe or "")))
    if c.get('strata_bundle'):
        original = MODELS / model_library.ULTRA
        actual = MODELS / c['file']
        raw = raw.replace(_js(original.parent), _js(actual.parent)).replace(_js(original.parents[2] / 'Qwen4-35B-A3B-PLE-Q4.gguf'), _js(MODELS / c['ple']))
        if not (actual.parent / 'pack').is_dir():
            raise RuntimeError('Strata 权重包缺少 pack 目录')
    d = json.loads(raw)
    if not vision_exe and isinstance(d.get("vision"), dict):
        d.pop("vision", None)
    gs = sorted(get_gpus(), key=lambda x: -(x.get("mem_total") or 0))
    if len(gs) >= 2:
        d["gpu"] = [g["index"] for g in gs[:2]]
    args = list(d.get("args") or [])
    if '--expert-profile' in args:
        pos = args.index('--expert-profile') + 1
        expert = _strata_expert_profile(Path(args[pos]))
        if not expert:
            raise RuntimeError('缺少 Qwen4 专家校准表：' + args[pos])
        args[pos] = str(expert)
    ctx, rope = resolve_ctx(c, ctx_key)
    for flag, n in (("--max-context", 1), ("--rope-scaling", 1), ("--rope-scale", 1)):
        while flag in args:
            i = args.index(flag)
            del args[i:i + 1 + n]
    use_vision = (vision is True) if vision is not None else bool(c.get("vision"))
    while "--vision" in args:
        args.remove("--vision")
    args += ["--max-context", str(ctx)]
    if rope:
        args += ["--rope-scaling", rope[0], "--rope-scale", rope[1]]
    if use_vision:
        args.append("--vision")
    else:
        d.pop("vision", None)
    d["args"] = args
    d["port"] = int(c["port"])
    d["host"] = "0.0.0.0"
    d["log"] = str(LOGDIR / "strata-engine.log")
    d["open_browser"] = False
    for k in ("args_written", "args_derived"):
        d.pop(k, None)
    STRATA_PROFILE.parent.mkdir(parents=True, exist_ok=True)
    STRATA_PROFILE.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    return STRATA_PROFILE


# ---------------------------------------------------------------------------
# Magnitude 引擎：独立服务（127.0.0.1:10100），模型加载/卸载通过 CLI 控制
# ---------------------------------------------------------------------------
def mag_run(args, timeout=20):
    """调用 magnitude CLI，返回 (returncode, stdout, stderr)。"""
    if not MAG_CMD.exists():
        return -1, "", "未找到 Magnitude CLI: %s" % MAG_CMD
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    try:
        r = subprocess.run([str(MAG_CMD)] + list(args), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, **kw)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except Exception as e:
        return -1, "", str(e)


def mag_service_up():
    try:
        with urllib.request.urlopen(
                "http://127.0.0.1:%d/inference/v1/models" % MAG_PORT, timeout=0.8) as r:
            return r.status == 200
    except Exception:
        return False


def mag_process():
    """Magnitude 推理工作进程（magnitude-inference.exe）的 pid / 内存 / 启动时间。"""
    try:
        import psutil
        best = None
        for p in psutil.process_iter(["pid", "name", "memory_info", "create_time"]):
            try:
                nm = (p.info.get("name") or "").lower()
                if nm != "magnitude-inference.exe":
                    continue
                mi = p.info.get("memory_info")
                item = {
                    "pid": p.info["pid"],
                    "rss": int(mi.rss) if mi else 0,
                    "started": datetime.fromtimestamp(
                        p.info.get("create_time") or 0).strftime("%Y-%m-%d %H:%M:%S"),
                    "_ct": p.info.get("create_time") or 0,
                }
                if best is None or item["_ct"] > best["_ct"]:
                    best = item
            except Exception:
                continue
        if best:
            best.pop("_ct", None)
        return best
    except Exception:
        return None


def mag_state(force=False):
    """Magnitude 服务与模型驻留状态（2.5 秒缓存）。"""
    now = time.time()
    if not force and MAG_STATE["data"] is not None and now - MAG_STATE["ts"] < 2.5:
        return MAG_STATE["data"]
    st = {"up": False, "models": [], "active": None, "error": ""}
    if not port_busy(MAG_PORT):
        MAG_STATE.update(ts=now, data=st)
        return st
    st["up"] = True
    rc, out, err = mag_run(["models", "list", "--json"], timeout=20)
    if rc == 0 and out:
        try:
            d = json.loads(out)
            for m in d.get("models", []):
                r = (m.get("acquisitionState") or {}).get("residencyState") or {}
                tag = str(r.get("_tag") or "")
                mid = m.get("modelId") or ""
                if not mid:
                    continue
                item = {
                    "id": mid, "tag": tag, "stage": str(r.get("stage") or ""),
                    "fraction": r.get("fraction"),
                    "name": (m.get("presentation") or {}).get("displayName") or "",
                }
                st["models"].append(item)
                if tag and tag.lower() not in MAG_INACTIVE_TAGS:
                    if st["active"] is None or tag.lower() in MAG_LOADING_TAGS:
                        st["active"] = item
        except Exception as e:
            st["error"] = str(e)
    else:
        st["error"] = err or "magnitude models list 失败"
    MAG_STATE.update(ts=now, data=st)
    return st


def mag_ensure_service():
    """确保 magnitude serve 在运行；必要时后台拉起并等待端口就绪。"""
    if mag_service_up():
        return True, ""
    if not MAG_CMD.exists():
        return False, "未找到 Magnitude 运行时: %s" % MAG_CMD
    LOGDIR.mkdir(parents=True, exist_ok=True)
    flags = 0x00000008 | 0x08000000
    try:
        with open(MAG_LOG, "ab", buffering=0) as f:
            f.write(("\n=== START serve %s ===\n" %
                     datetime.now().strftime("%Y-%m-%d %H:%M:%S")).encode("utf-8"))
            try:
                subprocess.Popen(
                    [str(MAG_CMD), "serve"], cwd=str(MAG_CMD.parent),
                    stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                    creationflags=flags | 0x01000000)
            except OSError:
                subprocess.Popen(
                    [str(MAG_CMD), "serve"], cwd=str(MAG_CMD.parent),
                    stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                    creationflags=flags)
    except Exception as e:
        return False, "启动 Magnitude 服务失败: %s" % e
    t0 = time.time()
    while time.time() - t0 < 45:
        if mag_service_up():
            return True, ""
        time.sleep(0.7)
    return False, "Magnitude 服务启动超时（45 秒内端口 %d 未就绪）" % MAG_PORT


def mag_stop_active(mid=None, keep_pending=False):
    """停止（卸载）当前 Magnitude 模型；mid 为空则停当前活动的那个。"""
    st = mag_state(force=True)
    act = st.get("active") or {}
    target = mid or act.get("id") or ""
    if not st.get("up"):
        return {"ok": True, "error": "", "msg": "Magnitude 服务未运行"}
    if not target:
        if not keep_pending:
            PENDING.pop(MAG_PORT, None)
        return {"ok": True, "error": "", "msg": "Magnitude 当前没有运行中的模型"}
    rc, out, err = mag_run(["models", "stop", target], timeout=40)
    if rc != 0:
        return {"ok": False, "error": err or out or "magnitude models stop 失败", "msg": ""}
    t0 = time.time()
    while time.time() - t0 < 30:
        st = mag_state(force=True)
        act2 = st.get("active")
        if not act2 or act2.get("id") != target:
            break
        time.sleep(0.6)
    if not keep_pending:
        PENDING.pop(MAG_PORT, None)
    return {"ok": True, "error": "", "msg": "已停止 Magnitude 模型"}


def _model_mp(c):
    return MODELS / c['file']


def _mag_log_text(limit=12000):
    """Magnitude 启动日志：工作台记录 + 服务端 inference.log 末尾。"""
    parts = []
    for path in (MAG_LOG, Path.home() / ".magnitude" / "logs" / "inference.log"):
        try:
            if not path.exists():
                continue
            with open(path, "rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - limit))
                txt = f.read().decode("utf-8", "replace").strip()
            if txt:
                parts.append("--- %s ---\n%s" % (path.name, txt))
        except Exception:
            continue
    return ("\n\n".join(parts) or "(暂无 Magnitude 日志)")[-limit:]


def port_busy(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.08)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except Exception:
        return False
    finally:
        s.close()


_PROBE_CACHE = {}   # port -> (ts, result)；加载期间 /v1/models 会挂满 1s 超时，短缓存避免每轮重复等待
def probe(port):
    if not port:
        return {"ready": False, "model_ids": [], "latency_ms": None}
    hit = _PROBE_CACHE.get(port)
    if hit and time.time() - hit[0] < 2.5:
        return hit[1]
    t0 = time.time()
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/v1/models" % port, timeout=1.0) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
            res = {"ready": True, "model_ids": [x.get("id", "") for x in d.get("data", [])],
                   "latency_ms": int((time.time() - t0) * 1000)}
    except Exception:
        res = {"ready": False, "model_ids": [], "latency_ms": None}
    _PROBE_CACHE[port] = (time.time(), res)
    return res


# ---------------------------------------------------------------------------
# 实时生成速度：读 llama-server 的 Prometheus 累计计数器，按轮询差值算 tok/s
# 需实例带 --metrics 启动；指标名见 tools/server/README.md
# ---------------------------------------------------------------------------
# inference_metrics.py
"""Request counters and per-instance inference samples."""
import json
import os
import re
import sqlite3
import time
import urllib.request

_METRIC_SAMPLES = {}   # pid -> [(ts, tokens, gen_seconds, prompt_tokens, prompt_seconds)]
_GEN_LAST = {}         # pid -> 最近一次观察到 token 计数增长的时间（指示灯用）
_SLOT_SAMPLES = {}    # pid -> [(ts, decoded)]；部分版本 /metrics 计数器仅在请求结束时才累加，用 /slots 差值兜底

GEN_LATCH_S = 3.0      # 生成指示的保持时间，平滑 2 秒轮询造成的断续


def read_metrics(port):
    """返回 /metrics 的指标字典；端点未启用时返回 None。"""
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/metrics" % port, timeout=1.0) as r:
            if r.status != 200:
                return None
            txt = r.read().decode("utf-8", "replace")
    except Exception:
        return None
    out = {}
    for ln in txt.splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        parts = ln.split()
        if len(parts) < 2:
            continue
        name = parts[0].split("{", 1)[0]
        if ":" in name:
            name = name.rsplit(":", 1)[1]
        try:
            out[name] = float(parts[-1])
        except ValueError:
            pass
    return out


def read_slots_info(port):
    """读 /slots：返回 {busy, decoded, ctx_used, ctx_total}；失败返回 None。
    兼容新版 next_token[0].n_decoded 与旧版 n_decoded / n_past。"""
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/slots" % port, timeout=1.0) as r:
            if r.status != 200:
                return None
            data = json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None
    if isinstance(data, dict):
        data = data.get("slots") or []
    if not isinstance(data, list):
        return None
    busy = False
    decoded, ctx_used, ctx_total = 0, None, 0
    for sl in data:
        if not isinstance(sl, dict):
            continue
        if sl.get("is_processing"):
            busy = True
        v = None
        nt = sl.get("next_token")
        if isinstance(nt, list) and nt and isinstance(nt[0], dict):
            v = nt[0].get("n_decoded")
        if not isinstance(v, (int, float)):
            for k in ("n_decoded", "n_past"):
                if isinstance(sl.get(k), (int, float)):
                    v = sl.get(k)
                    break
        if isinstance(v, (int, float)):
            decoded += int(v)
        up = sl.get("n_prompt_tokens")
        if not isinstance(up, (int, float)):
            up = sl.get("n_past")
        nc = sl.get("n_ctx")
        if isinstance(up, (int, float)) and isinstance(nc, (int, float)) and nc > 0:
            up = int(min(max(up, 0), nc))
            if ctx_used is None or up > ctx_used:
                ctx_used = up
            ctx_total = max(ctx_total, int(nc))
    return {"busy": busy, "decoded": decoded,
            "ctx_used": ctx_used, "ctx_total": ctx_total if ctx_total > 0 else None}


def metrics_state(port, pid):
    """由累计计数器的差值算「生成中」的真实解码速度，不受空闲时间稀释。"""
    off = {"ok": False, "tok_s": None, "avg_tok_s": None, "prompt_tok_s": None,
           "tokens_total": None, "busy": False, "state": "未启用", "window_s": 0,
           "generating": False,
           "hint": "当前实例未加 --metrics：用工作台「停止 → 启动」重启一次即可显示实时速度。"}
    now = time.time()

    def gen_active():
        """latch：最近 GEN_LATCH_S 秒内观察到生成活动即视为亮灯。"""
        return (now - _GEN_LAST.get(pid, 0.0)) < GEN_LATCH_S

    m = read_metrics(port) if port else None
    si = read_slots_info(port)
    ctx_used = si.get("ctx_used") if si else None
    ctx_total = si.get("ctx_total") if si else None
    if not m:
        _METRIC_SAMPLES.pop(pid, None)
        return dict(off, generating=gen_active(), ctx_used=ctx_used, ctx_total=ctx_total)   # 偶发读取失败时别让灯熄灭
    tok, sec = m.get("tokens_predicted_total"), m.get("tokens_predicted_seconds_total")
    if tok is None or sec is None:
        return dict(off, state="未知",
                    hint="已启用 --metrics，但未找到 token 计数指标（运行时版本差异）。",
                    generating=gen_active(), ctx_used=ctx_used, ctx_total=ctx_total)

    hist = _METRIC_SAMPLES.setdefault(pid, [])
    if hist and (tok < hist[-1][1] or sec < hist[-1][2]):
        hist.clear()                      # 进程重启 / 计数器回退
    prev_tok = hist[-1][1] if hist else None
    prev_ts = hist[-1][0] if hist else None
    hist.append((now, tok, sec, m.get("prompt_tokens_total"), m.get("prompt_seconds_total")))
    while len(hist) > 8:
        hist.pop(0)

    busy = (m.get("requests_processing") or 0) > 0 or bool(si and si.get("busy"))
    # 指示灯信号：tokens_predicted_total 可能请求结束后一次性累加（b9810）或流式递增
    # （实测 +completion_tokens），并非流式递增，故以 requests_processing 为主判据；
    # token 计数跳变作为补充，并用 latch 平滑 2 秒轮询与偶发 /metrics 读取失败。
    token_grew = (prev_tok is not None and tok > prev_tok
                  and (now - (prev_ts or now)) <= 8)
    if busy or token_grew:
        _GEN_LAST[pid] = now
    generating = gen_active()

    tok_s = None
    window = 0
    if len(hist) >= 2 and busy:
        old = hist[max(0, len(hist) - 4)]   # 最近约 6 秒
        window = now - old[0]
        dtok, dsec = tok - old[1], sec - old[2]
        if window >= 2 and dtok > 0 and dsec > 0.02:
            tok_s = round(dtok / dsec, 1)
    # 兜底：部分版本（如 b13689）tokens_predicted_total 只在请求结束时一次性累加，
    # 生成过程中恒不变；此时改用 /slots 的已解码 token 数差值算实时速度。
    if tok_s is None and busy and si and si.get("busy"):
        sh = _SLOT_SAMPLES.setdefault(pid, [])
        dec = si["decoded"]
        if sh and dec < sh[-1][1]:
            sh.clear()
        sh.append((now, dec))
        sh[:] = [x for x in sh if now - x[0] <= 20] or sh[-2:]
        if len(sh) > 60:
            del sh[:-60]
        cand = [x for x in sh if now - x[0] >= 2.0]
        if cand:
            ts0, d0 = min(cand, key=lambda x: abs((now - x[0]) - 6.0))   # 优先 ~6 秒窗口
            w = now - ts0
            d = dec - d0
            if w >= 2 and d > 0:
                tok_s = round(d / w, 1)
                window = round(w, 1)
    elif not busy:
        _SLOT_SAMPLES.pop(pid, None)
    avg = m.get("predicted_tokens_seconds")
    pps = m.get("prompt_tokens_seconds")
    return {
        "ok": True, "tok_s": tok_s,
        "avg_tok_s": round(avg, 1) if avg else None,
        "prompt_tok_s": round(pps, 1) if pps else None,
        "tokens_total": int(tok), "generation_seconds_total": sec, "busy": busy,
        "prompt_tokens_total": m.get("prompt_tokens_total"),
        "ctx_used": ctx_used, "ctx_total": ctx_total,
        "generating": generating,
        "state": "生成中" if busy else "空闲",
        "window_s": round(window, 1), "hint": "",
    }




def dspine_stats(mid, cmd, metrics, *, root, logdir):
    """Latest completed request statistics from the DSpine server log."""
    match = re.search(r"--spec-draft-n-max\s+(\d+)", cmd)
    result = {"draft_length": int(match.group(1)) if match else None,
              "acceptance": None, "mean_length": None, "accepted": None, "generated": None,
              "reference_tps": None, "speedup": None}
    if mid != "qwen38-27b-dspine-q4":
        return result
    try:
        with (logdir / (mid + ".log")).open("rb") as log:
            log.seek(0, os.SEEK_END)
            offset = max(0, log.tell() - 65536)
            log.seek(offset)
            tail = log.read().decode("latin1")
    except OSError:
        tail, offset = "", 0
    start_marker = tail.rfind("=== START ")
    if start_marker >= 0:
        offset += start_marker
        tail = tail[start_marker:]
    rows = list(re.finditer(r"draft acceptance = ([\d.]+)\s*\(\s*(\d+) accepted /\s*(\d+) generated\), mean len =\s*([\d.]+)", tail))
    result["events"] = [{"offset": offset + row.start(), "accepted": int(row[2]),
                         "generated": int(row[3]), "mean": float(row[4])} for row in rows]
    if rows:
        ratio, accepted, generated, mean = rows[-1].groups()
        result.update(acceptance=round(float(ratio)*100, 2), accepted=int(accepted),
                      generated=int(generated), mean_length=float(mean))
    try:
        reference_file = root / "logs" / "dspine" / "results.jsonl"
        stamp = reference_file.stat().st_mtime_ns
        if getattr(dspine_stats, "stamp", None) != stamp:
            refs = {}
            for line in reference_file.read_text(encoding="utf8").splitlines():
                row = json.loads(line)
                if row.get("draft") == 0 and row.get("gpu") == "cuda0" and row.get("ctx") == "8" and row.get("tps"):
                    refs[row["quant"]] = row["tps"]
            dspine_stats.refs, dspine_stats.stamp = refs, stamp
        ref = dspine_stats.refs.get(mid[-2:])
        result["reference_tps"] = ref
        speed = metrics.get("tok_s") or metrics.get("avg_tok_s")
        if ref and speed:
            result["speedup"] = round(speed / ref, 2)
    except (OSError, ValueError, KeyError):
        pass
    return result


def strata_metrics(port, pid):
    """Strata 引擎的实时指标：读其 JSON 格式 /metrics（live + totals）与 /slots。
    返回与 metrics_state 相同的字段结构，前端无需区分引擎。"""
    now = time.time()

    def gen_active():
        return (now - _GEN_LAST.get(pid, 0.0)) < GEN_LATCH_S

    off = {"ok": False, "tok_s": None, "avg_tok_s": None, "prompt_tok_s": None,
           "tokens_total": None, "busy": False, "state": "未启用", "window_s": 0,
           "generating": False, "ctx_used": None, "ctx_total": None,
           "hint": "Strata 指标端点读取失败，稍后自动恢复。"}
    si = read_slots_info(port)
    ctx_used = si.get("ctx_used") if si else None
    ctx_total = si.get("ctx_total") if si else None
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/metrics" % port, timeout=1.0) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
            if not isinstance(d, dict):
                raise ValueError("bad metrics payload")
    except Exception:
        return dict(off, generating=gen_active(), ctx_used=ctx_used, ctx_total=ctx_total)
    live = d.get("live") or {}
    totals = d.get("totals") or {}
    state = str(live.get("state") or "")
    busy = (state not in ("", "idle")) or bool(si and si.get("busy"))
    if busy:
        _GEN_LAST[pid] = now
    tok_s = live.get("tok_s")
    if tok_s is None:
        tok_s = live.get("tok_s_mean")
    gen = totals.get("output_tokens")
    prompt = totals.get("prompt_tokens")
    dec_ms = totals.get("decode_ms") or 0
    pr_ms = totals.get("prompt_ms") or 0
    avg = round(gen / (dec_ms / 1000.0), 1) if gen and dec_ms > 50 else None
    pps = round(prompt / (pr_ms / 1000.0), 1) if prompt and pr_ms > 50 else None
    return {
        "ok": True,
        "tok_s": round(float(tok_s), 1) if tok_s else None,
        "avg_tok_s": avg,
        "prompt_tok_s": pps,
        "tokens_total": int(gen) if gen is not None else None,
        "prompt_tokens_total": int(prompt) if prompt else None,
        "busy": busy,
        "ctx_used": ctx_used, "ctx_total": ctx_total,
        "generating": busy or gen_active(),
        "state": "生成中" if busy else "空闲",
        "window_s": round(float(live.get("elapsed_s") or 0), 1),
        "hint": "" if busy or tok_s else "空闲中；发起一次请求后这里显示实时速度。",
    }


# ---- Magnitude 速度与用量（引擎无 --metrics，改读其用量库 / 会话事件库）----
_MAG_MET_CACHE = {"ts": 0.0, "data": None}


def _mag_db_ro(path, sql, args=()):
    """只读打开 Magnitude 的 WAL 数据库；失败一律返回 None，不影响主状态。"""
    try:
        con = sqlite3.connect("file:%s?mode=ro" % path.as_posix(), uri=True, timeout=0.6)
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()
    except Exception:
        return None


def mag_metrics(model_id, ctx, started_ts, gpus=None, ready=True, *, mag_local):
    """serving-usage.sqlite 记录每次已完成请求的 token/耗时；
    sessions/*/events.sqlite 的 step_output 是生成过程中每秒写入的实时信号；
    外部 API 请求没有会话事件，用已就绪实例的高 GPU 利用率兜底。"""
    now = time.time()
    c = _MAG_MET_CACHE
    if c["data"] and now - c["ts"] < 1.5:
        return c["data"]
    base = {"ok": False, "tok_s": None, "avg_tok_s": None, "prompt_tok_s": None,
            "tokens_total": None, "busy": False, "state": "等待请求", "window_s": 0,
            "generating": False, "ctx_used": None, "ctx_total": ctx or None,
            "hint": "Magnitude 无 --metrics；速度与用量来自其用量库，请求完成后更新。"}
    db = mag_local / "serving-usage.sqlite"
    rows = (_mag_db_ro(db, "select completed_at,input,cached,output,generation_ms,first_token_ms "
                            "from usage where model=? and complete=1 "
                            "order by completed_at desc limit 200", (model_id,))
            if db.exists() else None)
    # 生成中：桌面 App 的 step_output 每秒写入；再以最近完成请求做 4 秒 latch 收尾
    generating = False
    try:
        for ep in (mag_local / "sessions").glob("*/events.sqlite"):
            if ep.stat().st_mtime < now - 30:
                continue
            r = _mag_db_ro(ep, "select max(created_at) from events where type='step_output'")
            if r and r[0] and r[0][0] and now - r[0][0] / 1000.0 <= 6:
                generating = True
                break
    except Exception:
        pass
    if not generating and ready:
        try:
            if any((g.get("util") or 0) >= 20 for g in (gpus or [])):
                generating = True
        except Exception:
            pass
    if not rows:
        res = dict(base, generating=generating, busy=generating,
                   state="生成中" if generating else "等待请求")
        c.update(ts=now, data=res)
        return res
    latest = rows[0]
    if latest[0] and now - latest[0] / 1000.0 <= 4:
        generating = True
    since_ms = started_ts * 1000 if started_ts else 0
    cur = [r for r in rows if r[0] and r[0] >= since_ms] or rows
    recent = [r for r in cur if r[0] and now - r[0] / 1000.0 <= 30] or [cur[0]]

    def tps(r):
        out, gen = r[3] or 0, r[4] or 0
        return (out / (gen / 1000.0)) if gen > 50 and out > 0 else None

    tok_s = tps(cur[0]) or next((v for v in (tps(r) for r in recent) if v is not None), None)
    sum_out = sum((r[3] or 0) for r in recent)
    sum_gen = sum((r[4] or 0) for r in recent)
    avg = (sum_out / (sum_gen / 1000.0)) if sum_gen > 50 and sum_out > 0 else None
    p_tok = (cur[0][1] or 0) - (cur[0][2] or 0)
    pps = (p_tok / (cur[0][5] / 1000.0)) if cur[0][5] and p_tok > 0 else None
    res = dict(base,
               ok=True,
               tok_s=round(tok_s, 1) if tok_s else None,
               avg_tok_s=round(avg, 1) if avg else None,
               prompt_tok_s=round(pps, 1) if pps else None,
               tokens_total=int(sum((r[1] or 0) + (r[3] or 0) for r in cur)),
               ctx_used=cur[0][1] or None,
               busy=generating, generating=generating,
               state="生成中" if generating else "空闲",
               window_s=round((cur[0][4] or 0) / 1000.0, 1),
               hint="" if tok_s else "本次请求尚无速度数据，等待下一次生成完成。")
    if not ready:
        res.update(tok_s=None, avg_tok_s=None, prompt_tok_s=None,
                   state="加载中", hint="Magnitude 模型加载中，速度与用量在就绪后显示。")
    c.update(ts=now, data=res)
    return res


PENDING = {}           # pid -> {id, name, engine, port, mid, started_at, ready_seen, log}
_RESTART_LOCK = threading.Lock()  # held for process lifetime once a restart is scheduled
_HTTPD = None


def _restart_worker():
    """Release port 8090, spawn a fresh server.py (retrying transient spawn failures), then exit."""
    time.sleep(0.9)  # let POST response flush
    try:
        if _HTTPD is not None:
            _HTTPD.shutdown()
            _HTTPD.server_close()
    except Exception:
        pass
    time.sleep(0.4)
    pyexe = sys.executable
    if Path(pyexe).name.lower() == "pythonw.exe":
        cand = Path(pyexe).with_name("python.exe")
        if cand.exists():
            pyexe = str(cand)
    LOGDIR.mkdir(parents=True, exist_ok=True)
    cmd = [pyexe, str(HERE / "server.py"), str(WORKBENCH_PORT)]
    with open(LOGDIR / "server-stdout.log", "ab") as out:
        for attempt in range(10):
            for flags in (0x00000208 | 0x01000000, 0x00000208, 0x08000008):
                try:
                    p = subprocess.Popen(cmd, cwd=str(HERE), stdin=subprocess.DEVNULL,
                                         stdout=out, stderr=subprocess.STDOUT,
                                         creationflags=flags, close_fds=True)
                    out.write(("\n[restart] spawned new server pid=%d flags=%s\n" % (p.pid, hex(flags))).encode("utf-8"))
                    out.flush()
                    time.sleep(0.3)
                    os._exit(0)
                except Exception as e:
                    out.write(("[restart] spawn retry attempt=%d err=%r\n" % (attempt, e)).encode("utf-8", "replace"))
                    out.flush()
                    time.sleep(0.4)
            time.sleep(0.6)


def _shutdown_worker():
    """Release port 8090, then exit without respawning."""
    time.sleep(0.9)  # let POST response flush
    try:
        if _HTTPD is not None:
            _HTTPD.shutdown()
            _HTTPD.server_close()
    except Exception:
        pass
    time.sleep(0.3)
    os._exit(0)


def request_shutdown():
    """Stop the workbench backend; no auto-respawn."""
    if not _RESTART_LOCK.acquire(blocking=False):
        return {"ok": True, "already": True, "msg": "后端正在退出中"}
    try:
        threading.Thread(target=_shutdown_worker, daemon=False).start()
        return {"ok": True, "msg": "正在关闭后端"}
    except Exception as e:
        _RESTART_LOCK.release()
        return {"ok": False, "error": "关闭失败: %s" % e}


def request_restart():
    """Restart workbench backend in-place via background worker."""
    if not _RESTART_LOCK.acquire(blocking=False):
        return {"ok": True, "already": True, "old_pid": os.getpid(), "msg": "后端正在重启中"}
    out = _start_restart_worker()
    if not out['ok']:
        _RESTART_LOCK.release()
    return out


def _start_restart_worker():
    try:
        threading.Thread(target=_restart_worker, daemon=False).start()
        return {"ok": True, "old_pid": os.getpid(), "msg": "正在重启后端和前端"}
    except Exception as e:
        return {"ok": False, "error": "重启失败: %s" % e}
LAST_FAIL = {}         # mid -> {id, name, engine, port, ts, reason, detail, log}  最近一次启动失败
def runtime_version():
    if not EXE.exists():
        return ""
    if _VER["ts"] and time.time() - _VER["ts"] < 3600:
        return _VER["v"]
    v = ""
    try:
        r = subprocess.run([str(EXE), "--version"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=8,
                           creationflags=NO_WINDOW)
        if r.returncode == 0:
            txt = (r.stdout or "") + (r.stderr or "")
            first = next((ln.strip() for ln in txt.splitlines() if ln.strip()), "")
            # 原始首行为 "version: 9810 (2f41fe13c)"，只取后半段，避免前端再拼出「版本 version:」
            m = re.match(r"(?i)^version\s*:\s*(.+)$", first)
            v = m.group(1).strip() if m else first
    except Exception:
        pass
    cache = LOGDIR / "runtime_version.txt"
    if v:
        # 只在成功取到版本时缓存，避免子进程瞬时失败被空值缓存一小时
        _VER.update(ts=time.time(), v=v)
        try:
            cache.write_text(v, encoding="utf-8")
        except Exception:
            pass
    else:
        # 显卡被其他程序占满时 --version 可能失败，退回上次成功识别的版本
        try:
            v = cache.read_text(encoding="utf-8").strip()
        except Exception:
            pass
    return v


def uptime(started):
    if not started:
        return 0
    try:
        return max(0, int((datetime.now() - datetime.strptime(started, "%Y-%m-%d %H:%M:%S")).total_seconds()))
    except Exception:
        return 0


def gpu_label(mode, gpus):
    if mode == "both":
        return "双卡自动卸载（默认）"
    if mode in ("cuda0", "cuda1"):
        i = 0 if mode == "cuda0" else 1
        g = next((x for x in gpus if x["index"] == i), None)
        return "仅 GPU %d · %s" % (i, g["name"] if g else "CUDA%d" % i)
    return "外部启动 / 未指定"


def ctx_options(c):
    """模型支持的上下文档位（按刻度顺序）。
    可选模型：8K 起直到 max_ctx；固定模型：只有自身档位，滑块不能滑到其他档。"""
    if c.get("ctx_selectable"):
        mx = int(c.get("max_ctx") or 0)
        return [k for k, v in CTX_STOPS if v <= mx]
    ctx = int(c.get("ctx") or 0)
    for k, v in CTX_STOPS:
        if v == ctx:
            return [k]
    le = [k for k, v in CTX_STOPS if v <= ctx]
    return [le[-1]] if le else [CTX_STOPS[0][0]]


def ctx_default(c, opts=None):
    """默认档位 = 模型原生上下文（效率最高、无需 YaRN）：Qwen4 为 256K，翻译模型为 8K。"""
    opts = opts if opts is not None else ctx_options(c)
    ctx = int(c.get("ctx") or 0)
    for k, v in CTX_STOPS:
        if v == ctx and k in opts:
            return k
    return opts[-1] if opts else "256"


def resolve_ctx(c, ctx_key):
    """返回实际上下文大小及对应 YaRN 参数。"""
    opts = ctx_options(c)
    if c.get("ctx_selectable") and ctx_key in CTX_PRESETS and ctx_key in opts:
        ctx = CTX_PRESETS[ctx_key]
        rope = CTX_ROPE.get(ctx_key)
    else:
        ctx = c["ctx"]
        rope = c.get("rope")
    return ctx, rope


def normalize_draft_n_max(c, draft_n_max):
    if not c.get("draft") or draft_n_max is None or draft_n_max == "":
        return None, ""
    try:
        v = int(draft_n_max)
    except Exception:
        return None, "无效草稿长度: %s" % draft_n_max
    lo = int(c.get("draft_min") or 2)
    hi = int(c.get("draft_max") or 16)
    if v < lo or v > hi:
        return None, "草稿长度应在 %d–%d 之间" % (lo, hi)
    return v, ""


def build_args(c, gpu_mode="both", ctx_key=None, vision=None, draft_n_max=None):
    a = ["-m", str(MODELS / c["file"])]
    # 视觉开关：关闭时不传 --mmproj，省下约 0.9 GiB 显存与加载时间
    use_vision = (vision is True) if vision is not None else bool(c.get("vision"))
    if c.get("mmproj") and use_vision:
        a += ["--mmproj", str(MODELS / c["mmproj"])]
    if c.get("ple"):
        a += ["--ple", str(MODELS / c["ple"]), "-ot", "per_layer_token_embd=CPU"]
    a += list(c["extra"])
    if c.get("draft"):
        a += ["--spec-draft-model", str(MODELS / c["draft"])]
        if c.get("dspine"):
            if draft_n_max is None:
                draft_n_max = c["draft_default"]
            if GPU_MODES.get(gpu_mode):
                a += ["--spec-draft-device", GPU_MODES[gpu_mode]]
        if draft_n_max is not None:
            a += ["--spec-draft-n-max", str(int(draft_n_max))]
    ctx, rope = resolve_ctx(c, ctx_key)
    a += ["-c", str(ctx)]
    if rope:
        a += ["--rope-scaling", rope[0], "--rope-scale", rope[1]]
    dev = GPU_MODES.get(gpu_mode)
    if dev:
        a += ["--device", dev]
    a += ["--metrics", "--host", "0.0.0.0", "--port", str(c["port"]), "--alias", c["alias"]]
    return [str(DSPINE_EXE if c.get("dspine") else EXE)] + a


# usage_store.py
"""Daily usage persistence and session accounting."""
import json
import time
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------------------
# Token 用量统计：跟踪运行实例的累计 token，实例停止时结算为一条会话记录，
# 按天聚合持久化到 logs/workbench/token_usage.json（供监控页「Token 用量」面板）。
# ---------------------------------------------------------------------------
USAGE_FILE = Path(__file__).resolve().parent.parent / "logs" / "workbench" / "token_usage.json"
_USAGE = {"mtime": 0.0, "data": None}
USAGE_DAYS_KEEP = 14        # 每日聚合保留最近 N 天
USAGE_SESSIONS_KEEP = 200   # 会话明细保留最近 N 条
USAGE_ACTIVE = {}           # pid -> 跟踪中的实例


def _usage_load():
    try:
        st = USAGE_FILE.stat()
        if _USAGE["data"] is not None and _USAGE["mtime"] == st.st_mtime:
            return _USAGE["data"]
        d = json.loads(USAGE_FILE.read_text(encoding="utf-8")) or {}
        _USAGE.update(mtime=st.st_mtime, data=d)
        return d
    except Exception:
        return {"days": {}, "sessions": []}


_USAGE_SAVE_TS = 0.0

def _usage_save(d, debounce=False):
    global _USAGE_SAVE_TS
    _USAGE["data"] = d
    now = time.time()
    if debounce and now - _USAGE_SAVE_TS < 10:
        return
    try:
        USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
        USAGE_FILE.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        _USAGE.update(mtime=USAGE_FILE.stat().st_mtime, data=d)
        _USAGE_SAVE_TS = now
    except Exception:
        pass


def usage_track(servers):
    # 每次 status() 调用：更新在途实例的累计值；消失的实例结算为会话。
    d = _usage_load()
    days = d.setdefault("days", {})
    sessions = d.setdefault("sessions", [])
    model_totals = d.setdefault("model_stats", {})
    checkpoints = d.setdefault("model_checkpoints", {})
    changed = False
    today = datetime.now().strftime("%Y-%m-%d")
    live_pids = set()
    for sv in servers:
        pid = sv.get("pid")
        if not isinstance(pid, int) or pid <= 0:
            continue                      # Magnitude 用负数伪 pid，单独处理
        # 只要进程还在实例列表里就算存活——/metrics 偶发读取失败不能误判为已停止
        live_pids.add(pid)
        mt = sv.get("metrics") or {}
        out = mt.get("tokens_total")
        prompt = mt.get("prompt_tokens_total")
        if out is None:
            continue
        if sv.get("id"):
            key = sv["id"] + "|" + str(pid) + "|" + str(sv.get("started") or "")
            stat = model_totals.setdefault(sv["id"], {"name": sv.get("name"), "engines": {}})
            engine = sv.get("engine") or "unknown"
            agg = stat["engines"].setdefault(engine, {"instances": 0, "output": 0, "input": 0, "generation_seconds": 0})
            previous = checkpoints.get(key)
            values = [out or 0, prompt or 0, mt.get("generation_seconds_total") or 0]
            if previous is None:
                agg["instances"] += 1
                previous = [0, 0, 0]
                changed = True
            for index, field in enumerate(("output", "input", "generation_seconds")):
                delta = max(0, values[index] - previous[index])
                if delta:
                    agg[field] += delta
                    changed = True
            checkpoints[key] = [max(values[i], previous[i]) for i in range(3)]
            ds = mt.get("dspine") or {}
            events = ds.get("events") or []
            if events:
                draft = agg.setdefault("draft_totals", {"accepted": 0, "generated": 0, "requests": 0, "mean_sum": 0})
                last_offset = d.setdefault("draft_checkpoints", {}).get(key, -1)
                for event in events:
                    if event["offset"] > last_offset:
                        draft["accepted"] += event["accepted"]
                        draft["generated"] += event["generated"]
                        draft["requests"] += 1
                        draft["mean_sum"] += event["mean"]
                        d["draft_checkpoints"][key] = event["offset"]
                        changed = True
            if ds.get("acceptance") is not None:
                latest = {k: ds.get(k) for k in ("acceptance", "mean_length", "draft_length", "speedup")}
                if agg.get("dspine_latest") != latest:
                    agg["dspine_latest"] = latest
                    changed = True
        act = USAGE_ACTIVE.get(pid)
        if not act:
            try:
                st_ts = datetime.strptime(sv.get("started") or "",
                                          "%Y-%m-%d %H:%M:%S").timestamp()
            except Exception:
                st_ts = time.time()
            act = USAGE_ACTIVE[pid] = {
                "mid": sv.get("id"), "name": sv.get("name"), "engine": sv.get("engine"),
                "started_ts": st_ts, "max_out": out, "max_prompt": prompt or 0}
        else:
            if out > act["max_out"]:
                act["max_out"] = out
            if prompt and prompt > act["max_prompt"]:
                act["max_prompt"] = prompt
    settled = False
    for pid in list(USAGE_ACTIVE):
        if pid in live_pids:
            continue
        act = USAGE_ACTIVE.pop(pid)
        dur = max(1, int(time.time() - act["started_ts"]))
        sessions.append({
            "id": act["mid"], "name": act["name"], "engine": act["engine"],
            "started": datetime.fromtimestamp(act["started_ts"]).strftime("%Y-%m-%d %H:%M:%S"),
            "ended": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "tokens_out": act["max_out"], "tokens_prompt": act["max_prompt"],
            "duration_sec": dur,
            "avg_tok_s": round(act["max_out"] / dur, 1) if act["max_out"] else 0})
        day = days.setdefault(today, {"tokens_out": 0, "tokens_prompt": 0,
                                       "sessions": 0, "seconds": 0})
        day["tokens_out"] += act["max_out"]
        day["tokens_prompt"] += act["max_prompt"]
        day["sessions"] += 1
        day["seconds"] += dur
        settled = True
    if len(sessions) > USAGE_SESSIONS_KEEP:
        del sessions[:-USAGE_SESSIONS_KEEP]
    if len(days) > USAGE_DAYS_KEEP:
        for k in sorted(days)[:len(days) - USAGE_DAYS_KEEP]:
            days.pop(k, None)
    if settled:
        _usage_save(d)
    elif changed:
        _usage_save(d, debounce=True)
    return d


def usage_summary(d):
    # 给前端 /api/status 的用量摘要：今日 + 在途实例 + 近期会话 + 每日趋势。
    today = datetime.now().strftime("%Y-%m-%d")
    days = d.get("days") or {}
    day = days.get(today) or {"tokens_out": 0, "tokens_prompt": 0, "sessions": 0, "seconds": 0}
    live = []
    now = time.time()
    for pid, act in USAGE_ACTIVE.items():
        dur = max(1, int(now - act["started_ts"]))
        live.append({"pid": pid, "id": act["mid"], "name": act["name"],
                     "engine": act["engine"], "tokens_out": act["max_out"],
                     "tokens_prompt": act["max_prompt"], "duration_sec": dur,
                     "avg_tok_s": round(act["max_out"] / dur, 1) if act["max_out"] else 0})
    trend = []
    for k in sorted(days)[-7:]:
        v = days[k]
        trend.append({"date": k, "tokens_out": v.get("tokens_out", 0),
                      "sessions": v.get("sessions", 0)})
    total_out = sum(v.get("tokens_out", 0) for v in days.values())
    return {"today": day, "live": live, "model_stats": d.get("model_stats") or {},
            "sessions": (d.get("sessions") or [])[-12:],
            "trend": trend, "total_tokens_out": total_out}


_STATUS_LOCK = threading.Lock()
_STATUS_LAST = {"ts": 0.0, "v": None}


def status():
    now = time.time()
    cached = _STATUS_LAST["v"]
    if cached is not None and now - _STATUS_LAST["ts"] < 2.0:
        return cached
    if not _STATUS_LOCK.acquire(blocking=False):
        return cached if cached is not None else {}
    try:
        if _STATUS_LAST["v"] is not None and time.time() - _STATUS_LAST["ts"] < 2.0:
            return _STATUS_LAST["v"]
        v = _status_compute()
        _STATUS_LAST.update(ts=time.time(), v=v)
        return v
    finally:
        _STATUS_LOCK.release()


def _status_compute():
    procs = get_procs()
    live = {p["pid"] for p in procs}
    for k in list(RUNTIME_INFO):
        if k not in live:
            del RUNTIME_INFO[k]
    for k in list(_METRIC_SAMPLES):
        if k not in live:
            del _METRIC_SAMPLES[k]
    for k in list(_GEN_LAST):
        if k not in live:
            del _GEN_LAST[k]
    for k in list(_SLOT_SAMPLES):
        if k not in live:
            del _SLOT_SAMPLES[k]
    gpus = get_gpus()
    servers, warnings = [], []
    base_mem = _BASE.get("mem") or {}
    base_fresh = (time.time() - float(_BASE.get("ts") or 0)) < BASE_TTL
    for p in procs:
        cmd = p.get("cmd") or ""
        engine = "strata" if is_strata_cmd(cmd) else "llamacpp"
        info = parse_strata_cmd(cmd) if engine == "strata" else parse_cmd(cmd)
        port = info["port"]
        cat = next((c for c in CATALOG
                    if c["port"] == port or c["alias"] == info["alias"]), None)
        pr = probe(port)
        age = uptime(p.get("started", ""))
        mode = RUNTIME_INFO.get(p["pid"], {}).get("gpu_mode")
        if not mode:
            # 后端重启后 RUNTIME_INFO 丢失：按启动参数推断（工作台启动的实例带 --metrics）
            if engine == "strata":
                mode = "both"
            elif re.search(r"--device\s+CUDA0\b", cmd, re.I):
                mode = "cuda0"
            elif re.search(r"--device\s+CUDA1\b", cmd, re.I):
                mode = "cuda1"
            elif "--metrics" in cmd:
                mode = "both"
            else:
                mode = "external"
        hint = ""
        timeout = 420 if engine == "strata" else 180
        if not pr["ready"] and age > timeout:
            hint = "进程已运行 %d 秒仍未就绪，可能加载失败；展开启动日志查看错误。" % age
            warnings.append(hint)
        mid = cat["id"] if cat else None
        if pr["ready"]:
            st = {"label": "就绪", "step": 3}
        elif engine == "strata":
            st = {"label": "加载中（Strata 首启约 3–5 分钟）", "step": 1}
        else:
            st = load_stage(mid, info["alias"], age)
        if not pr["ready"]:
            met = {"ok": False, "tok_s": None, "avg_tok_s": None, "prompt_tok_s": None,
                   "tokens_total": None, "busy": False, "state": "加载中",
                   "window_s": 0, "generating": False}
        else:
            met = (strata_metrics(port, p["pid"]) if engine == "strata"
                   else metrics_state(port, p["pid"]))
        if cat and cat.get("dspine"):
            met["dspine"] = dspine_stats(mid, cmd, met, root=ROOT, logdir=LOGDIR)
        servers.append({
            "pid": p["pid"], "rss": p.get("rss", 0), "started": p.get("started", ""),
            "uptime_sec": age, "engine": engine,
            "port": port, "alias": info["alias"], "model_file": info["model_file"],
            "ctx": info["ctx"], "id": cat["id"] if cat else None,
            "name": cat["name"] if cat else (info["alias"] or "未知模型"),
            "ready": pr["ready"], "model_ids": pr["model_ids"], "stage": st["label"],
            "stage_step": st["step"],
            "api_latency_ms": pr["latency_ms"], "fail_hint": hint,
            "metrics": met,
            "generating": bool(met.get("generating")),
            "gpu_mode": mode, "gpu_label": gpu_label(mode, gpus),
            "vision": (bool(info.get("vision")) if engine == "strata"
                       else bool(re.search(r"--mmproj\s+\S+", cmd))),
            "api_local": "http://127.0.0.1:%d/v1" % port if port else "",
            "api_lan": "http://%s:%d/v1" % (LAN_IP, port) if port else "",
            # Strata 自带专属页面；加 cache-buster 防止浏览器沿用同端口旧 llama.cpp 页面缓存
            "web_ui": (("http://127.0.0.1:%d/?wb=%d" % (port, p["pid"])) if engine == "strata"
                       else "http://127.0.0.1:%d/" % port) if port else "",
        })
    # Magnitude 引擎：把驻留/加载中的模型作为一条实例并入
    mag = mag_state()
    if mag.get("up") and mag.get("active"):
        act = mag["active"]
        mc = next((x for x in CATALOG if x.get("magnitude_id") == act["id"]), None)
        mp = mag_process() or {}
        tag = str(act.get("tag") or "")
        ready = tag.lower() in MAG_READY_TAGS
        stage = "加载中（Magnitude 首次加载需编译内核）" if tag in ("Loading", "Starting") else ("加载中" if not ready else "就绪")
        if act.get("stage"):
            stage += " · " + act["stage"]
            if act.get("fraction") is not None:
                stage += " %d%%" % round(float(act["fraction"]) * 100)
        started = mp.get("started") or ""
        try:
            st_ts = datetime.strptime(started, "%Y-%m-%d %H:%M:%S").timestamp() if started else 0
        except Exception:
            st_ts = 0
        met = mag_metrics(act["id"], (mc or {}).get("ctx", 1048576), st_ts, gpus, ready, mag_local=MAG_LOCAL)
        servers.append({
            "pid": mp.get("pid") or -MAG_PORT, "rss": mp.get("rss", 0), "started": started,
            "uptime_sec": uptime(started) if started else 0, "engine": "magnitude",
            "port": MAG_PORT, "alias": act["id"], "model_file": act["id"],
            "ctx": (mc or {}).get("ctx", 1048576), "id": mc["id"] if mc else None,
            "name": mc["name"] if mc else (act.get("name") or "Magnitude 模型"),
            "ready": ready, "model_ids": [act["id"]], "stage": stage,
            "stage_step": 3 if ready else 1, "api_latency_ms": None, "fail_hint": "",
            "metrics": met,
            "generating": bool(met.get("generating")), "gpu_mode": "both",
            "gpu_label": "Magnitude 自动分配", "vision": True,
            "api_local": "http://127.0.0.1:%d/inference/v1" % MAG_PORT,
            "api_lan": "http://%s:%d/inference/v1" % (LAN_IP, MAG_PORT),
            "web_ui": "http://127.0.0.1:%d/" % MAG_PORT,
        })
    # 本实例显存占用：当前已用 − 启动前基线（估算，桌面程序波动会带来误差）
    has_run = len(servers) > 0
    # ---- 启动失败跟踪：实例在就绪前消失 → 记录失败原因 ----
    live_ports = {sv["port"] for sv in servers}
    for sv in servers:
        rec = PENDING.get(sv["port"])
        if rec:
            if sv["ready"]:
                rec["ready_seen"] = True
                LAST_FAIL.pop(rec.get("mid"), None)
            else:
                rec["pid"] = sv["pid"]
    for port, rec in list(PENDING.items()):
        if port in live_ports:
            continue
        if rec.get("ready_seen"):
            PENDING.pop(port, None)          # 正常停止（已就绪过）
            continue
        if time.time() - rec.get("started_at", 0) < 25:
            continue                          # 刚发起，进程/端口还没出现，先不下结论
        _record_fail(rec.get("mid"), rec.get("name"), rec.get("engine"), port,
                     "进程在就绪前退出（加载失败或被终止）", rec.get("log"))
        PENDING.pop(port, None)
    for g in gpus:
        b = base_mem.get(g["uuid"])
        if has_run and base_fresh and isinstance(b, (int, float)):
            g["self_mem"] = round(max(0.0, g["mem_used"] - float(b)), 0)
        else:
            g["self_mem"] = None
    self_total = (sum(g["self_mem"] for g in gpus if g.get("self_mem") is not None)
                  if any(g.get("self_mem") is not None for g in gpus) else None)
    owned = {s["port"] for s in servers}
    conflicts = [c["port"] for c in CATALOG
                 if c["port"] and c["port"] not in owned and port_busy(c["port"])]
    for p in conflicts:
        warnings.append("端口 %d 已被非工作台进程占用，启动对应模型会失败。" % p)
    if not EXE.exists():
        warnings.append("运行时 llama-server.exe 不存在，无法启动任何模型。")
    fw = firewall_state()
    if fw["ok"] and not fw["full"]:
        warnings.append("防火墙只放行 8080–8083：8084/8085 上的新模型仅本机可达。"
                        "局域网设备要使用，请以管理员身份运行 workbench\\open-lan.bat 补建规则。")
    elif not fw["ok"]:
        warnings.append("模型接口 8080–8085 的防火墙规则未覆盖当前网络：其他机器连不上模型，"
                        "需以管理员运行 workbench\\open-lan.bat。")
    if BIND_HOST not in ("127.0.0.1", "localhost") and not workbench_fw_ok():
        warnings.append("工作台 8090 未对当前网络（%s）放行：局域网其他电脑打不开页面，"
                        "请以管理员身份运行 workbench\\open-lan.bat。"
                        % (_active_profile_cn() or "未知"))
    ram = get_ram()
    # 常态下 mmap 权重会让 Windows 内存占用到 90% 左右，属于正常；只在余量真的很小时提示
    if servers and ram["free"] < 2 * 1024 ** 3:
        warnings.append("物理内存余量不足 2 GiB（剩余 %.1f GiB），继续加载或换更大模型容易失败。"
                        % (ram["free"] / 1073741824))
    usage_data = usage_track(servers)
    cutoff = time.time() - 1800
    errors = sorted((v for v in LAST_FAIL.values() if v.get("_t", 0) > cutoff),
                    key=lambda x: x.get("_t", 0), reverse=True)
    return {
        "ok": True, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "running": len(servers) > 0, "servers": servers,
        "errors": errors,
        "ram": ram, "gpus": gpus, "gpu_procs": get_gpu_procs(),
        "sys": _sys_overview(),
        "gpu_self_total": self_total,
        "runtime_ok": EXE.exists(), "runtime_version": runtime_version(),
        "magnitude_ok": MAG_CMD.exists(), "magnitude_port": MAG_PORT,
        "magnitude_up": bool(mag.get("up")),
        "root": str(ROOT), "lan_ip": LAN_IP,
        "usage": usage_summary(usage_data),
        "firewall_ok": fw["ok"], "firewall_full": fw["full"], "port_conflicts": conflicts,
        "warnings": warnings, "gpu_modes": list(GPU_MODES.keys()),
        "ctx_stops": [{"key": k, "value": v,
                       "label": ("1M" if v >= 1048576 else "%dK" % (v // 1024))}
                      for k, v in CTX_STOPS],
        "ctx_options": list(CTX_PRESETS.keys()), "ctx_presets": CTX_PRESETS,
        "workbench_port": WORKBENCH_PORT,
        "web_ui_local": "http://127.0.0.1:%d/" % WORKBENCH_PORT,
        "web_ui_lan": "https://%s:%d/" % (LAN_IP, WORKBENCH_PORT),
        "access_custom": bool(ACCESS.record or os.environ.get("WB_TOKEN")),
        "access_token_updated": ACCESS.record.get("updated", ""),
        "bind_host": BIND_HOST,
        "lan_enabled": BIND_HOST not in ("127.0.0.1", "localhost"),
        "workbench_fw_ok": workbench_fw_ok(),
        "fw_profile": _active_profile_cn(),
    }


def _dl_pct(mp, total):
    """正在用 fast_dl.py 下载时估算完成百分比；未在下载返回 None。"""
    if mp.exists():
        return None
    if mp.name == MUSE_RELEASE + "-Q4_K_P.gguf" and (ROOT / "Muse-parts").is_dir():
        parts = [part.stat() for part in (ROOT / "Muse-parts").iterdir() if part.name.isdigit()]
        if parts and time.time() - max(part.st_mtime for part in parts) < 600:
            return min(100, 100 * sum(part.st_size for part in parts) / total)
    tmpdir = mp.parent / (".parts_" + mp.name)
    donefile = tmpdir / "done.txt"
    if not tmpdir.exists() or not total:
        return None
    starts = []
    if donefile.exists():
        for x in donefile.read_text().split():
            if x.isdigit():
                starts.append(int(x))
    starts.sort()
    chunk = (starts[1] - starts[0]) if len(starts) >= 2 else 4194304
    got = sum(min(chunk, max(0, total - s)) for s in starts)
    done_set = set(starts)
    try:
        for f in tmpdir.iterdir():
            if not f.name.startswith("c_"):
                continue
            try:
                s = int(f.name[2:])
            except ValueError:
                continue
            if s not in done_set:
                got += min(f.stat().st_size, chunk, max(0, total - s))
    except OSError:
        pass
    return round(min(100.0, got * 100.0 / total), 1)


ENGINE_TESTS_FILE = LOGDIR / "test_lsm_results.json"
ENGINE_TESTS_CACHE = {"mtime": 0.0, "data": {}}
ENGINE_PASS = ("PASS", "PASS_AFTER_FIX")


def load_engine_tests():
    """读取 L/S/M 启动测试结果，作为启动按钮可用性的唯一事实来源。"""
    try:
        st = ENGINE_TESTS_FILE.stat()
    except OSError:
        return {}
    cache = ENGINE_TESTS_CACHE
    if cache["mtime"] == st.st_mtime:
        return cache["data"]
    data = {}
    try:
        for r in json.loads(ENGINE_TESTS_FILE.read_text(encoding="utf-8")):
            e = r.get("engine") or ""
            res = r.get("result") or ""
            fixed = r.get("after_fix") or {}
            secs = r.get("secs") or fixed.get("secs")
            data.setdefault(r.get("id") or "", {})[e] = {
                "result": res,
                "ok": res in ENGINE_PASS,
                "secs": secs,
                "label": r.get("label") or "",
            }
    except (OSError, ValueError, TypeError):
        data = {}
    cache["mtime"], cache["data"] = st.st_mtime, data
    return data


def allowed_engines(c, tests=None):
    """启动测试通过的组合才允许启动；无测试记录时退回静态配置。"""
    tests = load_engine_tests() if tests is None else tests
    t = tests.get(c["id"])
    if t is None:
        return c.get("engines") or ["llamacpp"]
    return [e for e in ("llamacpp", "strata", "magnitude") if t.get(e, {}).get("ok")]


# 首页模型列表按系列分组（稳定排序，系列内保持 CATALOG 原顺序）
_SERIES_RANK = (("qwen4-", 0), ("qwen38-", 1), ("qwen36-", 2),
                ("muse-", 3), ("hy-", 4))


def _series_rank(mid):
    for prefix, rank in _SERIES_RANK:
        if str(mid or "").startswith(prefix):
            return rank
    return 5


def _hf_repo(relative_path):
    """从模型库 owner__repo 目录提取仓库名，不向页面暴露本地路径。"""
    folders = Path(relative_path or '').parts[:-1]
    folder = next((part for part in reversed(folders) if '__' in part), '')
    owner, sep, repo = folder.partition('__')
    if sep and all(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', part) for part in (owner, repo)):
        return owner + '/' + repo
    return None


def catalog():
    out = []
    counted = set()
    try:
        speeds = bench_all.read(bench_all.folder(sys.modules[__name__]) / "baseline.json")
        if not isinstance(speeds, dict):
            speeds = {}
    except (OSError, ValueError):
        speeds = {}
    tests = load_engine_tests()
    for c in CATALOG:
        if not all((MODELS / part).is_file() for part in c["_parts"]):
            continue
        mp = _model_mp(c)
        mm = MODELS / c["mmproj"] if c.get("mmproj") else None
        contribution = 0
        for rel, size in c.get('_library_files', {}).items():
            if rel not in counted:
                counted.add(rel)
                contribution += size
        missing_files = model_download.missing(c, mp)
        cfg_engines = c.get("engines") or ["llamacpp"]
        t = tests.get(c["id"])
        engines = allowed_engines(c, tests)
        mag_only = engines == ["magnitude"]
        api_base = ("http://127.0.0.1:%d/inference/v1" % MAG_PORT if mag_only
                    else "http://127.0.0.1:%d/v1" % c["port"])
        api_lan = ("http://%s:%d/inference/v1" % (LAN_IP, MAG_PORT) if mag_only
                   else "http://%s:%d/v1" % (LAN_IP, c["port"]))
        out.append({
            "id": c["id"], "name": c["name"], "alias": c["alias"], "port": c["port"],
            "ctx": c["ctx"], "max_ctx": c["max_ctx"], "vision": c["vision"],
            "tg": speeds.get(c["id"], {}).get("tps"), "role": re.sub(r"^\d+(?:\.\d+)? ts ", "", c["role"]),
            "benchmark": speeds.get(c["id"]),
            "size_bytes": c["_bytes"],
            "library_contribution_bytes": contribution,
            "weight_bytes": c.get("weight_bytes") or c["_bytes"],
            "ctx_selectable": bool(c.get("ctx_selectable")),
            "ctx_options": ctx_options(c),
            "ctx_default": ctx_default(c),
            "ctx_safe": int(c.get("ctx_safe") or 0) or None,
            "pin_gpu": c.get("pin_gpu") or None,
            "vision_selectable": bool(c.get("mmproj")),
            "has_draft": bool(c.get("draft")),
            "draft_min": int(c.get("draft_min") or 2) if c.get("draft") else None,
            "draft_max": int(c.get("draft_max") or 16) if c.get("draft") else None,
            "draft_default": int(c.get("draft_default") or 6) if c.get("draft") else None,
            "engines": engines,
            "engine_tests": t or {},
            "engine_cfg": cfg_engines,
            "dspine": bool(c.get("dspine")), "embedding": bool(c.get("embedding")),
            "missing_files": [item.name for item in missing_files],
            "model_exists": not any(item != mm for item in missing_files) and (not c.get("dspine") or DSPINE_EXE.is_file()),
            "downloading_pct": _dl_pct(mp, c.get("weight_bytes") or 0),
            "mmproj_exists": (mm.exists() if mm else None),
            "api_local": api_base,
            "api_lan": api_lan,
            "repo": _hf_repo(c.get("file")), "draft_repo": _hf_repo(c.get("draft")),
            "api_model": (c.get("magnitude_id") if mag_only else c["alias"]) or c["alias"],
            "magnitude_id": c.get("magnitude_id") or None,
            "is_magnitude_only": mag_only,
        })
    out.sort(key=lambda m: _series_rank(m["id"]))
    return out


def _log_tail(logpath, maxlen=400):
    """抓日志末尾几行有信息量的内容，作为启动失败原因。"""
    try:
        p = Path(logpath)
        if not p.exists():
            return ""
        with open(p, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 8192))
            raw = f.read().decode("utf-8", "replace")
    except Exception:
        return ""
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    hits = [ln for ln in lines if re.search(
        r"error|fail|fatal|cuda|out of memory|oom|abort|exception|traceback|not found|refused|denied|invalid",
        ln, re.I)]
    pick = (hits[-3:] if hits else lines[-3:])
    txt = " | ".join(pick)
    return txt[-maxlen:]


def _record_fail(mid, name, engine, port, reason, logpath=""):
    reason = (reason or "未知错误").strip()
    detail = _log_tail(logpath) if logpath else ""
    if (engine or "") == "strata":
        eng = _log_tail(LOGDIR / "strata-engine.log", 300)
        if eng:
            detail = ((detail + " || engine: " + eng) if detail else eng)[:700]
    if (engine or "") == "magnitude":
        inf = Path.home() / ".magnitude" / "logs" / "inference.log"
        eng = _log_tail(inf, 300)
        if eng:
            detail = ((detail + " || engine: " + eng) if detail else eng)[:700]
    item = {
        "id": mid, "name": name or mid, "engine": engine or "llamacpp", "port": port,
        "_t": time.time(),
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "reason": reason[:300], "detail": detail,
        "log": str(logpath) if logpath else "",
    }
    if mid:
        LAST_FAIL[mid] = item
    return item


def start_model(mid, gpu_mode="both", ctx_key=None, vision=None, engine=None, draft_n_max=None):
    c = next((x for x in CATALOG if x["id"] == mid), None)
    if not c:
        return {"ok": False, "error": "未知模型 id: %s" % mid}
    # 声明了 pin_gpu 的模型固定在自己的显卡上，
    # 忽略界面上的显卡选择，避免误放到主卡上抢主模型显存。
    if c.get("pin_gpu"):
        gpu_mode = c["pin_gpu"]
    if gpu_mode not in GPU_MODES:
        return {"ok": False, "error": "无效显卡选择: %s" % gpu_mode}
    engines = allowed_engines(c)
    engine = (engine or "llamacpp").strip().lower()
    if engine not in ("llamacpp", "strata", "magnitude"):
        return {"ok": False, "error": "无效引擎: %s" % engine}
    if engine not in engines:
        return {"ok": False, "error": "%s 不支持 %s 引擎（可选: %s）" %
                (c["name"], engine, " / ".join(engines))}
    if engine == "llamacpp":
        draft_n_max, draft_err = normalize_draft_n_max(c, draft_n_max)
        if draft_err:
            return {"ok": False, "error": draft_err}
    if engine == "strata":
        if gpu_mode != "both":
            return {"ok": False, "error": "Strata 引擎自动使用两张显卡，请把显卡选为「双卡」后再启动"}
        if not STRATA_CMD.exists():
            return {"ok": False, "error": "未找到 Strata 运行时: %s" % STRATA_CMD}
        if not STRATA_TEMPLATE.exists():
            return {"ok": False, "error": "未找到 Strata profile 模板: %s" % STRATA_TEMPLATE}
    if engine == "magnitude":
        if not c.get("magnitude_id"):
            return {"ok": False, "error": "%s 没有配置 Magnitude 模型 id" % c["name"]}
        if not MAG_CMD.exists():
            return {"ok": False, "error": "未找到 Magnitude 运行时: %s" % MAG_CMD}
    if engine != "magnitude":
        exe = DSPINE_EXE if c.get("dspine") else EXE
        if not exe.exists():
            return {"ok": False, "error": "运行时不存在: %s" % exe}
        if not (MODELS / c["file"]).exists() and not _model_mp(c).exists():
            return {"ok": False, "error": "权重文件不存在: %s" % c["file"]}
        if c.get("mmproj") and (c.get("vision") if vision is None else vision) and not (MODELS / c["mmproj"]).exists():
            return {"ok": False, "error": "mmproj 不存在: %s" % c["mmproj"]}
        if c.get("draft") and not (MODELS / c["draft"]).exists():
            return {"ok": False, "error": "draft 模型不存在: %s" % c["draft"]}
    with LOCK:
        if c not in CATALOG or not all((MODELS / f).is_file() for f in c['_parts']):
            return dict(ok=False, error='模型库已变化，请刷新后重试')
        existing = get_procs()
        if engine != "magnitude" and mag_state().get("active"):
            return {"ok": False, "error": "Magnitude 模型正在运行并占用显卡，请先在工作台停止它"}
        if engine == "magnitude":
            if existing:
                return {"ok": False, "error": "Magnitude 会自动占用两张显卡，请先停止现有实例 (PID %s)" %
                        ",".join(str(p["pid"]) for p in existing)}
            mag_id = c["magnitude_id"]
            st = mag_state(force=True)
            act = st.get("active") or {}
            if act and act.get("id") == mag_id:
                mp = mag_process() or {}
                return {"ok": True, "pid": mp.get("pid") or -MAG_PORT, "id": mid,
                        "gpu_mode": "both", "engine": "magnitude", "ctx": c["ctx"],
                        "vision": True, "warn": "",
                        "msg": "%s 已在 Magnitude 中运行/加载。" % c["name"]}
            if act:
                r = mag_stop_active()
                if not r.get("ok"):
                    return {"ok": False, "error": "停止当前 Magnitude 模型失败: %s" % r.get("error")}
            ok, err = mag_ensure_service()
            if not ok:
                return {"ok": False, "error": err}
            LOGDIR.mkdir(parents=True, exist_ok=True)
            with open(MAG_LOG, "ab", buffering=0) as f:
                f.write(("\n=== START %s id=%s engine=magnitude model=%s ===\n" %
                         (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), mid, mag_id)).encode("utf-8"))
            rc, out, cerr = mag_run(["models", "load", mag_id], timeout=40)
            if rc != 0:
                return {"ok": False, "error": "Magnitude 加载失败: %s" %
                        (cerr or out or "magnitude models load 失败")[:400]}
            if out:
                with open(MAG_LOG, "ab", buffering=0) as f:
                    f.write((out + "\n").encode("utf-8"))
            _BASE.update(ts=time.time(), mem={g["uuid"]: g["mem_used"] for g in get_gpus()})
            _save_base()
            mp = mag_process() or {}
            PENDING[MAG_PORT] = {"mid": mid, "name": c["name"], "engine": "magnitude",
                                 "started_at": time.time(), "ready_seen": False,
                                 "pid": mp.get("pid"), "log": str(MAG_LOG)}
            LAST_FAIL.pop(mid, None)
            mag_state(force=True)
            return {"ok": True, "pid": mp.get("pid") or -MAG_PORT, "id": mid,
                    "gpu_mode": "both", "engine": "magnitude", "ctx": c["ctx"],
                    "vision": True, "warn": "",
                    "msg": "已发起启动 %s（Magnitude 引擎，自动分配显卡与上下文，首次加载需编译内核，可能数分钟）。" % c["name"]}
        # 允许两张卡各跑一个模型：同一张卡（或双卡模式）仍互斥
        used_gpus = set()
        for p in existing:
            pm = RUNTIME_INFO.get(p["pid"], {}).get("gpu_mode")
            if pm is None:
                m = re.search(r"--device\s+(CUDA\d+)", p.get("cmd") or "")
                pm = "both" if not m else m.group(1).lower()
            used_gpus.add(pm)
        if gpu_mode == "both" and used_gpus:
            return {"ok": False, "error": "双卡模式会占用全部显卡，请先停止现有实例 (PID %s)" %
                    ",".join(str(p["pid"]) for p in existing)}
        if gpu_mode != "both" and ("both" in used_gpus or gpu_mode in used_gpus):
            return {"ok": False, "error": "%s 已被现有实例占用，请先停止它；不同显卡可同时各跑一个模型" %
                    gpu_label(gpu_mode, get_gpus())}
        if port_busy(c["port"]):
            return {"ok": False, "error": "端口 %d 已被其他程序占用，无法启动 %s" % (c["port"], c["name"])}
        if engine == "strata":
            try:
                prof = strata_write_profile(c, ctx_key, vision)
            except Exception as e:
                return {"ok": False, "error": "生成 Strata profile 失败: %s" % e}
            LOGDIR.mkdir(parents=True, exist_ok=True)
            logpath = LOGDIR / "strata-serve.log"
            with open(logpath, "ab", buffering=0) as f:
                f.write(("\n=== START %s engine=strata gpu=both ===\n" %
                         datetime.now().strftime("%Y-%m-%d %H:%M:%S")).encode("utf-8"))
                flags = 0x00000008 | 0x08000000
                breakaway = 0x01000000
                cmd = ["cmd.exe", "/c", str(STRATA_CMD), "serve", "--profile", str(prof)]
                cwd = str(STRATA_CMD.parent.parent)
                try:
                    p = subprocess.Popen(
                        cmd, cwd=cwd, stdin=subprocess.DEVNULL,
                        stdout=f, stderr=subprocess.STDOUT,
                        creationflags=flags | breakaway,
                    )
                except OSError:
                    p = subprocess.Popen(
                        cmd, cwd=cwd, stdin=subprocess.DEVNULL,
                        stdout=f, stderr=subprocess.STDOUT, creationflags=flags,
                    )
            use_vision = (vision is True) if vision is not None else bool(c.get("vision"))
            RUNTIME_INFO[p.pid] = {"gpu_mode": "both", "id": mid, "ts": time.time(),
                                   "vision": use_vision, "engine": "strata"}
            PENDING[c["port"]] = {"mid": mid, "name": c["name"], "engine": "strata",
                                  "started_at": time.time(), "ready_seen": False, "pid": None,
                                  "log": str(LOGDIR / "strata-engine.log")}
            LAST_FAIL.pop(mid, None)
            ctx, _ = resolve_ctx(c, ctx_key)
            return {"ok": True, "pid": p.pid, "id": mid, "gpu_mode": "both",
                    "engine": "strata", "ctx": ctx, "vision": use_vision, "warn": "",
                    "web_ui": "http://127.0.0.1:%d/?wb=%d" % (c["port"], p.pid),
                    "msg": "已发起启动 %s（引擎 Strata，双卡，上下文 %s，视觉%s），首次加载约 3–5 分钟。" %
                           (c["name"], "{:,}".format(ctx), "开" if use_vision else "关")}
        LOGDIR.mkdir(parents=True, exist_ok=True)
        logpath = LOGDIR / ("%s.log" % mid)
        warn = ""
        if gpu_mode != "both":
            idx = 0 if gpu_mode == "cuda0" else 1
            g = next((x for x in get_gpus() if x["index"] == idx), None)
            cap = g["mem_total"] if g else 0
            # Unsloth Qwen4 的第二片是由主机映射的 Engram 表，不能计入单卡权重。
            main = MODELS / c["file"]
            if mid in ("qwen4-35b-a3b-iq4xs", "qwen4-35b-a3b-q3kxl") and main.is_file():
                need = main.stat().st_size / 1048576
            else:
                need = (c.get("weight_bytes") or main.stat().st_size) / 1048576
            if cap and need > cap * 0.9:
                warn = (" 注意：所选显卡 %.1f GiB，权重 %.1f GiB；单卡放不下，"
                        "会大量卸载到 CPU 或加载失败。" % (cap / 1024, need / 1024))
        ctx_now, _ = resolve_ctx(c, ctx_key)
        safe = int(c.get("ctx_safe") or 0)
        if safe and ctx_now > safe:
            warn += (" 注意：%s 上下文超本机推荐上限，生成过程中 KV 增长会 OOM，"
                     "建议不超过 %s。" % ("{:,}".format(ctx_now), "{:,}".format(safe)))
        # 记录启动前每卡已用量，作为「本实例显存占用」的估算基线
        _BASE.update(ts=time.time(), mem={g["uuid"]: g["mem_used"] for g in get_gpus()})
        _save_base()
        with open(logpath, "ab", buffering=0) as f:
            f.write(("\n=== START %s id=%s gpu=%s ===\n" %
                     (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), mid, gpu_mode)).encode("utf-8"))
            flags = 0x00000008 | 0x08000000  # DETACHED_PROCESS | CREATE_NO_WINDOW
            breakaway = 0x01000000           # CREATE_BREAKAWAY_FROM_JOB
            cmd = build_args(c, gpu_mode, ctx_key, vision, draft_n_max)
            try:
                # 脱离父进程所在的作业对象：即使工作台后端（或启动它的宿主程序）被关闭，
                # 模型进程也不会被作业对象的 kill-on-close 一起回收。
                p = subprocess.Popen(
                    cmd, cwd=str(Path(cmd[0]).parent), stdin=subprocess.DEVNULL,
                    stdout=f, stderr=subprocess.STDOUT,
                    creationflags=flags | breakaway,
                )
            except OSError:
                # 作业对象不允许 breakaway 时退回普通分离启动
                p = subprocess.Popen(
                    cmd, cwd=str(Path(cmd[0]).parent), stdin=subprocess.DEVNULL,
                    stdout=f, stderr=subprocess.STDOUT, creationflags=flags,
                )
        use_vision = (vision is True) if vision is not None else bool(c.get("vision"))
        RUNTIME_INFO[p.pid] = {"gpu_mode": gpu_mode, "id": mid, "ts": time.time(),
                               "vision": use_vision, "engine": "llamacpp"}
        PENDING[c["port"]] = {"mid": mid, "name": c["name"], "engine": "llamacpp",
                              "started_at": time.time(), "ready_seen": False, "pid": p.pid,
                              "log": str(logpath)}
        LAST_FAIL.pop(mid, None)
        ctx, _ = resolve_ctx(c, ctx_key)
        return {"ok": True, "pid": p.pid, "id": mid, "gpu_mode": gpu_mode,
                "engine": "llamacpp", "ctx": ctx, "vision": use_vision, "warn": warn.strip(),
                "msg": "已发起启动 %s (PID %d, %s, 上下文 %s, 视觉%s)，通常 30–60 秒就绪。%s" %
                       (c["name"], p.pid, gpu_label(gpu_mode, get_gpus()),
                        "{:,}".format(ctx), "开" if use_vision else "关", warn)}


def stop_model(pid):
    procs = get_procs()
    pids = [p["pid"] for p in procs]
    mag = mag_state(force=True)
    if mag.get("active"):
        mpid = (mag_process() or {}).get("pid")
        if pid == mpid or (pid and pid not in pids) or (not pid and not pids):
            r = mag_stop_active()
            mag_state(force=True)
            return r
    if not pids:
        return {"ok": False, "error": "当前没有运行中的 llama-server"}
    if pid and pid not in pids:
        return {"ok": False, "error": "PID %d 不属于 llama-server，拒绝操作" % pid}
    target = pid or pids[0]
    # 主动停止：清掉该端口的启动跟踪，避免被误判成「启动失败」
    for p in procs:
        if p["pid"] == target:
            cmd = p.get("cmd") or ""
            info = parse_strata_cmd(cmd) if is_strata_cmd(cmd) else parse_cmd(cmd)
            PENDING.pop(info.get("port") or 0, None)
            break
    err = ""
    try:
        r = subprocess.run(["taskkill", "/PID", str(target), "/T", "/F"],
                           capture_output=True, text=True, timeout=12,
                           creationflags=NO_WINDOW)
        if r.returncode == 0:
            return {"ok": True, "pid": target, "msg": "已停止 PID %d" % target}
        err = r.stderr.strip()
    except Exception as e:
        err = str(e)
    # taskkill 不可用/被拦截时，用 psutil 直接结束进程（不创建子进程）
    try:
        import psutil
        p = psutil.Process(target)
        for ch in p.children(recursive=True):
            try:
                ch.kill()
            except Exception:
                pass
        p.kill()
        p.wait(timeout=8)
        return {"ok": True, "pid": target, "msg": "已停止 PID %d" % target}
    except Exception as e:
        return {"ok": False, "pid": target, "msg": "停止失败: %s / %s" % (err, e)}


def switch_model(mid, gpu_mode="both", ctx_key=None, vision=None, engine=None, draft_n_max=None):
    """停止全部实例 → 等端口释放 → 启动目标模型。"""
    c = next((x for x in CATALOG if x["id"] == mid), None)
    if not c:
        return {"ok": False, "error": "未知模型 id: %s" % mid}
    if gpu_mode not in GPU_MODES:
        return {"ok": False, "error": "无效显卡选择: %s" % gpu_mode}
    if mag_state(force=True).get("active"):
        r = mag_stop_active()
        if not r.get("ok"):
            return {"ok": False, "error": "停止 Magnitude 模型失败：%s" % r.get("error")}
    procs = get_procs()
    if procs:
        for p in procs:
            r = stop_model(p["pid"])
            if not r.get("ok"):
                return {"ok": False, "error": "停止旧实例失败：%s" % (r.get("error") or r.get("msg"))}
        t0 = time.time()
        while time.time() - t0 < 20:
            if not get_procs() and not port_busy(c["port"]) and not mag_state(force=True).get("active"):
                break
            time.sleep(0.4)
        time.sleep(0.5)
    res = start_model(mid, gpu_mode, ctx_key, vision, engine, draft_n_max)
    if res.get("ok"):
        res["msg"] = "已切换到 %s。%s" % (c["name"], res.get("msg", ""))
    return res


def load_stage(mid, alias, age):
    """按启动日志最后命中的阶段标记给出加载进度（llama-server 无百分比输出）。"""
    name = mid or ""
    if not name:
        c = next((x for x in CATALOG if x["alias"] == alias), None)
        name = c["id"] if c else ""
    txt = tail_log(name, 20000) if name else ""
    if not txt.startswith("(") :
        cut = txt.rfind("=== START")
        seg = txt[cut:] if cut >= 0 else txt
        best = -1
        for i, (_, marks) in enumerate(STAGES):
            if any(m in seg for m in marks):
                best = max(best, i)
        if best >= 0:
            return {"label": STAGES[best][0], "step": best}
    return {"label": "启动进程" if age < 12 else "等待日志", "step": 0}


BACKEND_LOG = LOGDIR / "backend.log"


def _file_tail(p, limit):
    try:
        with open(p, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - limit))
            return f.read().decode("utf-8", "replace")
    except Exception as e:
        return "(读取日志失败: %s)" % e


def tail_log(mid, limit=12000):
    if not mid:
        # 没有运行中的模型实例时，展示工作台后端自身的启动日志
        if not BACKEND_LOG.exists():
            return "(暂无日志)"
        return _file_tail(BACKEND_LOG, limit)
    if not re.fullmatch(r"[a-z0-9\-]+", mid or ""):
        return ""
    cat = next((x for x in CATALOG if x["id"] == mid), None)
    if cat and 'strata' in (cat.get('engines') or []):
        record = PENDING.get(cat['port']) or LAST_FAIL.get(mid) or {}
        if record.get('engine') == 'strata':
            return _file_tail(LOGDIR / 'strata-engine.log', limit)
    if cat and cat.get("magnitude_id"):
        act = mag_state().get("active") or {}
        if cat["magnitude_id"] == act.get("id") or (cat.get("engines") or []) == ["magnitude"]:
            return _mag_log_text(limit)
    p = LOGDIR / ("%s.log" % mid)
    if not p.exists():
        return "(暂无日志)"
    return _file_tail(p, limit)


# ---------------------------------------------------------------------------
# 引擎管理：Strata / Magnitude 状态探测、一键安装、一键更新、环境自配
# ---------------------------------------------------------------------------
ENGINE_FEED = {
    "strata": "https://github.com/Niko1221/Strata/releases/latest/download/install.ps1",
    "magnitude": "https://magnitude.dev/install.ps1",
}
ENGINE_DIR = LOGDIR / "engines"
ENGINE_JOBS = {}
ENGINE_CACHE = {}
ENGINE_LOCK = threading.Lock()


def _fmt_bytes(n):
    if not n:
        return "0 B"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return "%.1f %s" % (n, unit)
        n /= 1024.0
    return "%.1f TiB" % n


def _run_readonly(cmd, timeout=30):
    """只读探测命令，无弹窗。"""
    kw = {"capture_output": True, "text": True, "encoding": "utf-8",
          "errors": "replace", "stdin": subprocess.DEVNULL}
    if os.name == "nt":
        kw["creationflags"] = NO_WINDOW
    try:
        r = subprocess.run(cmd, timeout=timeout, **kw)
        return r.returncode, ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
    except Exception as e:
        return -1, str(e)


STRATA_FEED_URL = "https://github.com/Niko1221/Strata/releases/latest/download/"


def _strata_local_feed(force=False):
    """Strata 自带下载器偶发对 GitHub 资源跳转返回 404；先用标准 HTTP 取带签名的官方 feed，再交给 Strata 验签使用。"""
    folder = ENGINE_DIR / "strata-feed"
    feed, sig = folder / "strata-feed.json", folder / "strata-feed.json.sig"
    if not force and feed.exists() and sig.exists() and time.time() - feed.stat().st_mtime < 300:
        return folder
    try:
        folder.mkdir(parents=True, exist_ok=True)
        blobs = {}
        for name in ("strata-feed.json", "strata-feed.json.sig"):
            req = urllib.request.Request(STRATA_FEED_URL + name, headers={"User-Agent": "workbuddy-wb"})
            with urllib.request.urlopen(req, timeout=20) as r:
                data = r.read()
            if not data:
                return None
            blobs[name] = data
        for name, data in blobs.items():
            (folder / name).write_bytes(data)
        return folder
    except Exception:
        return feed.exists() and sig.exists() and folder or None


def _strata_cmd_shell(args, timeout=30, with_feed=False):
    # 传整条命令行字符串，避免 subprocess 对参数列表二次转义导致 cmd 找不到 strata.cmd
    if with_feed:
        # 本地目录只有清单和签名，安装包的相对 URL 必须由远程源解析。
        feed = STRATA_FEED_URL + 'strata-feed.json'
        if args.split() == ['update', '--check']:
            feed = _strata_local_feed() or feed
        args = '%s --feed "%s"' % (args, feed)
    return 'cmd.exe /d /s /c ""%s" %s"' % (STRATA_CMD, args)


def _strata_version():
    term = ""
    vf = STRATA_LOCAL / "terminal" / "current" / "VERSION"
    if vf.exists():
        term = vf.read_text(encoding="utf-8", errors="replace").strip()
    ctrl = ""
    if STRATA_CMD.exists():
        _, txt = _run_readonly(_strata_cmd_shell("--version"), timeout=25)
        m = re.search(r"\(build\s+([0-9][0-9A-Za-z.\-]+)", txt)
        if m:
            term = m.group(1)
        m = re.search(r"strata\s+([0-9][0-9A-Za-z.\-]+)", txt)
        if m:
            ctrl = m.group(1)
    return term, ctrl


def _magnitude_version():
    if not MAG_CMD.exists():
        return ""
    _, txt = _run_readonly([str(MAG_CMD), "--version"], timeout=20)
    m = re.search(r"(\d+\.\d+\.\d+)", txt)
    return m.group(1) if m else txt.strip()[:40]


def _llamacpp_latest():
    """查询 llama.cpp 官方 releases，取最新 CUDA 12.4 Windows x64 构建。"""
    url = "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=30"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "llama-workbench/1.2"})
        with urllib.request.urlopen(req, timeout=25) as r:
            rels = json.loads(r.read().decode("utf-8", "replace"))
        for rel in rels:
            m = re.fullmatch(r"b(\d+)", str(rel.get("tag_name") or ""))
            if not m:
                continue
            num = m.group(1)
            assets = {a["name"]: a for a in (rel.get("assets") or [])}
            main = assets.get("llama-b%s-bin-win-cuda-12.4-x64.zip" % num)
            if not main:
                continue
            cudart = assets.get("cudart-llama-bin-win-cuda-12.4-x64.zip")
            return {"ok": True, "build": "b" + num, "num": int(num),
                    "url": main["browser_download_url"], "size": int(main.get("size") or 0),
                    "cudart_url": cudart["browser_download_url"] if cudart else "",
                    "text": "官方最新构建 b%s" % num}
        return {"ok": False, "build": "", "num": 0, "text": "未找到 CUDA 12.4 Windows x64 官方构建"}
    except Exception as e:
        return {"ok": False, "build": "", "num": 0, "text": "版本源查询失败: %s" % e}


def _download_asset(url, dest, engine, op, label):
    ENGINE_DIR.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "llama-workbench/1.2"})
    _job_log(engine, op, "下载 %s: %s" % (label, url))
    with urllib.request.urlopen(req, timeout=90) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got, last = 0, 0
        while True:
            buf = r.read(1024 * 1024)
            if not buf:
                break
            f.write(buf)
            got += len(buf)
            ENGINE_JOBS[engine].update(phase='下载'+label+' · %.1f MiB' % (got/1048576),
                                       percent=min(100,got*100//total) if total else None)
            if total and got - last >= max(total // 10, 64 * 1024 * 1024):
                last = got
                _job_log(engine, op, "  %s %.0f%%（%.1f / %.1f MiB）" %
                         (label, got * 100.0 / total, got / 1048576, total / 1048576))
    return got


def _update_llamacpp(engine, op):
    """下载官方最新 cu124 构建到独立目录，不中断当前实例；pick_runtime 自动选最高版本。"""
    global RUNTIME, EXE
    info = _llamacpp_latest()
    if not info["ok"]:
        raise RuntimeError(info["text"])
    num, build = info["num"], info["build"]
    m = re.search(r"llama-b(\d+)", RUNTIME.name)
    cur = int(m.group(1)) if m else 0
    dst = ROOT / ("llama-b%d-cu124" % num)
    if cur >= num and (dst / "llama-server.exe").exists():
        _job_log(engine, op, "当前已是最新版本 %s" % build)
        return
    if os.environ.get("WB_RUNTIME", "").strip():
        raise RuntimeError("WB_RUNTIME 环境变量覆盖中，请先移除后再更新")
    if not (dst / "llama-server.exe").exists():
        tmp = ROOT / ("llama-b%d-cu124.incomplete" % num)
        tmp.mkdir(parents=True, exist_ok=True)
        (tmp / ".incomplete").write_text("downloading", encoding="utf-8")
        zpath = ENGINE_DIR / ("llama-b%d-bin-win-cuda-12.4-x64.zip" % num)
        try:
            got = _download_asset(info["url"], zpath, engine, op, "引擎主包")
            if got < 10 * 1024 * 1024:
                raise RuntimeError("下载文件异常（%d 字节）" % got)
            ENGINE_JOBS[engine].update(phase='解压引擎',percent=None)
            _job_log(engine, op, "解压到 %s" % tmp)
            with zipfile.ZipFile(zpath) as z:
                for zi in z.infolist():
                    if zi.is_dir():
                        continue
                    name = Path(zi.filename).name
                    if not name:
                        continue
                    with z.open(zi) as src, (tmp / name).open("wb") as out:
                        shutil.copyfileobj(src, out)
        finally:
            try:
                zpath.unlink()
            except OSError:
                pass
        cudart_dlls = ("cublas64_12.dll", "cublasLt64_12.dll", "cudart64_12.dll")
        missing = [x for x in cudart_dlls if not (tmp / x).exists()]
        for dll in missing:
            src = RUNTIME / dll
            if src.exists():
                shutil.copy2(src, tmp / dll)
        missing = [x for x in cudart_dlls if not (tmp / x).exists()]
        if missing and info["cudart_url"]:
            cz = ENGINE_DIR / "cudart-llama-bin-win-cuda-12.4-x64.zip"
            try:
                _download_asset(info["cudart_url"], cz, engine, op, "CUDA 运行库")
                with zipfile.ZipFile(cz) as z:
                    for zi in z.infolist():
                        name = Path(zi.filename).name
                        if name in cudart_dlls:
                            with z.open(zi) as src, (tmp / name).open("wb") as out:
                                shutil.copyfileobj(src, out)
            finally:
                try:
                    cz.unlink()
                except OSError:
                    pass
        missing = [x for x in cudart_dlls if not (tmp / x).exists()]
        if missing:
            raise RuntimeError("CUDA 运行库缺失: %s（主包与 cudart 包都没有）" % ", ".join(missing))
        if not (tmp / "llama-server.exe").exists():
            raise RuntimeError("解压后未找到 llama-server.exe")
        (tmp / ".incomplete").unlink(missing_ok=True)
        if dst.exists():
            dst.rename(ROOT / ("llama-b%d-cu124.old-%d" % (num, int(time.time()))))
        tmp.rename(dst)
        _job_log(engine, op, "新引擎就绪: %s" % dst)
    else:
        missing = [x for x in ("cublas64_12.dll", "cublasLt64_12.dll", "cudart64_12.dll") if not (dst / x).exists()]
        if missing:
            raise RuntimeError("已存在版本 %s 缺少 CUDA 运行库: %s" % (dst, ", ".join(missing)))
        _job_log(engine, op, "目标版本已存在: %s" % dst)
    ENGINE_JOBS[engine].update(phase='切换运行时',percent=None)
    engine_versions.activate_llama(sys.modules[__name__],dst)
    _VER.update(ts=0, v="")
    ENGINE_CACHE.pop("inventory", None)
    ENGINE_CACHE.pop("check:llamacpp", None)
    _job_log(engine, op, "已切换运行时到 %s（下次启动模型生效，当前运行实例不受影响）" % dst)


def _cached_check(engine, force=False, ttl=180):
    """读取官方最新版本信息；失败结果短缓存，避免网络异常时反复阻塞。"""
    key = "check:" + engine
    hit = ENGINE_CACHE.get(key)
    if not force and hit and time.time() - hit[0] < ttl:
        return hit[1]
    if engine == "llamacpp":
        res = _llamacpp_latest()
    elif engine == "strata":
        if not STRATA_CMD.exists():
            res = {"ok": False, "latest": "", "text": "未安装"}
        else:
            if force:
                _strata_local_feed(force=True)
            rc, txt = _run_readonly(_strata_cmd_shell("update --check", with_feed=True), timeout=75)
            ctrl_line = next((ln.strip() for ln in txt.splitlines() if "Control" in ln), "")
            m = re.search(r"(?:Control\s+\S+:\s*)?available\s+\((\d+\.\d+\.\d+)\)", ctrl_line or txt)
            latest = m.group(1) if m else ""
            ok = (rc == 0 and "could not" not in txt.lower() and "URLError" not in txt)
            if ok and latest:
                summary = "发现新版本：" + latest + "，可点击已装版本旁的「更新」"
            elif ok and "current" in ctrl_line:
                latest = _strata_version()[0]
                summary = "已是最新版本"
            else:
                summary = ctrl_line or (txt.splitlines()[-1][:220] if txt else "")
            res = {"ok": ok, "latest": latest, "text": summary[:220]}
    else:
        if not MAG_CMD.exists():
            res = {"ok": False, "latest": "", "text": "未安装"}
        else:
            rc, txt = _run_readonly([str(MAG_CMD), "update", "check"], timeout=75)
            ok = rc == 0
            m = re.search(r"(\d+\.\d+\.\d+)\s+is available", txt)
            latest = m.group(1) if m else ""
            if ok and not latest and "up to date" in txt.lower():
                latest = _magnitude_version()
                summary = "已是最新版本"
            else:
                summary = txt.splitlines()[-1][:220] if txt else ""
            res = {"ok": ok, "latest": latest, "text": summary}
    ENGINE_CACHE[key] = (time.time(), res)
    return res


def _magnitude_config():
    p = MAG_LOCAL / "config.json"
    if not p.exists():
        return None, None
    try:
        return p, json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return p, None


def ensure_engine_env(engine):
    """安装/更新后按本机路径补齐环境配置（不复制本机密钥、不下载模型）。"""
    global STRATA_CMD, MAG_CMD, MAG_HUB
    if engine == "strata":
        STRATA_CMD = default_strata_cmd()
        if not STRATA_CMD.exists():
            return False, "未找到 strata.cmd: %s" % STRATA_CMD
        if not STRATA_TEMPLATE.exists():
            return False, "未找到内置 Strata 模板: %s" % STRATA_TEMPLATE
        return True, "Strata 环境就绪：%s" % STRATA_CMD
    if engine == "magnitude":
        MAG_CMD = default_mag_cmd()
        MAG_HUB = Path(os.environ.get("WB_MAG_HUB", str(MAG_LOCAL / "models" / "hub")))
        if not MAG_CMD.exists():
            return False, "未找到 magnitude.exe: %s" % MAG_CMD
        p, d = _magnitude_config()
        if d is None:
            d = {
                "network": {"enabled": True, "bind": LAN_IP,
                            "apiKey": secrets.token_hex(16), "requireApiKey": True,
                            "allowedHosts": []},
                "models": {"locations": {"huggingface": False},
                           "paths": [str(MODELS)], "added": {}, "hidden": {},
                           "drafters": {}, "contexts": {}},
                "defaultChatMode": "full", "chatModelDefaults": {},
                "onboarding": "Completed",
            }
            p = MAG_LOCAL / "config.json"
        else:
            paths = ((d.get("models") or {}).get("paths") or [])
            if str(MODELS) not in paths:
                d.setdefault("models", {})["paths"] = list(paths) + [str(MODELS)]
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            return False, "写入 Magnitude 配置失败: %s" % e
        return True, "Magnitude 环境就绪：%s（模型目录 %s）" % (MAG_CMD, MODELS)
    return False, "未知引擎"


def _strata_status():
    cmd = default_strata_cmd()
    installed = cmd.exists()
    term, ctrl = _strata_version() if installed else ("", "")
    vision_exe = _find_strata_vision_exe()
    chk = _cached_check("strata") if installed else {"ok": False, "latest": "", "text": ""}
    ultra = MODELS / "strata" / "models" / "qwen4-35b-a3b" / "main" / "ultra" / "Ultra.gguf"
    shape_upgrade=engine_versions.shape_upgrade(STRATA_LOCAL)
    expert = _strata_expert_profile(ultra.with_name('profile.bin'), term)
    model_ready = ultra.is_file() and expert is not None
    tmpl_ok = STRATA_TEMPLATE.exists()
    hints = []
    if not installed:
        hints.append("未安装，点「一键安装」自动下载并配置")
    else:
        if not tmpl_ok:
            hints.append("缺少内置 profile 模板")
        if not ultra.is_file():
            hints.append("缺少 Strata Ultra 模型（需另行放到 %s）" % MODELS)
        elif not expert:
            hints.append('缺少模型 profile.bin 和 Control 中的 Qwen4 专家校准表')
        if not vision_exe:
            hints.append("未检测到视觉组件（strata launch / update 获取）")
    return {
        "installed": installed, "version": term, "version_extra": ctrl,
        "shape_upgrade": shape_upgrade.name.split('-')[0] if shape_upgrade else "",
        "latest": chk.get("latest") or "", "check_ok": chk.get("ok", False),
        "check_text": chk.get("text") or "", "path": str(STRATA_LOCAL),
        "cmd": str(cmd),
        "template_ok": tmpl_ok, "template": str(STRATA_TEMPLATE),
        "model_ready": model_ready, "vision_exe": str(vision_exe or ""),
        "env_ready": bool(installed and tmpl_ok),
        "ready": bool(installed and tmpl_ok and model_ready),
        "hints": hints,
    }


def _magnitude_status():
    cmd = default_mag_cmd()
    installed = cmd.exists()
    ver = _magnitude_version() if installed else ""
    runtime_roots = engine_storage.magnitude_roots(MAG_LOCAL, ver, cmd) if installed else []
    chk = _cached_check("magnitude") if installed else {"ok": False, "latest": "", "text": ""}
    p, d = _magnitude_config()
    paths = ((d or {}).get("models") or {}).get("paths") or []
    cfg_ok = bool(d is not None and str(MODELS) in paths)
    hints = []
    if not installed:
        hints.append("未安装，点「一键安装」自动下载并配置")
    else:
        if d is None:
            hints.append("缺少 config.json，点「一键更新」可重建")
        elif not cfg_ok:
            hints.append("config.json 未包含模型目录 %s" % MODELS)
    return {
        "installed": installed, "version": ver, "version_extra": "",
        "latest": chk.get("latest") or "", "check_ok": chk.get("ok", False),
        "check_text": chk.get("text") or "", "path": str(MAG_LOCAL),
        "cmd": str(cmd),
        "config_ok": cfg_ok, "config": str(p or (MAG_LOCAL / "config.json")),
        "model_ready": bool(list(MAG_HUB.glob("*.gguf")) or MAG_HUB.is_dir()),
        "size_note": '仅 CLI，当前版推理组件尚未就绪' if installed and len(runtime_roots) == 1 else '',
        "service_up": bool(mag_service_up()),
        "env_ready": bool(installed and cfg_ok),
        "ready": installed,
        "hints": hints,
    }


from concurrent.futures import ThreadPoolExecutor, TimeoutError as _FutureTimeout
import atexit
_DIR_EXEC = ThreadPoolExecutor(max_workers=4)
atexit.register(lambda: _DIR_EXEC.shutdown(wait=False, cancel_futures=True))


def _logical_drives():
    if os.name == "nt":
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        return ["%s:\\" % chr(65 + i) for i in range(26) if mask & (1 << i)]
    return ["/"]


def dir_browse(raw):
    """目录选择器：列出盘符或指定目录下的子目录（只读，带超时防止网络盘卡死）。"""
    s = str(raw or "").strip().strip('"').strip("'")
    drives = _logical_drives()
    if not s or s.lower() == "root":
        return {"ok": True, "root": True, "path": "", "parent": None,
                "drives": drives, "dirs": [], "files": 0}
    if not Path(s).is_absolute():
        return {"ok": False, "error": "请填写绝对路径"}

    def _scan():
        q = Path(s)
        if not q.is_dir():
            return None
        try:
            q = q.resolve()
        except Exception:
            pass
        dirs, files = [], 0
        with os.scandir(q) as it:
            for x in it:
                try:
                    if x.is_dir(follow_symlinks=False):
                        dirs.append({"name": x.name, "path": str(Path(x.path))})
                    elif x.is_file(follow_symlinks=False):
                        files += 1
                except OSError:
                    pass
        dirs.sort(key=lambda x: x["name"].lower())
        parent = str(q.parent) if q.parent != q else None
        return str(q), parent, dirs, files

    try:
        res = _DIR_EXEC.submit(_scan).result(timeout=4.0)
    except _FutureTimeout:
        return {"ok": False, "error": "目录读取超时（可能未连接网络盘）: %s" % s}
    except Exception as e:
        return {"ok": False, "error": "无法读取目录: %s" % e}
    if res is None:
        return {"ok": False, "error": "目录不可访问: %s" % s}
    path, parent, dirs, files = res
    return {"ok": True, "root": False, "path": path, "parent": parent,
            "drives": drives, "dirs": dirs, "files": files}


def models_dir_status():
    root = str(MODELS)
    exists = MODELS.is_dir()
    found = [c["file"] for c in CATALOG if (MODELS / c["file"]).exists()] if exists else []
    ultra = MODELS / "strata" / "models" / "qwen4-35b-a3b" / "main" / "ultra" / "Ultra.gguf"
    return {
        "path": root, "exists": exists,
        "env_override": bool(os.environ.get("WB_MODELS", "").strip()),
        "catalog_ready": len(found), "catalog_total": len(CATALOG),
        "strata_ultra": ultra.exists(),
        "writable": bool(os.access(root, os.W_OK)) if exists else False,
    }


def save_models_dir(raw):
    """在关于页设置模型库根目录，持久化到 workbench/config.json 并同步 Magnitude 配置。"""
    global MODELS
    s = str(raw or "").strip().strip('"').strip("'")
    if not s:
        return {"ok": False, "error": "路径不能为空"}
    p = Path(s)
    if not p.is_absolute():
        return {"ok": False, "error": "请填写绝对路径（请选择模型库文件夹）"}
    if os.name == "nt":
        drive = os.path.splitdrive(str(p))[0]
        if drive:
            mask = ctypes.windll.kernel32.GetLogicalDrives()
            idx = ord(drive[0].upper()) - ord("A")
            if idx < 0 or idx > 25 or not (mask & (1 << idx)):
                return {"ok": False, "error": "盘符不存在: %s" % drive}
    if not p.exists():
        return {"ok": False, "error": "目录不存在: %s" % p}
    if not p.is_dir():
        return {"ok": False, "error": "不是文件夹: %s" % p}
    if p == p.parent:
        return dict(ok=False, error='请选择模型文件夹，避免扫描整个磁盘')
    _MODELS_LOCK.acquire()
    try:
        return _save_models_dir_locked(p)
    finally:
        _MODELS_LOCK.release()


def _save_models_dir_locked(p):
    global MODELS
    try:
        rows = model_library.scan(p, _profiles(), (WORKBENCH_PORT, MAG_PORT))
        d = {}
        if CONFIG_FILE.exists():
            d = json.loads(CONFIG_FILE.read_text(encoding="utf-8")) or {}
        d["models_dir"] = str(p)
        CONFIG_FILE.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        return {"ok": False, "error": "保存配置失败: %s" % e}
    MODELS = p
    CATALOG[:] = rows
    synced = ""
    cfgp, cfg = _magnitude_config()
    if cfg is not None:
        paths = ((cfg.get("models") or {}).get("paths") or [])
        if str(p) not in paths:
            cfg.setdefault("models", {})["paths"] = list(paths) + [str(p)]
            try:
                cfgp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
                synced = " · 已同步 Magnitude"
            except Exception:
                pass
    return {"ok": True, "models_dir": str(p), "models": catalog(),
            "msg": "模型库路径已保存%s，立即生效" % synced}


def _llamacpp_status():
    installed = EXE.exists()
    m = re.search(r"llama-b(\d+)", RUNTIME.name)
    build = ("b" + m.group(1)) if m else ""
    chk = _cached_check("llamacpp") if installed else {"ok": False, "build": "", "text": ""}
    return {
        "installed": installed,
        "version": build or (runtime_version() if installed else ""),
        "version_extra": runtime_version() if installed else "",
        "latest": chk.get("build") or "", "check_ok": chk.get("ok", False),
        "check_text": chk.get("text") or "",
        "path": str(RUNTIME), "cmd": str(EXE),
        "template_ok": True, "config_ok": installed, "model_ready": False,
        "env_ready": installed, "ready": installed,
        "gpu_modes": list(GPU_MODES.keys()), "models": sum(not c.get("dspine") for c in CATALOG),
        "runtime_override": bool(os.environ.get("WB_RUNTIME", "").strip()),
        "hints": [] if installed else ["llama-server.exe 缺失，请重新解压部署包"],
    }


def _dspine_status():
    installed = DSPINE_EXE.is_file()
    version, ready = "", False
    if installed:
        stamp = (DSPINE_EXE, DSPINE_EXE.stat().st_mtime_ns)
        if getattr(_dspine_status, "stamp", None) != stamp:
            code, info = _run_readonly([str(DSPINE_EXE), "--version"], timeout=8)
            if code == 0 and info:
                _dspine_status.version = info.splitlines()[0].replace("version: ", "")
                _dspine_status.stamp = stamp
        if getattr(_dspine_status, "stamp", None) == stamp:
            version, ready = _dspine_status.version, True
    models = [c for c in CATALOG if c.get("dspine")]
    draft = (MODELS / DSPINE_DRAFT).is_file()
    commit = re.search(r"commit ([a-f0-9]{7,40})", version)
    return {"installed": installed, "version": version, "env_ready": ready,
            "latest": DSPINE_LATEST, "commit": commit.group(1) if commit else "",
            "rollback": bool(DSPINE_PREVIOUS and DSPINE_PREVIOUS.is_file()),
            "path": str(DSPINE_EXE.parent), "draft_ready": draft,

            "models": sum((MODELS / c["file"]).is_file() for c in models),
            "total": len(models)}


def engines_status():
    data = {
        "ok": True,
        "models_dir": models_dir_status(),
        "llamacpp": _llamacpp_status(),
        "dspine": _dspine_status(),
        "strata": _strata_status(),
        "magnitude": _magnitude_status(),
        "jobs": {k: {kk: vv for kk, vv in v.copy().items() if kk != "lines"}
                 for k, v in ENGINE_JOBS.copy().items()},
    }

    versions = {k:data[k]['version'] for k in engine_storage.ENGINES}
    key = (str(MODELS),tuple((data[k]['path'],v) for k,v in versions.items()))
    hit = ENGINE_CACHE.get('inventory')
    if not hit or hit[1] != key or time.monotonic()-hit[0] >= 120:
        _, reports = engine_storage.inventory(sys.modules[__name__], versions)
        ENGINE_CACHE['inventory'] = (time.monotonic(), key, reports)
    else:
        reports = hit[2]
    return _attach_storage(data,reports,versions)


def engine_card(key):
    readers = {'llamacpp':_llamacpp_status, 'dspine':_dspine_status,
               'strata':_strata_status, 'magnitude':_magnitude_status}
    if key not in readers:
        return dict(ok=False,error='未知引擎')
    card = readers[key]()
    versions = {key:card['version']}
    _, reports = engine_storage.inventory(sys.modules[__name__],versions,only=key)
    ENGINE_CACHE.pop('inventory',None)
    return _attach_storage({'ok':True,key:card},reports,versions)


def _attach_storage(data,reports,versions):
    for k, report in reports.items():
        target = engine_versions.target(sys.modules[__name__], k, versions[k])
        data[k].update(rollback=bool(target),rollback_target=target,
                       rollback_reason='环境变量已指定版本' if data[k].get('runtime_override') else '没有可用的上一版')
        if k=='strata' and data[k].get('vision_exe'):
            data[k]['engine_version']=Path(data[k]['vision_exe']).parent.name.split('-')[0]
        data[k].update(storage=report, size_bytes=report['total_bytes'], size=report['total'])
    return data


def _job_log(engine, op, line):
    line = str(line).rstrip("\r\n")
    if not line:
        return
    ts = datetime.now().strftime("%H:%M:%S")
    try:
        ENGINE_DIR.mkdir(parents=True, exist_ok=True)
        with open(ENGINE_DIR / ("%s-%s.log" % (engine, op)), "a",
                  encoding="utf-8", errors="replace") as f:
            f.write("[%s] %s\n" % (ts, line))
    except Exception:
        pass
    job = ENGINE_JOBS.get(engine)
    if job:
        if op=='update' and engine!='llamacpp':
            pct=re.search(r'(?<![\d.])(100|\d{1,2})(?:\.\d+)?\s*%',line)
            if pct:
                job['percent']=int(pct[1])
            elif re.search(r'\b(download|install|extract|verify|applied|building)\w*\b',line,re.I):
                job['percent']=None
        job["lines"].append("[%s] %s" % (ts, line))
        if len(job["lines"]) > 300:
            del job["lines"][:-300]


def _stream_cmd(cmd, cwd, engine, op, timeout=1800):
    """执行安装/更新命令，实时收集输出到日志与任务状态。"""
    if os.name == "nt":
        creationflags = NO_WINDOW | 0x00000200  # CREATE_NEW_PROCESS_GROUP
    else:
        creationflags = 0
    p = subprocess.Popen(
        cmd, cwd=str(cwd), stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
        creationflags=creationflags,
    )

    def _reader():
        try:
            for line in p.stdout:
                _job_log(engine, op, line)
        except Exception:
            pass

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    try:
        rc = p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        _job_log(engine, op, "超时（%d 秒），已终止安装进程" % timeout)
        rc = -9
    t.join(timeout=3)
    return rc


def _download_installer(engine):
    import hashlib
    import urllib.request
    url = ENGINE_FEED[engine]
    ENGINE_DIR.mkdir(parents=True, exist_ok=True)
    dest = ENGINE_DIR / ("install-%s.ps1" % engine)
    _job_log(engine, "install", "下载官方安装脚本: %s" % url)
    req = urllib.request.Request(url, headers={"User-Agent": "llama-workbench/1.1"})
    with urllib.request.urlopen(req, timeout=90) as r:
        data = r.read()
    if not data or len(data) < 200:
        raise RuntimeError("安装脚本内容异常（%d 字节）" % len(data))
    dest.write_bytes(data)
    _job_log(engine, "install", "已保存 %s（%d 字节，SHA-256 %s）" %
             (dest, len(data), hashlib.sha256(data).hexdigest()))
    return dest


def _activate_dspine(path):
    global DSPINE_EXE, DSPINE_PREVIOUS
    def label(exe):
        return "base" if exe.parent == DSPINE_STATE.parent else exe.parent.name
    if not path or not path.is_file() or _run_readonly([str(path), "--version"])[0]:
        raise RuntimeError("目标版本不可用")
    with LOCK:
        tmp = DSPINE_STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(active=label(path), previous=label(DSPINE_EXE))), encoding="utf8")
        tmp.replace(DSPINE_STATE)
        DSPINE_PREVIOUS, DSPINE_EXE = DSPINE_EXE, path


def _dspine_job(job, op):
    global DSPINE_LATEST
    import tempfile
    def phase(msg):
        job.update(phase=msg,percent=None)
        _job_log("dspine", op, msg)
    if op == "rollback":
        _activate_dspine(DSPINE_PREVIOUS)
        phase("已切换到上一版本，下次启动生效")
        return
    phase("检查 dspine 分支")
    code, out = _run_readonly(["git", "ls-remote", DSPINE_REPO, "refs/heads/dspine"], 45)
    match = re.search(r"^([0-9a-f]{40})\s+refs/heads/dspine$", out, re.M)
    if code or not match:
        raise RuntimeError("无法读取 GitHub 分支，请稍后重试")
    checked, DSPINE_LATEST = DSPINE_LATEST, match.group(1)
    sha = DSPINE_LATEST
    current = _dspine_status()["commit"]
    if current and sha.startswith(current):
        phase("已是最新版本 " + current)
        return
    if op == "check":
        phase("可用提交 " + sha)
        return
    if checked != sha:
        raise RuntimeError("分支已变动，请核对最新提交后再次更新")
    if get_procs() or mag_state(force=True).get("active"):
        raise RuntimeError("请先停止模型，再进行编译验证")
    stage = Path(tempfile.mkdtemp(prefix="dspine-", dir=ROOT / "logs"))
    phase("获取源码 " + sha)
    if _stream_cmd(["git", "clone", "--depth", "1", "-b", "dspine", DSPINE_REPO, "src"],
                   stage, "dspine", op):
        raise RuntimeError("源码下载失败")
    src = stage / "src"
    rc, actual = _run_readonly(["git", "-c", "safe.directory="+src.as_posix(),
                                "-C", str(src), "rev-parse", "HEAD"])
    if rc or actual != sha:
        raise RuntimeError("提交不一致，未编译")
    phase("编译 CUDA 运行时")
    if _stream_cmd(["cmd.exe", "/d", "/c", str(HERE / "build-dspine.cmd")],
                   stage, "dspine", op, 3600):
        raise RuntimeError("编译失败，原版本保持不变")
    candidate = stage / "build" / "bin" / "llama-server.exe"
    code, ver = _run_readonly([str(candidate), "--version"])
    if code or sha[:7] not in ver:
        raise RuntimeError("二进制版本校验失败")
    phase("比较当前版和候选版的编程速度")
    if _stream_cmd([sys.executable, str(HERE / "bench_dspine.py"), "--validate", str(candidate)],
                   HERE, "dspine", op, 1800):
        raise RuntimeError("测速或稳定性未通过，保留当前版本")
    dst = DSPINE_STATE.parent / sha
    if not dst.exists():
        ready = stage / "ready"
        ready.mkdir()
        for f in [candidate, *candidate.parent.glob("*.dll")]:
            shutil.copy2(f, ready)
        ready.rename(dst)
    _activate_dspine(dst / candidate.name)
    phase("验证通过，已切换到 " + sha[:7])


def _engine_worker(engine, op):
    job = ENGINE_JOBS.get(engine)
    if not job:
        return
    job["state"] = "running"
    try:
        if op == 'rollback':
            engine_versions.rollback(sys.modules[__name__],engine,job)
            ENGINE_CACHE.pop('inventory',None)
            ENGINE_CACHE.pop('check:'+engine,None)
        elif engine == "dspine":
            _dspine_job(job, op)
        elif op == "install":
            ps1 = _download_installer(engine)
            job["phase"] = "执行官方安装脚本"
            _job_log(engine, op, "开始安装 %s（可能需要数分钟）" % engine)
            script_cmd = ("& ([scriptblock]::Create((Get-Content -Raw -Encoding UTF8 '%s'))) " %
                          str(ps1).replace("'", "''"))
            rc = _stream_cmd(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                              "-Command", script_cmd], ENGINE_DIR, engine, op, timeout=1800)
            if rc != 0:
                raise RuntimeError("官方安装脚本退出码 %s，详见日志" % rc)
            job["phase"] = "配置环境"
            ok, msg = ensure_engine_env(engine)
            if not ok:
                raise RuntimeError(msg)
            _job_log(engine, op, msg)
        elif op == "update":
            if engine == "llamacpp":
                job["phase"] = "更新 llama.cpp 引擎"
                _update_llamacpp(engine, op)
            else:
                if engine == "strata":
                    if not default_strata_cmd().exists():
                        raise RuntimeError("Strata 未安装，请先点「一键安装」")
                    newer=engine_versions.shape_upgrade(STRATA_LOCAL)
                    if newer:
                        job['phase']='切换 Q4 Lite 推理组件'
                        engine_versions.switch_shape(sys.modules[__name__],newer.name,'update')
                    cmd = _strata_cmd_shell("update --yes --stop-model --start-again", with_feed=True)
                    job["phase"] = "更新 Strata 引擎"
                    _job_log(engine, op, "官方更新源: " + STRATA_FEED_URL + "strata-feed.json")
                    rc = _stream_cmd(cmd, STRATA_LOCAL, engine, op, timeout=1800)
                    ENGINE_CACHE.pop("inventory", None)
                    ENGINE_CACHE.pop("check:strata", None)
                    if rc != 0:
                        detail = next((line[11:] for line in reversed(job['lines'])
                                       if any(x in line.lower() for x in ('not changed:', 'not downloaded:', 'interrupted', 'could not read', 'failed:', 'error:'))), '')
                        raise RuntimeError('Strata 更新失败（退出码 %s）%s' % (rc, (' · ' + detail[:180]) if detail else '，请查看更新日志'))
                else:
                    if not default_mag_cmd().exists():
                        raise RuntimeError("Magnitude 未安装，请先点「一键安装」")
                    job['phase']='保存回退版本'
                    engine_versions.backup_mag(sys.modules[__name__])
                    cmd = [str(installed_mag_cmd()), "update", "install"]
                    job["phase"] = "更新 Magnitude"
                    rc = _stream_cmd(cmd, MAG_LOCAL, engine, op, timeout=1800)
                if rc != 0:
                    raise RuntimeError("更新命令退出码 %s，详见日志" % rc)
                if engine=='magnitude' and default_mag_cmd()!=installed_mag_cmd():
                    engine_versions.pointer(HERE/'magnitude-active.json','')
                job.update(phase='配置环境',percent=None)
                ok, msg = ensure_engine_env(engine)
                if not ok:
                    raise RuntimeError(msg)
                _job_log(engine, op, msg)
            ENGINE_CACHE.pop("inventory", None)
            ENGINE_CACHE.pop("check:" + engine, None)
        elif op == "check":
            job["phase"] = "检查新版本"
            if engine == "llamacpp":
                _VER.update(ts=0, v="")
                _job_log(engine, op, "llama.cpp 运行时: %s，版本 %s" %
                         (EXE, runtime_version() or "未知"))
                if not EXE.exists():
                    raise RuntimeError("llama-server.exe 不存在")
            res = _cached_check(engine, force=True)
            _job_log(engine, op, "检查结果: %s" % res.get("text"))
            if not res.get("ok"):
                raise RuntimeError(res.get("text") or "无法连接官方版本源")
        else:
            raise RuntimeError("未知操作: %s" % op)
        job["ok"] = True
        job["state"] = "done"
        job["msg"] = "%s %s 完成" % (engine, op)
        job["ended"] = time.time()
        _job_log(engine, op, job["msg"])
    except Exception as e:
        job["state"] = "error"
        job["ok"] = False
        job["msg"] = str(e)
        job["ended"] = time.time()
        _job_log(engine, op, "失败: %s" % e)


def engine_action(engine, op, target=None):
    if engine not in ("llamacpp", "strata", "magnitude", "dspine"):
        return {"ok": False, "error": "未知引擎: %s" % engine}
    if op not in (("check", "update", "rollback") if engine == "dspine" else ("install", "update", "check", "rollback")):
        return {"ok": False, "error": "未知操作: %s" % op}
    if engine == "llamacpp" and op == "install":
        return {"ok": False, "error": "llama.cpp 随工作台包部署，无需安装；可直接检查更新"}
    with ENGINE_LOCK:
        cur = ENGINE_JOBS.get(engine)
        if cur and cur.get("state") in ("queued", "running"):
            return {"ok": False, "error": "%s 正在执行 %s，请等待完成" % (engine, cur.get("op"))}
        if op=='rollback' and (not target or target!=engine_versions.target(sys.modules[__name__],engine)):
            return dict(ok=False,error='没有可用的回退版本，或版本已变化，请刷新')
        job = {"engine": engine, "op": op, "target":target, "state": "queued", "phase": "准备中",
               "started": time.time(), "ended": 0, "ok": False, "msg": "", "lines": []}
        ENGINE_JOBS[engine] = job
    threading.Thread(target=_engine_worker, args=(engine, op), daemon=True).start()
    return {"ok": True, "engine": engine, "op": op, "msg": "已开始 %s %s" % (engine, op)}


def engine_install_script(engine):
    if engine == "dspine":
        return (HERE / "build-dspine.cmd").read_text(encoding="utf8")
    if engine == "llamacpp":
        return "(llama.cpp 随工作台包部署，无在线安装脚本)"
    if engine not in ENGINE_FEED:
        return "(未知引擎)"
    p = ENGINE_DIR / ("install-%s.ps1" % engine)
    if not p.exists():
        return "(尚未下载安装脚本)"
    return _file_tail(p, 200000)


def engine_log(engine):
    if engine not in ("llamacpp", "strata", "magnitude", "dspine"):
        return "(未知引擎)"
    p = ENGINE_DIR / ("%s-install.log" % engine)
    q = ENGINE_DIR / ("%s-update.log" % engine)
    c = ENGINE_DIR / ("%s-check.log" % engine)
    cands = [x for x in (p, q, c, ENGINE_DIR / (engine+"-rollback.log")) if x.exists()]
    if not cands:
        return "(暂无安装/更新日志)"
    # A later version check must not obscure installation or update failures.
    cands.sort(key=lambda x: x.stat().st_mtime)
    return '\n\n'.join('--- %s ---\n%s' % (x.name, _file_tail(x, 20000 if x == q else 5000))
                       for x in cands)


_HTML_CACHE = {"mtime": None, "data": None}

def _html_bytes():
    st = HTML.stat()
    if _HTML_CACHE["data"] is not None and _HTML_CACHE["mtime"] == st.st_mtime:
        return _HTML_CACHE["data"]
    data = HTML.read_bytes()
    if b'/* wb-include: ' in data:
        from source_bundle import render_html
        return render_html(HERE)
    _HTML_CACHE.update(mtime=st.st_mtime, data=data)
    return data


# web_routes.py
"""HTTP routes bound to the live workbench state."""
import json
import os
import re
import ssl
import sys
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs,urlparse


def handler_for(wb):
    class Handler(BaseHTTPRequestHandler):
        server_version = "LlamaWorkbench/1.1"

        def _origin_ok(self):
            origin = self.headers.get("Origin")
            if not origin:
                return True
            return origin in ("http://" + self.headers.get("Host", ""), "https://" + self.headers.get("Host", ""))


        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            data = body if isinstance(body, bytes) else str(body).encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Referrer-Policy", "no-referrer")
                if getattr(self, "session_cookie", None):
                    self.send_header("Set-Cookie", self.session_cookie)
                    self.session_cookie = None
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False))

        def do_OPTIONS(self):
            if not self._origin_ok():
                return self._json({"ok": False, "error": "origin rejected"}, 403)
            return self._send(204, b"")

        def _token_ok(self, u):
            return (self.client_address[0] in ("127.0.0.1", "::1") or isinstance(self.connection, ssl.SSLSocket)) and wb.ACCESS.valid(self)


        def do_GET(self):
            u = urlparse(self.path)
            path = u.path
            try:
                if path not in ("/", "/index.html", "/api/health") and not self._token_ok(u):
                    return self._json({"ok": False, "error": "token required", "code": 401}, 401)
                if path in ("/", "/index.html"):
                    if not wb.HTML.exists():
                        return self._send(404, "index.html not found", "text/plain; charset=utf-8")
                    return self._send(200, wb._html_bytes(), "text/html; charset=utf-8")
                if path == "/api/status":
                    return self._json(wb.status())
                if path == "/api/performance":
                    period = parse_qs(u.query).get("period", ["7d"])[0]
                    return self._json(wb.performance.report(wb.LOGDIR, wb.MAG_LOCAL, wb.CATALOG, period))
                if path == "/api/benchmark":
                    return self._json(wb.bench_all.status(wb))
                if path == "/api/model-download":
                    return self._json(wb.model_download.job.copy())
                if path == "/api/context-speeds":
                    return self._json(wb.bench_all.read(wb.bench_all.folder(wb) / "results.json"))
                if path == "/api/models":
                    return self._json({"ok": True, "models": wb.catalog()})
                if path == "/api/health":
                    return self._json({"ok": True, "pid": os.getpid(),
                                       "version": wb.WB_VERSION,
                                       "updating": (wb.HERE / ".update-online/pending.json").exists(),
                                       "setup": not (wb.ACCESS.record or os.environ.get("WB_TOKEN", "").strip()),
                                       "runtime_ok": wb.EXE.exists(),
                                       "gpu_modes": list(wb.GPU_MODES.keys())})
                if path == '/api/workbench-history':
                    state = wb.update_guard.state(wb.ROOT)
                    last = state.get('last', {})
                    return self._json(dict(ok=True, result=state.get('result'), pending=state['pending'],
                                           restore=last.get('old') if last.get('new') == wb.WB_VERSION else None))
                if path == "/api/workbench-update":
                    return self._json(wb.workbench_update(force=parse_qs(u.query).get('refresh') == ['1']))
                if path == "/api/log":
                    mid = parse_qs(u.query).get("id", [""])[0]
                    return self._send(200, wb.tail_log(mid), "text/plain; charset=utf-8")
                if path == '/api/engines/jobs':
                    with wb.ENGINE_LOCK:
                        jobs={k:{a:b for a,b in v.copy().items() if a!='lines'} for k,v in wb.ENGINE_JOBS.items()}
                    return self._json(dict(ok=True,jobs=jobs))
                if path == '/api/engines/card':
                    return self._json(wb.engine_card(parse_qs(u.query).get('engine',[''])[0]))
                if path == "/api/engines":
                    return self._json(wb.engines_status())
                if path == "/api/dir-browse":
                    return self._json(wb.dir_browse(parse_qs(u.query).get("path", [""])[0]))
                if path == "/api/engines/log":
                    eng = parse_qs(u.query).get("engine", [""])[0]
                    return self._send(200, wb.engine_log(eng), "text/plain; charset=utf-8")
                if path == "/api/engines/script":
                    eng = parse_qs(u.query).get("engine", [""])[0]
                    return self._send(200, wb.engine_install_script(eng), "text/plain; charset=utf-8")
                return self._json({"ok": False, "error": "not found"}, 404)
            except Exception as e:
                return self._json({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}, 500)

        def do_POST(self):
            if not wb._ADMIN_GATE.acquire(blocking=False):
                return self._json(dict(ok=False, error='有管理请求正在执行，请稍后再试'))
            try:
                if wb._RESTART_LOCK.locked() or (wb.HERE / '.update-online/pending.json').exists():
                    return self._json(dict(ok=False, error='工作台正在切换版本或重启，请稍候'))
                return self._admin_post()
            finally:
                wb._ADMIN_GATE.release()

        def _admin_post(self):
            if not self._origin_ok():
                return self._json({"ok": False, "error": "origin rejected"}, 403)
            u = urlparse(self.path)
            if u.path != "/api/login" and not self._token_ok(u):
                return self._json({"ok": False, "error": "token required", "code": 401}, 401)
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
                if n < 0 or n > 1048576:
                    return self._json({"ok": False}, 413)
                payload = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
            except Exception:
                payload = {}
            try:
                if u.path == "/api/login":
                    if self.client_address[0] not in ("127.0.0.1", "::1") and not isinstance(self.connection, ssl.SSLSocket):
                        return self._json({"ok": False, "error": "请通过本机或 HTTPS 反向代理登录"})
                    if self.headers.get_content_type() != "application/json":
                        return self._json({"ok": False}, 415)
                    return self._json(wb.ACCESS.login(self, payload))
                if wb.model_download.job.get("running") and u.path in ("/api/models-dir", "/api/benchmark", "/api/restart", "/api/shutdown"):
                    return self._json({"ok": False, "error": "请等待模型下载完成"})
                if u.path == "/api/benchmark":
                    if payload.get("action") == "stop":
                        (wb.bench_all.folder(wb) / "cancel").touch()
                        return self._json({"ok": True})
                    if payload.get("action") == "start":
                        return self._json(wb.bench_all.start(wb, model_id=payload.get("id")))
                    return self._json({"ok": False, "error": "无效测速操作"})
                if u.path != "/api/access-token" and wb.bench_all.status(wb)["running"]:
                    return self._json({"ok": False, "error": "请先停止测速，再执行此操作"})
                if u.path == "/api/model-download":
                    if payload.get('action'):
                        def refresh_download():
                            with wb._MODELS_LOCK:
                                wb._refresh_catalog()
                        return self._json(wb.model_download.online(payload, wb.MODELS, wb.CATALOG, refresh_download))
                    model = next((item for item in wb.CATALOG if item["id"] == payload.get("id")), None)
                    if not model:
                        return self._json({"ok": False, "error": "未知模型"})
                    if wb._dl_pct(wb._model_mp(model), model.get("weight_bytes") or 0) is not None:
                        return self._json({"ok": False, "error": "已有后台下载任务"})
                    return self._json(wb.model_download.start(model, wb.MODELS / model["file"], wb.MODELS))
                if u.path == "/api/start":
                    return self._json(wb.start_model(payload.get("id", ""), payload.get("gpu", "both"),
                                                  payload.get("ctx"), payload.get("vision"),
                                                  payload.get("engine"), payload.get("draft_n_max")))
                if u.path == "/api/switch":
                    return self._json(wb.switch_model(payload.get("id", ""), payload.get("gpu", "both"),
                                                   payload.get("ctx"), payload.get("vision"),
                                                   payload.get("engine"), payload.get("draft_n_max")))
                if u.path == "/api/stop":
                    return self._json(wb.stop_model(int(payload.get("pid", 0) or 0)))
                if u.path == "/api/workbench-update":
                    return self._json(wb.apply_workbench_update(expected=payload.get('version')))
                if u.path == '/api/workbench-rollback':
                    return self._json(wb.apply_workbench_update(rollback=True))
                if u.path == "/api/restart":
                    return self._json(wb.request_restart())
                if u.path == "/api/shutdown":
                    return self._json(wb.request_shutdown())
                if u.path == "/api/engines/cleanup":
                    return self._json(wb.engine_storage.cleanup(wb, payload))
                if u.path == "/api/engines/action":
                    return self._json(wb.engine_action(payload.get("engine", ""), payload.get("op", ""),payload.get("target")))
                if u.path == "/api/models/edit":
                    return self._json(wb.models_edit(payload))
                if u.path == "/api/models-dir":
                    return self._json(wb.save_models_dir(payload.get("path", "")))
                if u.path == "/api/access-token":
                    return self._json(wb.ACCESS.login(self, payload, reset=True))
                return self._json({"ok": False, "error": "not found"}, 404)
            except Exception as e:
                return self._json({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}, 500)

        def log_message(self, fmt, *args):
            """记录请求来源 IP，用于判断局域网请求是否真的到达后端。

            本机每 2 秒一次 /api/status 轮询太吵，直接跳过。
            """
            try:
                ip = self.client_address[0]
            except Exception:
                ip = "?"
            line = re.sub(r"\?[^ ]*", "?[redacted]", fmt % args if args else str(fmt))
            if ip in ("127.0.0.1", "::1") and "/api/status" in line:
                return
            try:
                sys.stderr.write("[%s] %s %s\n" % (datetime.now().strftime("%H:%M:%S"), ip, line))
                sys.stderr.flush()
            except Exception:
                pass
    return Handler


Handler = handler_for(sys.modules[__name__])

class _Tee:
    """把 stdout/stderr 同时写进 logs/workbench/backend.log。

    最小化窗口一闪而过时，仍能从日志里找到原因。
    """
    def __init__(self, *streams):
        self.streams = [s for s in streams if s is not None]

    def write(self, s):
        for st in self.streams:
            try:
                st.write(s)
                if "\n" in s:
                    st.flush()
            except Exception:
                pass
        return len(s)

    def flush(self):
        for st in self.streams:
            try:
                st.flush()
            except Exception:
                pass


def enable_log():
    try:
        LOGDIR.mkdir(parents=True, exist_ok=True)
        lp = LOGDIR / "backend.log"
        if lp.exists() and lp.stat().st_size > 8 * 1024 * 1024:
            bak = LOGDIR / "backend.log.1"
            try:
                if bak.exists():
                    bak.unlink()
                lp.replace(bak)
            except Exception:
                pass
        f = open(lp, "a", encoding="utf-8", errors="replace")
        f.write("\n===== %s =====\n" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        f.flush()
        sys.stdout = _Tee(sys.__stdout__, f)
        sys.stderr = _Tee(sys.__stderr__, f)
        return f
    except Exception:
        return None


def wait_health(port, timeout=25.0):
    url = "http://127.0.0.1:%d/api/health" % port
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.3)
    return False


if __name__ == "__main__":
    argv = sys.argv[1:]

    # 启动脚本用这个模式等后端起好：python server.py --health 8090 [超时秒]
    if argv and argv[0] == "--health":
        _port = int(argv[1]) if len(argv) > 1 and argv[1].isdigit() else DEFAULT_PORT
        _to = float(argv[2]) if len(argv) > 2 else 25.0
        _ok = wait_health(_port, _to)
        print("backend %s on %d" % ("ready" if _ok else "not ready", _port), flush=True)
        sys.exit(0 if _ok else 1)

    if argv and argv[0] in ("--port", "-p"):
        argv = argv[1:]
    WORKBENCH_PORT = int(argv[0]) if argv and argv[0].isdigit() else DEFAULT_PORT

    ACCESS.initialize(LOGDIR)
    logf = enable_log()
    try:
        srv = lan_tls.WorkbenchServer((BIND_HOST, WORKBENCH_PORT), Handler)
        try:
            srv.tls = lan_tls.configure(ACCESS.path.parent, LAN_IP)
        except Exception as error:
            print("HTTPS unavailable:", error, flush=True)
        _HTTPD = srv
    except OSError as e:
        print("FATAL: 无法监听 %s:%d — %s" % (BIND_HOST, WORKBENCH_PORT, e), flush=True)
        print("       端口已被占用？用 netstat -ano | findstr :%d 查占用进程。" % WORKBENCH_PORT, flush=True)
        if logf:
            logf.close()
        sys.exit(2)

    print("Local     : http://127.0.0.1:%d/" % WORKBENCH_PORT, flush=True)
    if BIND_HOST not in ("127.0.0.1", "localhost"):
        print("LAN       : https://%s:%d/" % (LAN_IP, WORKBENCH_PORT), flush=True)
    print("Root      : %s" % ROOT, flush=True)
    print("Runtime   : %s (exists=%s)" % (EXE, EXE.exists()), flush=True)
    print("Models    : %s (exists=%s)" % (MODELS, MODELS.is_dir()), flush=True)
    print("GPU modes : %s" % ", ".join(GPU_MODES.keys()), flush=True)
    print("Log       : %s" % (LOGDIR / "backend.log"), flush=True)
    print("Bind      : %s:%d  (WB_BIND=127.0.0.1 可改为仅本机)" % (BIND_HOST, WORKBENCH_PORT), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
