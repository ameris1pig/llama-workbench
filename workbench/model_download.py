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


def download(path, root, metadata, transfer=None):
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
        if transfer: transfer.check()
        offset = part.stat().st_size if part.exists() else 0
        if offset == size:
            break
        if offset > size:
            raise ValueError("临时文件大小异常")
        if shutil.disk_usage(path.parent).free < size - offset:
            raise ValueError("模型库磁盘空间不足")
        try:
            request = urllib.request.Request(url, headers={"Range": f"bytes={offset}-"} if offset else {})
            with urllib.request.urlopen(request, timeout=20 if transfer else 90) as response:
                if response.status == 206:
                    if not response.headers.get("Content-Range", "").startswith(f"bytes {offset}-"):
                        raise ValueError("下载分段位置异常")
                else:
                    offset = 0
                with part.open("ab" if offset else "wb") as stream:
                    while chunk := response.read(1024 * 1024):
                        if transfer: transfer.check()
                        stream.write(chunk)
                        offset += len(chunk)
                        if transfer: transfer.progress(offset)
                        else: job["percent"] = int(100 * offset / size)
            if offset == size:
                break
        except OSError:
            if attempt == 3:
                raise
            if transfer: transfer.cancel.wait(2 ** attempt)
            else: time.sleep(2 ** attempt)
    if part.stat().st_size != size:
        raise ValueError("下载中断，点击下载可续传")
    job["phase"] = "校验中"
    digest = hashlib.sha256()
    with part.open("rb") as stream:
        while chunk := stream.read(4 * 1024 * 1024):
            if transfer: transfer.check()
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


# Online weights use a private staging directory until every shard verifies.
import os
import tempfile
import uuid
import model_library as library


class Cancelled(Exception):
    pass


def manifest(repo):
    if not isinstance(repo, str) or not re.fullmatch(r'[\w-][\w.-]*/[\w-][\w.-]*', repo, re.ASCII):
        raise ValueError('仓库名无效')
    with urllib.request.urlopen('https://huggingface.co/api/models/'+repo+'?blobs=true', timeout=25) as r:
        info = json.load(r)
    if not re.fullmatch('[0-9a-f]{40}', info['sha']):
        raise ValueError('无效仓库版本')
    return info


def variants(info, root, catalog, repo):
    local = set()
    for row in list(catalog):
        for rel in library.parts(row['file']):
            p = root / rel
            if p.is_file():
                local.add((p.name.casefold(), p.stat().st_size))
    files = {}
    for item in info['siblings']:
        name = item['rfilename']
        if (not name.lower().endswith('.gguf') or library.AUX.search(Path(name).name)
                or any(not re.fullmatch(r'[\w+()-][\w+(). -]*', s) or s.endswith((' ', '.'))
                       or Path(s).is_reserved() for s in name.split('/'))
                or not re.fullmatch('[a-f0-9]{64}', (item.get('lfs') or {}).get('sha256',''))):
            continue
        files[name] = int(item['size'])
    for name in files:
        parts = library.parts(name)
        if not parts or not all(f in files for f in parts):
            continue
        target = root / repo.replace('/', '__')
        present = all((Path(f).name.casefold(), files[f]) in local or
                      ((target/f).is_file() and (target/f).stat().st_size == files[f]) for f in parts)
        yield dict(file=name, size=sum(files[f] for f in parts), count=len(parts), installed=present)


def safe_target(root, rel):
    p = root / rel
    if not p.resolve().is_relative_to(root.resolve()):
        raise ValueError('目标超出模型库')
    for parent in p.parents:
        if parent == root:
            break
        if parent.exists() and not library.plain(parent):
            raise ValueError('目标包含目录链接')
    if os.path.lexists(p):
        raise ValueError('目标已存在或分片不完整，请检查模型库')
    return p


class Transfer:
    def __init__(self):
        self.gate = threading.Event()
        self.gate.set()
        self.cancel = threading.Event()
        self.done = 0

    def check(self):
        self.gate.wait()
        if self.cancel.is_set():
            raise Cancelled()

    def progress(self, n):
        job['received'] = self.done+n
        job['percent'] = round(100*job['received']/job['total'], 1)

    def run(self, root, repo, name, info, refresh):
        error = None
        try:
            if shutil.disk_usage(root).free < job['total']:
                raise ValueError('模型库磁盘空间不足')
            rels = [Path(repo.replace('/', '__')) / f for f in library.parts(name)]
            for rel in rels:
                safe_target(root, rel)
            with tempfile.TemporaryDirectory(dir=root, prefix='.tmp-hf-') as tmp:
                stage = Path(tmp)
                for i, rel in enumerate(rels, 1):
                    self.check()
                    job.update(phase=f'下载中 {i}/{len(rels)}', filename=rel.name)
                    download(stage/rel, stage, {repo:info}, self)
                    self.done += (stage/rel).stat().st_size
                while True:
                    self.check()
                    with lock:
                        if self.gate.is_set():
                            self.check()
                            job.update(finishing=True, phase='正在入库')
                            break
                linked = []
                try:
                    for rel in reversed(rels):
                        dest = safe_target(root, rel)
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        os.link(stage/rel, dest)
                        linked.append(dest)
                except Exception:
                    for dest in linked:
                        dest.unlink()
                    raise
            refresh()
        except Cancelled:
            pass
        except Exception as exc:
            error = str(exc) if isinstance(exc, ValueError) else type(exc).__name__+': '+str(exc)[:140]
        finally:
            with lock:
                if self.cancel.is_set() and not error:
                    job.clear()
                else:
                    job.update(running=False, paused=False, phase='失败' if error else '完成', error=error)


_active = None


def online(payload, root, catalog, refresh):
    global _active
    action = payload.get('action')
    try:
        if action in ('pause','resume','cancel'):
            with lock:
                if not job.get('online') or job.get('id') != payload.get('id') or not job.get('running') or job.get('finishing') or job.get('cancelling'):
                    raise ValueError('下载任务已变化')
                if action == 'cancel':
                    _active.cancel.set()
                    job.update(cancelling=True, phase='正在清理')
                job['paused'] = action == 'pause'
                if job['paused']:
                    _active.gate.clear()
                else:
                    _active.gate.set()
                return dict(ok=True)
        repo = payload.get('repo')
        info = manifest(repo)
        rows = list(variants(info, root, catalog, repo))
        if action == 'variants':
            return dict(ok=True, rows=rows, sha=info['sha'])
        row = next((r for r in rows if r['file']==payload.get('file')), None)
        if action != 'online' or not row or payload.get('sha') != info['sha']:
            raise ValueError('仓库已变化，请重新展开')
        if row['installed']:
            raise ValueError('该版本已下载')
        with lock:
            if job.get('running'):
                raise ValueError('已有下载任务，请先完成或取消')
            _active = Transfer()
            job.clear()
            job.update(online=True, id=uuid.uuid4().hex, repo=repo, file=row['file'], total=row['size'],
                       received=0, percent=0, running=True, phase='准备中')
            threading.Thread(target=_active.run, args=(root,repo,row['file'],info,refresh), daemon=True).start()
            return dict(ok=True)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return dict(ok=False, error=str(exc) if isinstance(exc, ValueError) else '读取 Hugging Face 失败：'+str(exc)[:120])
