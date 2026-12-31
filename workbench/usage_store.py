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
