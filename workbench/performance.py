"""Local request timings. Only store numeric measurements and configuration identifiers."""
import json
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime


LOCK = threading.Lock()
START = re.compile(r"=== START ([\d-]+ [\d:]+) id=([^ ]+) gpu=(\w+)")
TASK = re.compile(r"^(\d+)\.(\d+)\.(\d+)\.\d+ .*?slot\s+\w+: id\s+\d+ \| task (\d+) \| (.*)")
TIMING = re.compile(r"(prompt )?eval time =\s*([\d.]+) ms /\s*(\d+) tokens")
DRAFT = re.compile(r"(\d+) accepted /\s*(\d+) generated\), mean len =\s*([\d.]+)")
STRATA = re.compile(r"strata serve: prompt (\d+) tokens = (\d+) reused \+ (\d+) read in (\d+) ms .*?, (\d+) generated in (\d+) ms .*?drafts accepted (\d+) of (\d+)")


def parse_line(line, state, mid, strata):
    if strata:
        start = re.match(r"\[strata\] ([\d-]+ [\d:]+) engine started:", line)
        if start:
            state.clear()
            if "qwen4-35b-a3b" in line.lower():
                state.update(start=datetime.fromisoformat(start[1]).timestamp(), gpu="both")
                ctx = re.search(r"--max-context (\d+)", line)
                if ctx:
                    state["ctx"] = int(ctx[1])
        match = STRATA.search(line)
        if match and state.get("start") and "cancelled" not in line:
            prompt, cache, fresh, prefill, output, ms, accepted, drafted = map(int, match.groups())
            return dict(ts=state["start"], prompt=prompt, output=output, ms=ms, cached=cache,
                        prefill=prefill, accepted=accepted, drafted=drafted)
        return
    if line.startswith("=== START "):
        state.clear()
        start = START.match(line)
        if start and start[2] == mid:
            state.update(start=datetime.fromisoformat(start[1]).timestamp(), gpu=start[3], tasks={})
        return
    if not state.get("start"):
        return
    for field, pattern in (("ctx", r"n_ctx_slot = (\d+)"), ("draft", r"- n_max=(\d+)")):
        found = re.search(pattern, line)
        if found:
            state[field] = int(found[1])
    match = TASK.match(line)
    if not match:
        return
    task, message = match[4], match[5].strip()
    timing = TIMING.match(message)
    if timing:
        entry = state["tasks"].setdefault(task, {})
        if timing[1]:
            entry.update(prefill=float(timing[2]), fresh=int(timing[3]))
        else:
            entry.update(ms=float(timing[2]), output=int(timing[3]))
        return
    if task not in state["tasks"]:
        return
    draft = DRAFT.search(message)
    if draft:
        state["tasks"][task].update(accepted=int(draft[1]), drafted=int(draft[2]), mean=float(draft[3]))
    release = re.search(r"stop processing: n_tokens = (\d+), truncated = (\d+)", message)
    if release:
        entry = state["tasks"].pop(task)
        if not entry.get("output"):
            return
        entry["ts"] = state["start"] + int(match[1])*60 + int(match[2]) + int(match[3])/1000
        prompt = int(release[1]) - entry["output"] + 1
        if release[2] == "0" and prompt >= entry.get("fresh", 0):
            entry["prompt"] = prompt
            if "fresh" in entry:
                entry["cached"] = prompt - entry["fresh"]
        return entry


def index_log(db, path, mid, engine):
    if not path.is_file():
        return
    stat = path.stat()
    cursor = db.execute("SELECT pos, state, created FROM cursors WHERE file=?", (path.name,)).fetchone()
    pos, state = 0, {}
    if cursor and stat.st_size >= cursor[0] and cursor[2] == stat.st_ctime_ns:
        pos, state = cursor[0], json.loads(cursor[1])
    if pos == stat.st_size:
        return
    with path.open("rb") as stream:
        stream.seek(pos)
        while True:
            raw = stream.readline()
            if not raw.endswith(b"\n"):
                break
            pos = stream.tell()
            try:
                event = parse_line(raw.decode("utf8", "replace"), state, mid, engine == "Strata")
            except (ValueError, OverflowError):
                continue
            if event and event["output"] > 0 and event["ms"] > 0:
                db.execute("""INSERT INTO samples VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                            ON CONFLICT(key) DO UPDATE SET cached=excluded.cached""",
                           (f"{path.name}:{state['start']}:{pos}", event["ts"], mid, engine,
                            state["gpu"], state.get("ctx"), state.get("draft"), event.get("prompt"),
                            event["output"], event["ms"], event.get("prefill"), event.get("accepted"),
                            event.get("drafted"), event.get("mean"), event.get("cached")))
    db.execute("INSERT OR REPLACE INTO cursors VALUES(?,?,?,?)",
               (path.name, pos, json.dumps(state), stat.st_ctime_ns))


