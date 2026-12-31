from pathlib import Path
import hashlib
import json
import re
import shutil
import threading
import time
import urllib.request
from urllib.parse import quote


lock = threading.Lock()
job = {}


def files(model, main):
    if model["id"] == "qwen4-35b-a3b-mag-iq3":
        yield main
        yield main.parent / "ngram" / "Qwen4-35B-A3B-ngram-Q8_0.gguf"
        yield main.parent / "mmproj-Qwen4-35B-A3B-BF16.gguf"
        return
    for field in ("file", "draft", "ple", "mmproj"):
        if not model.get(field):
            continue
        if field != "file" and len(main.parents) < 2:
            raise ValueError("无效模型目录")
        path = main if field == "file" else main.parents[len(Path(model["file"]).parts)-1] / model[field]
        match = re.search(r"-00001-of-(\d{5})\.gguf$", path.name)
        if match:
            for index in range(1, int(match[1]) + 1):
                yield path.with_name(path.name.replace("-00001-of-", f"-{index:05}-of-"))
        else:
            yield path


def missing(model, main):
    return [path for path in files(model, main) if not path.is_file()]


def download(path, root, metadata):
    path = path.resolve()
    directory, *relative = path.relative_to(root.resolve()).parts
    filename = "/".join(relative)
    owner, repo = directory.split("__", 1)
    repository = f"{owner}/{repo}"
    if repository not in metadata:
        url = f"https://huggingface.co/api/models/{repository}?blobs=true"
        with urllib.request.urlopen(url, timeout=40) as response:
            metadata[repository] = json.load(response)
    info = metadata[repository]
    artifact = next((item for item in info["siblings"] if item["rfilename"] == filename), None)
    if not artifact:
        candidates = [item for item in info["siblings"] if item["rfilename"].endswith("/" + filename)]
        if len(candidates) == 1:
            artifact = candidates[0]
    if not artifact:
        raise ValueError("仓库中未找到 " + filename)
    size = int(artifact["size"])
    expected = artifact["lfs"]["sha256"]
    url = f"https://huggingface.co/{repository}/resolve/{info['sha']}/{quote(artifact['rfilename'])}"
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".gguf.part")
    if part.is_symlink() or path.exists():
        raise ValueError("目标路径已存在或为链接")
    for attempt in range(4):
        offset = part.stat().st_size if part.exists() else 0
        if offset == size:
            break
        if offset > size:
            raise ValueError("临时文件大小异常")
        if shutil.disk_usage(path.parent).free < size - offset:
            raise ValueError("模型库磁盘空间不足")
        try:
            request = urllib.request.Request(url, headers={"Range": f"bytes={offset}-"} if offset else {})
            with urllib.request.urlopen(request, timeout=90) as response:
                if response.status == 206:
                    if not response.headers.get("Content-Range", "").startswith(f"bytes {offset}-"):
                        raise ValueError("下载分段位置异常")
                else:
                    offset = 0
                with part.open("ab" if offset else "wb") as stream:
                    while chunk := response.read(1024 * 1024):
                        stream.write(chunk)
                        offset += len(chunk)
                        job["percent"] = int(100 * offset / size)
            if offset == size:
                break
        except OSError:
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)
    if part.stat().st_size != size:
        raise ValueError("下载中断，点击下载可续传")
    job["phase"] = "校验中"
    digest = hashlib.sha256()
    with part.open("rb") as stream:
        while chunk := stream.read(4 * 1024 * 1024):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        part.rename(part.with_suffix(f".bad-{time.time_ns()}"))
        raise ValueError("校验失败，已隔离损坏的临时文件")
    part.rename(path)


def worker(paths, root):
    metadata = {}
    try:
        for index, path in enumerate(paths, 1):
            job.update(phase=f"{index}/{len(paths)}", filename=path.name, percent=0)
            download(path, root, metadata)
        job.update(phase="完成")
    except Exception as error:
        job.update(phase="失败", error=str(error) if isinstance(error, ValueError) else type(error).__name__)
    finally:
        job["running"] = False


def start(model, main, root):
    with lock:
        if job.get("running"):
            return dict(ok=False, error="已有模型正在下载")
        paths = missing(model, main)
        if not paths:
            return dict(ok=False, error="模型文件已齐全，请刷新页面")
        job.clear()
        job.update(id=model["id"], running=True, phase="准备中", percent=0)
        threading.Thread(target=worker, args=(paths, root), daemon=True).start()
        return dict(ok=True)
