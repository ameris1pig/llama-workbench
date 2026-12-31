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
