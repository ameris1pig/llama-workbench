import json
import statistics
import subprocess
import time
from datetime import datetime
from types import SimpleNamespace

import bench_catalog
import bench_dspine as bench
import server as wb


def strata(model, key):
    port = 18992
    if wb.port_busy(port):
        raise RuntimeError("Benchmark port busy")
    wb.STRATA_PROFILE = bench.OUT / "strata-bench.json"
    profile = wb.strata_write_profile(dict(model, port=port), key, False)
    config = json.loads(profile.read_text(encoding="utf8"))
    config.update(host="127.0.0.1", log=str(bench.OUT / "strata-engine.log"))
    profile.write_text(json.dumps(config), encoding="utf8")
    url = f"http://127.0.0.1:{port}"
    with (bench.OUT / "strata-bench.log").open("wb") as log:
        proc = subprocess.Popen(["cmd.exe", "/c", str(wb.STRATA_CMD), "serve", "--profile", str(profile)],
                                cwd=wb.STRATA_CMD.parent.parent, stdout=log, stderr=subprocess.STDOUT,
                                creationflags=wb.NO_WINDOW)
        try:
            for attempt in range(240):
                if proc.poll() is not None:
                    raise RuntimeError("Strata exited")
                try:
                    bench.request(url + "/metrics")
                    break
                except OSError:
                    time.sleep(1)
            else:
                raise TimeoutError("Strata startup")
            samples = []
            for rep in range(4):
                before = bench.request(url + "/metrics")["totals"]
                bench.request(url + "/v1/chat/completions", dict(model=model["alias"], temperature=0,
                              max_tokens=384 if rep else 32, messages=[dict(role="user", content=bench.PROMPT)]))
                after = bench.request(url + "/metrics")["totals"]
                if rep:
                    count = after["output_tokens"] - before["output_tokens"]
                    elapsed = after["decode_ms"] - before["decode_ms"]
                    if count < 32 or elapsed <= 0:
                        raise RuntimeError("Invalid Strata sample")
                    samples.append(dict(predicted_n=count, predicted_ms=elapsed, predicted_per_second=1000*count/elapsed))
            return dict(samples=samples, tps=round(statistics.median(row["predicted_per_second"] for row in samples), 2))
        finally:
            if proc.poll() is None:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], check=True)
                proc.wait(timeout=30)


def main():
    path = wb.HERE / "context-speeds.json"
    results = json.loads(path.read_text())
    for model in wb.CATALOG:
        mid = model["id"]
        engines = wb.allowed_engines(model)
        for key in wb.ctx_options(model):
            ctx = wb.resolve_ctx(model, key)[0]
            name = f"{mid}-both-{ctx}"
            if results.get(name, {}).get("tps"):
                continue
            failed = [results.get(f"{mid}-{gpu}-{ctx}", {}) for gpu in ("cuda0", "both")]
            if not any(row.get("error") for row in failed):
                continue
            for engine in ("strata", "magnitude"):
                if engine not in engines:
                    continue
                print(name, engine, flush=True)
                try:
                    if engine == "strata":
                        data = strata(model, key)
                    else:
                        args = SimpleNamespace(mag_context=str(ctx), mag_8k=False, rounds=3, tokens=384)
                        data = bench_catalog.magnitude(model, args)
                except Exception as error:
                    print("Skipped", str(error)[:200], flush=True)
                    continue
                results[name] = dict(data, ctx=ctx, gpu="both", engine=engine.title(), draft=None,
                                     task="python", date=datetime.now().isoformat())
                temporary = path.with_suffix(".tmp")
                temporary.write_text(json.dumps(results, indent=2))
                temporary.replace(path)
                print(data["tps"], flush=True)
                break
    print("Finished", flush=True)


if __name__ == "__main__":
    main()
