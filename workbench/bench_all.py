import argparse
import hashlib
import json
import msvcrt
import socket
import threading
from datetime import datetime
from functools import lru_cache
from types import SimpleNamespace


@lru_cache(maxsize=1)
def folder(wb):
    cards = [(card["index"], card["name"], card["mem_total"]) for card in wb.get_gpus()]
    identity = json.dumps([socket.gethostname(), cards]).encode()
    path = wb.ACCESS.path.parent / ("speed-" + hashlib.sha256(identity).hexdigest()[:16])
    path.mkdir(parents=True, exist_ok=True)
    return path


def read(path):
    return json.loads(path.read_text(encoding="utf8")) if path.exists() else {}


def write(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
    temporary.replace(path)


def acquire(wb):
    handle = (folder(wb) / "run.lock").open("a+b")
    try:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        return handle
    except OSError:
        handle.close()
        return None


def status(wb):
    handle = acquire(wb)
    state = read(folder(wb) / "progress.json")
    if handle:
        handle.close()
    return dict(state, running=handle is None)


def plan(wb, model_id=None):
    cards = wb.get_gpus()
    for model in wb.CATALOG:
        if model_id is not None and model["id"] != model_id:
            continue
        engines = wb.allowed_engines(model)
        weights = wb.MODELS / model["file"]
        size = model.get("weight_bytes") or (weights.stat().st_size if weights.exists() else 0)
        modes = ["cuda" + str(card["index"]) for card in cards
                 if card["index"] in (0, 1) and card["mem_total"] * 1048576 >= size]
        if len(cards) >= 2:
            modes.append("both")
        if "llamacpp" not in engines:
            modes = ["both"] if len(cards) >= 2 else []
        for key in wb.ctx_options(model):
            for gpu in modes or ["unavailable"]:
                yield model, key, gpu, engines


def measure(wb, model, key, gpu, engines):
    import bench_catalog
    import bench_dspine as bench
    import bench_fallback
    ctx = wb.resolve_ctx(model, key)[0]
    draft = model.get("draft_default")
    args = SimpleNamespace(port=18991, gpu=gpu, ctx=key, tokens=384, rounds=3,
                           mag_context=str(ctx), mag_8k=False)
    record = dict(ctx=ctx, gpu=gpu, draft=draft, task="embedding" if model.get("embedding") else "python",
                  date=datetime.now().isoformat())
    errors = []
    for engine in ("llamacpp", "strata", "magnitude"):
        if engine not in engines or (engine != "llamacpp" and gpu != "both"):
            continue
        try:
            if engine == "llamacpp":
                record["engine"] = "DSpine" if model.get("dspine") else "llama.cpp"
                bench.OUT.mkdir(parents=True, exist_ok=True)
                sample = bench.run(model, draft, args)
            elif engine == "strata":
                record["engine"] = "Strata"
                sample = bench_fallback.strata(model, key)
            else:
                record["engine"] = "Magnitude"
                sample = bench_catalog.magnitude(model, args)
            return dict(record, **sample)
        except Exception as error:
            errors.append(f"{engine}: {str(error)[:150]}")
            if engine == "llamacpp":
                log = bench.OUT / f"{model['id']}-{gpu}-{key}k-{draft}.log"
                if log.exists() and b"out of memory" in log.read_bytes().lower():
                    record["oom"] = True
    return dict(record, error="; ".join(errors) or "没有可用引擎")


def run(wb, handle, jobs):
    directory = folder(wb)
    progress = directory / "progress.json"
    cancel = directory / "cancel"
    path = directory / "results.json"
    state = dict(done=0, total=len(jobs), failed=0, skipped=0, current="", message="")
    try:
        results = read(path)
        for model, key, gpu, engines in jobs:
            if cancel.exists():
                state["message"] = "测速已停止"
                break
            if wb._get_procs_uncached() or wb.mag_state(force=True).get("active"):
                state["message"] = "检测到其他模型运行，已停止测速"
                break
            state["current"] = f"{model['name']} · {key}K · {gpu}"
            write(progress, state)
            if gpu == "unavailable" or not wb._model_mp(model).is_file():
                state["skipped"] += 1
            else:
                row = measure(wb, model, key, gpu, engines)
                name = f"{model['id']}-{gpu}-{row['ctx']}"
                if row.get("error"):
                    state["failed"] += 1
                results[name] = row
                write(path, results)
            state["done"] += 1
        else:
            state["message"] = "测速完成"
    except Exception as error:
        state["message"] = "测速中断：" + type(error).__name__
    finally:
        with handle:
            state["current"] = ""
            write(progress, state)
    return state


def start(wb, background=True, model_id=None):
    handle = acquire(wb)
    if not handle:
        return dict(ok=False, error="测速正在运行")
    try:
        if wb.get_procs() or wb.mag_state(force=True).get("active"):
            handle.close()
            return dict(ok=False, error="请先停止运行中的模型，再测速")
        if not wb.get_gpus():
            handle.close()
            return dict(ok=False, error="未检测到显卡")
        jobs = list(plan(wb, model_id))
        if not jobs:
            handle.close()
            return dict(ok=False, error="模型不存在")
        if model_id and not wb._model_mp(jobs[0][0]).is_file():
            handle.close()
            return dict(ok=False, error="模型文件尚未就绪")
        (folder(wb) / "cancel").unlink(missing_ok=True)
        write(folder(wb) / "progress.json", dict(done=0, total=len(jobs), current="准备中"))
        if background:
            threading.Thread(target=run, args=(wb, handle, jobs), daemon=False).start()
            return dict(ok=True, total=len(jobs))
        return dict(ok=True, **run(wb, handle, jobs))
    except Exception:
        handle.close()
        raise


if __name__ == "__main__":
    import server
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--model", choices=[model["id"] for model in server.CATALOG])
    options = parser.parse_args()
    if options.plan:
        for model, key, gpu, engines in plan(server, options.model):
            print(model["id"], key, gpu)
    else:
        result = start(server, background=False, model_id=options.model)
        print(result)
        raise SystemExit(0 if result.get("message") == "测速完成" else 1)
