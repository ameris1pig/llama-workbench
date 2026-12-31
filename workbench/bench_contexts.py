import json
import argparse
from datetime import datetime
from types import SimpleNamespace

import bench_dspine as bench
import server as wb


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dual-retry", action="store_true")
    dual_retry = parser.parse_args().dual_retry
    bench.OUT.mkdir(parents=True, exist_ok=True)
    baseline = json.loads((wb.HERE / "benchmarks.json").read_text(encoding="utf8"))
    path = wb.HERE / "context-speeds.json"
    results = json.loads(path.read_text()) if path.exists() else {}
    for model in wb.CATALOG:
        mid = model["id"]
        base = baseline[mid]
        if wb.allowed_engines(model) == ["magnitude"]:
            continue
        for key in wb.ctx_options(model):
            ctx = wb.resolve_ctx(model, key)[0]
            if dual_retry and not results.get(f"{mid}-cuda0-{ctx}", {}).get("error"):
                continue
            gpu = "both" if dual_retry else base["gpu"]
            name = f"{mid}-{gpu}-{ctx}"
            if ctx == base["ctx"] or results.get(name, {}).get("tps"):
                continue
            args = SimpleNamespace(port=18991, gpu=gpu, ctx=key, tokens=384, rounds=3)
            record = dict(ctx=ctx, gpu=gpu, engine=base["engine"], draft=base["draft"],
                          task="python", date=datetime.now().isoformat())
            print(name, flush=True)
            try:
                record.update(bench.run(model, base["draft"], args))
            except Exception as error:
                record["error"] = str(error)
            print(record.get("tps") or record.get("error"), flush=True)
            results[name] = record
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(results, indent=2))
            temporary.replace(path)


if __name__ == "__main__":
    main()