def index_magnitude(db, source, models):
    if not source.is_file():
        return
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=.5)) as mag:
        for model in models:
            if not model.get("magnitude_id"):
                continue
            mid = model["id"]
            latest = db.execute("SELECT max(ts) FROM samples WHERE mid=? AND engine='Magnitude'", (mid,)).fetchone()[0]
            rows = mag.execute("""SELECT rowid,completed_at,input,output,generation_ms FROM usage
                WHERE complete=1 AND model=? AND completed_at>=? AND output>0 AND generation_ms>0""",
                (model["magnitude_id"], max(0, (latest or 0)*1000-60000)))
            for key, stamp, prompt, output, ms in rows:
                db.execute("INSERT OR IGNORE INTO samples VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
                           (f"mag:{key}:{stamp}", stamp/1000, mid, "Magnitude", "auto",
                            None, None, prompt, output, ms, None, None, None, None))


def report(logdir, magdir, models, period):
    now = time.time()
    since = {"today": datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp(),
             "24h": now-86400, "7d": now-604800, "30d": now-2592000, "all": 0}.get(period, now-604800)
    unavailable = []
    with LOCK, closing(sqlite3.connect(logdir / "performance.sqlite")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS cursors(file TEXT PRIMARY KEY,pos INTEGER,state TEXT,created INTEGER)")
        db.execute("""CREATE TABLE IF NOT EXISTS samples(
            key TEXT PRIMARY KEY,ts REAL,mid TEXT,engine TEXT,gpu TEXT,ctx INTEGER,draft INTEGER,
            prompt INTEGER,output INTEGER,ms REAL,prefill REAL,accepted INTEGER,drafted INTEGER,mean REAL)""")
        if "cached" not in {column[1] for column in db.execute("PRAGMA table_info(samples)")}:
            db.execute("ALTER TABLE samples ADD COLUMN cached INTEGER")
            db.execute("UPDATE cursors SET pos=0, state='{}'")
        db.execute("CREATE INDEX IF NOT EXISTS by_time ON samples(ts)")
        for model in models:
            mid = model["id"]
            engine = "DSpine" if model.get("dspine") else "llama.cpp"
            index_log(db, logdir / (mid+".log"), mid, engine)
        index_log(db, logdir / "strata-engine.log", "qwen4-35b-a3b", "Strata")
        try:
            index_magnitude(db, magdir / "serving-usage.sqlite", models)
        except sqlite3.Error:
            unavailable.append("Magnitude")
        db.row_factory = sqlite3.Row
        groups = {}
        for row in db.execute("SELECT * FROM samples WHERE ts BETWEEN ? AND ? ORDER BY ts", (since, now)):
            key = tuple(row[field] for field in ("mid", "engine", "gpu", "ctx", "draft"))
            if key not in groups:
                groups[key] = dict(zip(("id", "engine", "gpu", "ctx", "draft"), key),
                                   count=0, output=0, input_tokens=0, input_samples=0, ms=0, accepted=0, drafted=0, means=0, mean_n=0,
                                   cached=0, cache_input=0,
                                   prompts=[], speeds=[], prefill=[], buckets=[[0,0,0] for _ in range(5)])
            group = groups[key]
            group["count"] += 1
            if row["cached"] is not None and 0 <= row["cached"] <= (row["prompt"] or 0):
                group["cached"] += row["cached"]
                group["cache_input"] += row["prompt"] or 0
            for field in ("output", "ms", "accepted", "drafted"):
                group[field] += row[field] or 0
            if row["mean"] is not None:
                group["means"] += row["mean"]
                group["mean_n"] += 1
            if row["prefill"] is not None:
                group["prefill"].append(row["prefill"])
            group["speeds"].append(round(1000*row["output"]/row["ms"], 1))
            if row["prompt"] is not None:
                group["input_tokens"] += row["prompt"]
                group["input_samples"] += 1
                group["prompts"].append(row["prompt"])
                bucket = group["buckets"][sum(row["prompt"] >= limit for limit in (4096, 16384, 32768, 65536))]
                bucket[0] += 1
                bucket[1] += row["output"]
                bucket[2] += row["ms"]
        for group in groups.values():
            group["tps"] = round(1000*group["output"]/group["ms"], 1)
            for field in ("prompts", "prefill", "speeds"):
                values = group.pop(field)
                if field == "speeds":
                    group["trend"] = values[-36:]
                values.sort()
                group[field+"_p50"] = values[(len(values)-1)//2] if values else None
                group[field+"_p90"] = values[(len(values)*9-1)//10] if values else None
        return {"ok": True, "groups": list(groups.values()), "unavailable": unavailable}
