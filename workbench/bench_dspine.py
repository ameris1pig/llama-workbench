"""Sequential loopback coding benchmark. Only stops processes it launches."""
import argparse
import json
import statistics
import subprocess
import time
import urllib.request
from pathlib import Path

import server as wb


OUT = wb.ROOT / "logs" / "dspine"
PROMPT = ("Write a complete Python 3 LRUCache class using a dictionary and a "
          "doubly linked list with O(1) get and put. Include type annotations, "
          "a capacity check, and six unittest test cases. Return Python code only.")


def request(url, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(url, data, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=3 if data is None else 120) as res:
        return json.load(res)


def run(profile, n, args, prompt=PROMPT, executable=None):
    key = f"{profile['id']}-{args.gpu}-{args.ctx}k-{n}"
    cfg = dict(profile, port=args.port)
    if profile.get("dspine") and not n:
        cfg["draft"] = None
        cfg["extra"] = cfg["extra"][:cfg["extra"].index("--spec-type")]
    cmd = wb.build_args(cfg, args.gpu, args.ctx, False, n)
    if executable:
        cmd[0] = str(executable)
    cmd[cmd.index("--host") + 1] = "127.0.0.1"
    url = f"http://127.0.0.1:{args.port}"
    if wb.port_busy(args.port):
        raise RuntimeError("Benchmark port in use")
    with (OUT / (key + ".log")).open("wb") as log:
        proc = subprocess.Popen(cmd, cwd=Path(cmd[0]).parent, stdout=log,
                                stderr=subprocess.STDOUT, creationflags=wb.NO_WINDOW)
        try:
            for _ in range(360):
                if proc.poll() is not None:
                    raise RuntimeError(f"server exited {proc.returncode}")
                try:
                    if request(url + "/health").get("status") == "ok":
                        break
                except OSError:
                    pass
                time.sleep(.5)
            else:
                raise TimeoutError("model loading timeout")
            samples = []
            for rep in range(args.rounds + 1):
                if profile.get("embedding"):
                    started = time.perf_counter()
                    result = request(url + "/v1/embeddings", {
                        "model": cfg["alias"], "input": (str(rep) + " " + prompt) * 4})
                    elapsed = time.perf_counter() - started
                    count = result["usage"]["prompt_tokens"]
                    if not result["data"][0]["embedding"] or count <= 0:
                        raise ValueError("Missing embedding")
                    if rep:
                        samples.append(dict(predicted_n=count, predicted_ms=elapsed*1000,
                                            predicted_per_second=count/elapsed))
                    continue
                result = request(url + "/v1/chat/completions", {
                    "model": cfg["alias"], "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0, "seed": 42, "max_tokens": args.tokens if rep else 32,
                    "chat_template_kwargs": {"enable_thinking": False}, "cache_prompt": False})
                if rep:
                    timings = result["timings"]
                    if n and profile.get("dspine") and not timings.get("draft_n_accepted"):
                        raise RuntimeError("No accepted DSpine tokens")
                    if timings["predicted_n"] < 32:
                        raise ValueError("short response")
                    samples.append(timings)
                    (OUT / f"{key}-{rep}.json").write_text(json.dumps(result, indent=2))
            return {"tps": round(statistics.median(t["predicted_per_second"] for t in samples), 2),
                    "samples": samples}
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=30)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--validate", type=Path)
    parser.add_argument("--quant", choices=["q5", "q4", "both"], default="both")
    parser.add_argument("--gpu", choices=list(wb.GPU_MODES), default="cuda0")
    parser.add_argument("--ctx", choices=["8", "16", "32", "64"], default="8")
    parser.add_argument("--draft", nargs="+", type=int, choices=range(16), default=[0, 15, 11, 7, 5, 3])
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--tokens", type=int, default=384)
    parser.add_argument("--port", type=int, default=18991)
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if args.validate:
        global_out = OUT / ("validation-" + str(time.time_ns()))
        global_out.mkdir()
        validate(args, global_out)
        return
    for profile in wb.CATALOG:
        if not profile.get("dspine") or (args.quant != "both" and not profile["id"].endswith(args.quant)):
            continue
        if not (wb.MODELS / profile["file"]).is_file():
            raise FileNotFoundError(profile["file"])
        for n in args.draft:
            row = {**vars(args), "quant": profile["id"][-2:], "draft": n}
            print("Starting", row, flush=True)
            try:
                row.update(run(profile, n, args))
            except Exception as exc:
                row["error"] = str(exc)
            with (OUT / "results.jsonl").open("a", encoding="utf8") as out:
                print(json.dumps(row), file=out)
            print(row.get("tps", row.get("error")), flush=True)


def validate(args, folder):
    global OUT
    seen = 0
    for c in wb.CATALOG:
        if not c.get("dspine") or not (wb.MODELS / c["file"]).exists():
            continue
        seen += 1
        n = c["draft_default"]
        speeds = []
        for label, exe in (("current", wb.DSPINE_EXE), ("candidate", args.validate)):
            OUT = folder / label
            OUT.mkdir(exist_ok=True)
            if wb.get_procs() or wb.mag_state(force=True).get("active"):
                raise RuntimeError("GPU busy")
            result = run(c, n, args, executable=exe)
            speeds.append(result["tps"])
            print(c["id"], label, result["tps"], "t/s", flush=True)
            if any(t["predicted_n"] != args.tokens for t in result["samples"]):
                raise ValueError("Incomplete response")
        if speeds[1] < .95 * speeds[0]:
            raise RuntimeError("Regression exceeds 5%")
    if not seen:
        raise RuntimeError("No compatible models")


if __name__ == "__main__":
    main()
