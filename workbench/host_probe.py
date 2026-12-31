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
