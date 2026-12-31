"""Benchmark selected workbench profiles sequentially, with one warmup per model."""
import argparse
from datetime import datetime
import json
import statistics
import time
import urllib.request

import bench_dspine as bench
import server as wb


TRANSLATE = ("将下面的英文翻译成中文，只输出译文。\n"
             "A cache keeps recently accessed data close to the processor. When the cache "
             "is full, the least recently used item is removed to make room for a new one. "
             "A hash map provides fast lookups, while a linked list records access order. "
             "Each successful lookup moves the requested entry to the front of the list. "
             "Updates must be synchronized when multiple threads share the same cache. "
             "Tests should also cover empty collections, duplicate keys and invalid capacity.")


def magnitude(c, args):
    mid = c["magnitude_id"]
    ok, error = wb.mag_ensure_service()
    if not ok or wb.mag_state(force=True).get("active"):
        raise RuntimeError(error or "Magnitude busy")
    changed = False
    context = getattr(args, "mag_context", None) or ("8k" if args.mag_8k else None)
    if context:
        code, ctx, err = wb.mag_run(["models", "context", mid], timeout=180)
        if code or "Current: Automatic" not in ctx:
            raise RuntimeError("Expected automatic context before temporary test")
        code, _, err = wb.mag_run(["models", "context", mid, context], timeout=180)
        if code:
            raise RuntimeError(err[:200])
        changed = True
        print("Temporary", context, flush=True)
    try:
        code, _, err = wb.mag_run(["models", "load", mid], timeout=120)
        if code:
            raise RuntimeError(err[:200])
        deadline = time.monotonic() + 1800
        last_stage = None
        while time.monotonic() < deadline:
            active = wb.mag_state(force=True).get("active") or {}
            stage = (active.get("tag"), active.get("stage"))
            if stage != last_stage:
                print("Magnitude", stage, flush=True)
                last_stage = stage
            if active.get("id") == mid and active["tag"].lower() in wb.MAG_READY_TAGS:
                break
            time.sleep(5)
        else:
            raise TimeoutError("Magnitude load timeout")
        url = f"http://127.0.0.1:{wb.MAG_PORT}/inference/v1/chat/completions"
        headers = {"Content-Type": "application/json"}
        net = json.loads((wb.MAG_LOCAL / "config.json").read_text(encoding="utf8"))["network"]
        if net.get("apiKey"):
            headers["Authorization"] = "Bearer " + net["apiKey"]
        samples = []
        for i in range(args.rounds + 1):
            body = {"model": mid, "temperature": 0, "max_tokens": args.tokens if i else 32,
                    "messages": [{"role": "user", "content": bench.PROMPT}]}
            start = int(time.time() * 1000)
            req = urllib.request.Request(url, json.dumps(body).encode(), headers)
            with urllib.request.urlopen(req, timeout=180) as res:
                result = json.load(res)
            if not i:
                continue
            for _ in range(30):
                rows = wb._mag_db_ro(wb.MAG_LOCAL / "serving-usage.sqlite",
                    "select output,generation_ms from usage where model=? and completed_at>=? "
                    "and complete=1 order by completed_at desc limit 1", (mid, start))
                if rows:
                    break
                time.sleep(.2)
            if not rows:
                raise RuntimeError("Missing Magnitude timing")
            count, ms = rows[0]
            if count < 32 or not ms or count != result.get("usage", {}).get("completion_tokens", count):
                raise RuntimeError("Invalid Magnitude sample")
            samples.append(dict(predicted_n=count, predicted_ms=ms, predicted_per_second=1000*count/ms))
        return dict(samples=samples, tps=round(statistics.median(s["predicted_per_second"] for s in samples), 2))
    finally:
        wb.mag_stop_active(mid)
        if changed:
            code, _, err = wb.mag_run(["models", "context", mid, "auto"], timeout=180)
            if code:
                raise RuntimeError("Restore automatic context failed: " + err[:200])
            print("Automatic context restored", flush=True)


def publish():
    """Export measured samples only. Reuse the DSpine sweep for matching defaults."""
    target = wb.HERE / "benchmarks.json"
    data = json.loads(target.read_text(encoding="utf8")) if target.exists() else {}
    for name in ("results", "catalog"):
        path = bench.OUT / (name + ".jsonl")
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf8").splitlines():
            row = json.loads(line)
            if not row.get("tps") or len(row.get("samples", [])) < 3:
                continue
            if name == "results":
                mid = "qwen38-27b-dspine-" + row["quant"]
                c = next(c for c in wb.CATALOG if c["id"] == mid)
                if (row["gpu"], row["draft"], row["ctx"]) != ("cuda0", c["draft_default"], wb.ctx_default(c)):
                    continue
                f = bench.OUT / f"{mid}-cuda0-{row['ctx']}k-{row['draft']}-1.json"
                row.update(id=mid, date=datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="seconds"),
                           task="python", engine="DSpine", ctx=c["ctx"])
            samples = [{k: round(v, 4) for k, v in sample.items()
                        if k in ("predicted_n", "predicted_per_second", "predicted_ms",
                                 "draft_n", "draft_n_accepted")} for sample in row["samples"]]
            summary = {k: row[k] for k in ("date", "task", "engine", "gpu", "ctx", "draft", "tps")}
            if summary["date"] >= data.get(row["id"], {}).get("date", ""):
                data[row["id"]] = dict(summary, samples=samples)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf8")
    tmp.replace(target)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("ids", nargs="*")
    parser.add_argument("--gpu", choices=list(wb.GPU_MODES))
    parser.add_argument("--mag-8k", action="store_true")
    parser.add_argument("--publish", action="store_true", help="Export existing measurements without running tests")
    args = parser.parse_args()
    if args.publish:
        publish()
        return
    gpu = args.gpu
    args.tokens, args.rounds, args.port = 384, 3, 18991
    bench.OUT.mkdir(parents=True, exist_ok=True)
    for c in wb.CATALOG:
        mid = c["id"]
        if args.ids and mid not in args.ids:
            continue
        mag = wb.allowed_engines(c) == ["magnitude"]
        dual = mag or mid in ("qwen4-35b-a3b-iq4xs", "qwen4-35b-a3b-uncensored")
        args.gpu = c.get("pin_gpu") or gpu or ("both" if dual else "cuda0")
        args.ctx = "8" if c["ctx_selectable"] else wb.ctx_default(c)
        prompt = TRANSLATE if mid == "hy-mt3-7b" else bench.PROMPT
        engine = "Magnitude" if mag else "DSpine" if c.get("dspine") else "llama.cpp"
        row = dict(id=mid, date=datetime.now().isoformat(timespec="seconds"), engine=engine,
                   gpu=args.gpu, ctx=wb.resolve_ctx(c, args.ctx)[0], draft=c.get("draft_default"),
                   task="translation" if prompt == TRANSLATE else "python")
        if mag:
            row["ctx"] = 8192 if args.mag_8k else None
        print("Starting", mid, flush=True)
        try:
            if wb.get_procs() or wb.mag_state(force=True).get("active"):
                raise RuntimeError("Another model is running")
            row.update(magnitude(c, args) if mag else bench.run(c, row["draft"], args, prompt))
        except Exception as exc:
            row["error"] = str(exc)
        with (bench.OUT / "catalog.jsonl").open("a", encoding="utf8") as out:
            print(json.dumps(row), file=out)
        print(row.get("tps", row.get("error")), flush=True)
    publish()


if __name__ == "__main__":
    main()
