from pathlib import Path
import hashlib
import json
import re
import shutil
import threading
import time
import urllib.request
from urllib.parse import quote


lock = threading.RLock()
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
        with lock:
            job["running"] = False
            _schedule()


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
from http.client import HTTPException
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


_hash_cv = threading.Condition()
_hash_cache = {}
_hash_queue = {}
_hash_running = set()
_hash_thread = None


def _stamp(s):
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def _hash_one(key):
    path, stamp = key
    result = None
    try:
        h = hashlib.sha256()
        with path.open('rb') as stream:
            # Windows fstat and stat may report different ctime values.
            opened = _stamp(os.fstat(stream.fileno()))
            if opened[:4] != stamp[:4]:
                return
            while chunk := stream.read(4 * 1024 * 1024):
                h.update(chunk)
            if _stamp(os.fstat(stream.fileno())) == opened and _stamp(path.stat()) == stamp:
                result = h.hexdigest()
    except OSError:
        pass
    finally:
        with _hash_cv:
            _hash_running.discard(key)
            if len(_hash_cache) >= 16384:
                _hash_cache.pop(next(iter(_hash_cache)))
            _hash_cache[key] = result, time.monotonic()
            _hash_cv.notify_all()


def _hash_loop():
    while True:
        with _hash_cv:
            _hash_cv.wait_for(lambda: bool(_hash_queue))
            key = next(iter(_hash_queue))
            del _hash_queue[key]
            _hash_running.add(key)
        _hash_one(key)


def _local_sha(key, budget):
    # None budget is the blocking preflight. Queries share one small read budget.
    global _hash_thread
    while True:
        with _hash_cv:
            cached = _hash_cache.get(key)
            if cached:
                digest, when = cached
                if digest:
                    return digest
                if time.monotonic() - when < 3:
                    if budget is None:
                        raise ValueError('无法校验本地模型，请检查文件后重试')
                    return None
            if key in _hash_running:
                if budget is not None:
                    return None
                _hash_cv.wait()
                continue
            if budget is not None:
                if key[1][2] > budget[0] or time.monotonic() >= budget[1]:
                    _hash_queue[key] = True
                    if _hash_thread is None or not _hash_thread.is_alive():
                        _hash_thread = threading.Thread(target=_hash_loop, daemon=True)
                        _hash_thread.start()
                    _hash_cv.notify_all()
                    return None
                budget[0] -= key[1][2]
            _hash_queue.pop(key, None)
            _hash_running.add(key)
        _hash_one(key)


def _weight_name(name):
    return (isinstance(name, str) and name.lower().endswith('.gguf')
            and not library.AUX.search(Path(name).name)
            and all(re.fullmatch(r'[\w+()-][\w+(). -]*', s) and not s.endswith((' ', '.'))
                    and not re.fullmatch(r'CON|PRN|AUX|NUL|(?:COM|LPT)[0-9¹²³]',
                                         s.partition('.')[0].rstrip(), re.I)
                    for s in name.split('/')))


def _destinations(repo, name, info):
    if not _weight_name(name) or not re.fullmatch(r'[\w-][\w.-]*/[\w-][\w.-]*', repo, re.ASCII):
        raise ValueError('无效模型路径')
    base = Path(repo.replace('/', '__'))
    yield base / name
    rev = info['sha']
    if not re.fullmatch('[0-9a-f]{40}', rev):
        raise ValueError('无效仓库版本')
    for i in range(10000):
        yield base / ('rev-' + rev[:12] + (f'-{i}' if i else '')) / name
    raise ValueError('版本目录冲突过多')


def _occupied(root, first, parts):
    for directory in reversed(first.parents):
        p = root / directory
        if os.path.lexists(p) and (not library.plain(p) or not p.is_dir()):
            raise ValueError('目标目录不可用或包含链接')
    return any(os.path.lexists(root / first.with_name(Path(f).name)) for f in parts)


def target_rel(repo, name, info, root):
    parts = library.parts(name)
    if not parts:
        raise ValueError('无效首分片')
    for first in _destinations(repo, name, info):
        if not _occupied(root, first, parts):
            return first


def _variant_rows(info, root, catalog, repo, selected=None):
    remote = {}
    for item in info['siblings']:
        name = item.get('rfilename')
        digest = (item.get('lfs') or {}).get('sha256')
        if not _weight_name(name) or not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
            continue
        size = int(item['size'])
        if size > 0:
            remote[name] = size, digest

    by_sizes = {}
    names = set()
    seen = set()
    def index(rel):
        if rel in seen or rel.is_absolute() or rel.drive or '..' in rel.parts:
            return
        seen.add(rel)
        group = library.parts(rel.as_posix())
        if not group:
            return
        paths = [root / f for f in group]
        try:
            if any(not library.plain(root / d) for d in reversed(rel.parents)):
                return
            keys = []
            for p in paths:
                if not library.plain(p) or not p.is_file():
                    return
                if not keys:
                    names.add(p.name.casefold())
                keys.append((p, _stamp(p.stat())))
        except FileNotFoundError:
            return
        sizes = tuple(k[1][2] for k in keys)
        by_sizes.setdefault(sizes, []).append(keys)

    for row in list(catalog):
        index(Path(row['file']))
    groups = {}
    for name in remote if selected is None else (selected,):
        parts = library.parts(name)
        if not parts or not all(f in remote for f in parts):
            continue
        occupied = False
        for first in _destinations(repo, name, info):
            if not _occupied(root, first, parts):
                break
            occupied = True
            index(first)
        groups[name] = parts, occupied

    budget = [4 * 1024 * 1024, time.monotonic() + 0.04] if selected is None else None
    for name, (parts, occupied) in groups.items():
        sizes = tuple(remote[f][0] for f in parts)
        hashes = tuple(remote[f][1] for f in parts)
        installed = checking = False
        for keys in by_sizes.get(sizes, ()):
            pending = False
            for key, expected in zip(keys, hashes):
                digest = _local_sha(key, budget)
                if digest is None:
                    pending = True
                elif digest != expected:
                    break
            else:
                if pending or any(_stamp(p.stat()) != stamp for p, stamp in keys):
                    checking = True
                    continue
                installed = True
                checking = False
                break
        if selected is not None and checking:
            raise ValueError('本地文件已变化，请重新校验')
        same_name = occupied or Path(name).name.casefold() in names
        yield dict(file=name, size=sum(sizes), count=len(parts), installed=installed,
                   checking=checking, update=same_name and not installed and not checking,
                   identity=':'.join(hashes))


def variants(info, root, catalog, repo):
    yield from _variant_rows(info, root, catalog, repo)


def verify_variant(info, root, catalog, repo, name):
    """Run in the transfer worker before network I/O. Reject installed rows."""
    row = next(_variant_rows(info, root, catalog, repo, name), None)
    if row is None or not name:
        raise ValueError('无效模型或分片不完整')
    return row




def _safe_parents(root, rel):
    p = root / rel
    if not p.resolve().is_relative_to(root.resolve()):
        raise ValueError('目标超出模型库')
    for parent in p.parents:
        if parent == root:
            break
        if os.path.lexists(parent) and not library.plain(parent):
            raise ValueError('目标包含目录链接')
    return p


def safe_target(root, rel):
    p = _safe_parents(root, rel)
    if os.path.lexists(p):
        raise ValueError('目标已存在或分片不完整，请检查模型库')
    return p


_root = None
_tasks = {}
_active = None
_revision = 0
_QUEUE = '.tmp-hf-queue'


def _directory(root):
    directory = root / _QUEUE
    if os.path.lexists(directory) and (not library.plain(directory) or not directory.is_dir()):
        raise ValueError('下载缓存目录无效')
    return directory


def _error(exc):
    return str(exc) if isinstance(exc, ValueError) else type(exc).__name__ + ': ' + str(exc)[:180]


class Transfer:
    def __init__(self, root, data, refresh=None):
        self.root = root
        self.data = data
        self.refresh = refresh
        self.stop = threading.Event()
        self.stage = _directory(root) / data['id']
        self.names = library.parts(data['file'])
        self.hashes = data['identity'].split(':')
        self.sizes = data['sizes']
        first = Path(data['target'])
        if (not re.fullmatch(r'[\w-][\w.-]*/[\w-][\w.-]*', data['repo'], re.ASCII)
                or not re.fullmatch('[0-9a-f]{40}', data['sha'])
                or not self.names or len(self.names) != len(self.hashes) or len(self.names) != len(self.sizes)
                or any(not re.fullmatch('[0-9a-f]{64}', h) for h in self.hashes)
                or any(type(n) is not int or n <= 0 for n in self.sizes)
                or not _weight_name(data['file']) or not isinstance(data['owner'], str)
                or first.parts[:1] != (data['repo'].replace('/', '__'),)
                or first.anchor or '..' in first.parts or first.name != Path(self.names[0]).name
                or any(not n.lower().endswith('.gguf') or ':' in n or '\\' in n for n in self.names)):
            raise ValueError('下载任务元数据无效')
        self.rels = [first.with_name(Path(n).name) for n in self.names]
        self.parts = [self.stage / f'{i}.part' for i in range(len(self.names))]
        self.view = {k: data[k] for k in ('id', 'repo', 'file', 'sha', 'owner', 'identity')}
        self.view.update(total=sum(self.sizes), received=0, percent=0, state='paused', phase='已暂停',
                         error=None, finishing=False, cancelling=False)

    def save(self):
        temp = self.stage / 'task.new'
        temp.unlink(missing_ok=True)
        with temp.open('x', encoding='utf8') as out:
            json.dump(self.data, out, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
        temp.replace(self.stage / 'task.json')

    def check(self):
        if self.stop.is_set():
            raise Cancelled()

    def update(self, **fields):
        with lock:
            self.check()
            self.view.update(fields)
            job.update(fields)

    def measure(self):
        if not library.plain(self.stage) or not library.plain(_directory(self.root)):
            raise ValueError('下载缓存目录无效')
        lengths = []
        for part in self.parts:
            if os.path.lexists(part) and (not library.plain(part) or not part.is_file() or part.stat().st_nlink > 1):
                raise ValueError('下载缓存文件无效')
            lengths.append(part.stat().st_size if part.exists() else 0)
        self.lengths = lengths
        self.received = sum(min(a,b) for a,b in zip(lengths, self.sizes))
        with lock:
            self.view.update(self.progress())

    def progress(self):
        return dict(received=self.received, percent=round(100*self.received/self.view['total'], 1))

    def read_range(self, i, url):
        part, size, offset = self.parts[i], self.sizes[i], self.lengths[i]
        headers = {'Range': f'bytes={offset}-'} if offset else {}
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=20) as response:
            self.check()
            end = size
            if response.status == 206:
                m = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', response.headers.get('Content-Range', ''))
                if not m or int(m[1]) != offset or int(m[3]) != size or not offset <= int(m[2]) < size:
                    raise ValueError('下载分段位置异常')
                end = int(m[2])+1
            elif response.status == 200:
                # Some mirrors ignore Range. Preserve the existing file on failure.
                if offset:
                    with part.open('rb') as prefix:
                        remaining = offset
                        while remaining:
                            self.check()
                            chunk = response.read(min(1024*1024, remaining))
                            if not chunk:
                                raise OSError('下载中断')
                            if prefix.read(len(chunk)) != chunk:
                                raise ValueError('服务器未支持续传且内容已变化，请取消后重新下载')
                            remaining -= len(chunk)
            else:
                raise ValueError('下载响应异常')
            length = response.headers.get('Content-Length')
            expected_length = size if response.status == 200 else end-offset
            if length is not None and int(length) != expected_length:
                raise ValueError('下载分段长度异常')
            with part.open('ab' if offset else 'wb') as stream:
                self.received += offset-self.lengths[i]
                self.lengths[i] = offset
                while offset < end:
                    self.check()
                    chunk = response.read(min(1024*1024, end-offset))
                    if not chunk:
                        raise OSError('下载中断')
                    stream.write(chunk)
                    offset += len(chunk)
                    self.lengths[i] = offset
                    self.received += len(chunk)
                    self.update(**self.progress())
                stream.flush()
                os.fsync(stream.fileno())

    def fetch(self, i):
        name, part, size = self.names[i], self.parts[i], self.sizes[i]
        url = f"https://huggingface.co/{self.data['repo']}/resolve/{self.data['sha']}/{quote(name)}"
        label = f'{i+1}/{len(self.names)}'
        self.update(phase='下载中 '+label, filename=Path(name).name)
        if self.lengths[i] > size:
            part.rename(part.with_suffix(f'.bad-{time.time_ns()}'))
            self.measure()
        retries = 0
        while self.lengths[i] < size:
            self.check()
            try:
                self.read_range(i, url)
            except (OSError, HTTPException):
                self.check()
                if retries >= 3:
                    raise
                self.stop.wait(2**retries)
                retries += 1
                self.check()
                self.measure()
        self.update(phase='校验中 '+label)
        digest = hashlib.sha256()
        with part.open('rb') as stream:
            while chunk := stream.read(4*1024*1024):
                self.check()
                digest.update(chunk)
        if digest.hexdigest() != self.hashes[i]:
            part.rename(part.with_suffix(f'.bad-{time.time_ns()}'))
            raise ValueError(f'{name} SHA256 校验失败，继续时将重新下载该分片')

    def rollback(self):
        # File IDs survive a same-volume rename. Never reclaim unrelated files.
        ids = self.data.get('publishing')
        if ids is None:
            return
        if not isinstance(ids, list) or len(ids) != len(self.parts):
            raise ValueError('入库恢复记录无效')
        for i, (part, rel, expected) in enumerate(zip(self.parts, self.rels, ids)):
            dest = self.root / rel
            if os.path.lexists(part) or not os.path.lexists(dest):
                continue
            _safe_parents(self.root, rel)
            if not library.plain(dest) or not dest.is_file() or dest.stat().st_size != self.sizes[i]:
                raise ValueError('入库文件已变化，无法自动回退：'+str(rel))
            # Virtual filesystems may expose zero or path-dependent file IDs.
            if not expected or dest.stat().st_ino != expected:
                before = _stamp(dest.stat())
                digest = hashlib.sha256()
                with dest.open('rb') as source:
                    while chunk := source.read(4*1024*1024):
                        digest.update(chunk)
                if digest.hexdigest() != self.hashes[i] or before != _stamp(dest.stat()):
                    raise ValueError('入库文件已变化，无法自动回退：'+str(rel))
            if os.path.lexists(part):
                raise ValueError('入库文件已变化，无法自动回退：'+str(rel))
            dest.rename(part)
        del self.data['publishing']
        self.save()

    def publish(self):
        self.update(finishing=True, phase='正在入库')
        self.data['publishing'] = [p.stat().st_ino for p in self.parts]
        self.save()
        try:
            for part, rel in reversed(list(zip(self.parts, self.rels))):
                dest = safe_target(self.root, rel)
                dest.parent.mkdir(parents=True, exist_ok=True)
                part.rename(dest)
            self.refresh()
            (self.stage / 'task.json').unlink()
        except Exception:
            self.rollback()
            try:
                self.refresh()
            except Exception:
                pass
            raise
        try:
            for damaged in self.stage.glob('*.bad-*'):
                if re.fullmatch(r'[0-9]+[.]bad-[0-9]+', damaged.name):
                    damaged.rename(self.stage.parent / (self.data['id']+'-'+damaged.name))
            self.stage.rmdir()
        except OSError:
            pass

    def cleanup(self):
        if not library.plain(self.stage) or not library.plain(_directory(self.root)):
            raise ValueError('下载缓存目录无效')
        self.rollback()
        for damaged in self.stage.glob('*.bad-*'):
            if re.fullmatch(r'[0-9]+[.]bad-[0-9]+', damaged.name):
                damaged.unlink()
        for part in self.parts:
            part.unlink(missing_ok=True)
        (self.stage / 'task.new').unlink(missing_ok=True)
        (self.stage / 'task.json').unlink(missing_ok=True)
        try:
            self.stage.rmdir()
        except OSError:
            pass

    def run(self):
        global _active, _revision
        error = None
        complete = False
        try:
            self.rollback()
            self.measure()
            for rel in self.rels:
                safe_target(self.root, rel)
            if shutil.disk_usage(self.root).free < self.view['total'] - self.received:
                raise ValueError('模型库磁盘空间不足')
            for i in range(len(self.names)):
                self.check()
                self.fetch(i)
            self.publish()
            complete = True
        except Cancelled:
            pass
        except Exception as exc:
            error = _error(exc)
        with lock:
            if self.view['cancelling']:
                try:
                    self.cleanup()
                    error = None
                except Exception as exc:
                    error = _error(exc)
            if complete or (self.view['cancelling'] and not error):
                del _tasks[self.data['id']]
                if complete:
                    _revision += 1
            else:
                try:
                    self.measure()
                except Exception as exc:
                    error = _error(exc)
                self.view.update(state='failed' if error else 'paused', phase='失败' if error else '已暂停',
                                 finishing=False, cancelling=False, error=error)
            _active = None
            job.clear()
            job['running'] = False
            _schedule()


def _schedule():
    global _active
    if job.get('running'):
        return
    for task in _tasks.values():
        if task.view['state'] != 'queued':
            continue
        _active = task
        task.view.update(state='running', phase='准备中')
        job.clear()
        job.update(task.view, running=True, online=True, paused=False)
        try:
            threading.Thread(target=task.run, daemon=True).start()
            return
        except RuntimeError as exc:
            task.view.update(state='failed', phase='失败', error=_error(exc))
            _active = None
            job.clear()
            job['running'] = False


def _load(root):
    global _root
    if root == _root:
        return
    if _active or any(t.view['state'] == 'queued' for t in _tasks.values()):
        raise ValueError('模型库正在下载，暂不能切换')
    directory = _directory(root)
    loaded = []
    for stage in directory.iterdir() if directory.exists() else ():
        if not re.fullmatch('[0-9a-f]{32}', stage.name) or not library.plain(stage) or not stage.is_dir():
            continue
        record = stage / 'task.json'
        if not record.is_file() or not library.plain(record):
            continue
        try:
            data = json.loads(record.read_text(encoding='utf8'))
            if data['id'] != stage.name:
                continue
            task = Transfer(root, data)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
            continue
        try:
            task.rollback()
            task.measure()
        except (OSError, ValueError) as exc:
            task.view.update(state='failed', phase='恢复失败', error=_error(exc))
        loaded.append(task)
    _tasks.clear()
    for task in sorted(loaded, key=lambda t: t.data.get('created', 0)):
        _tasks[task.data['id']] = task
    _root = root


def snapshot(root):
    with lock:
        _load(Path(root).resolve())
        result = job.copy()
        result.update(tasks=[t.view.copy() for t in _tasks.values()], revision=_revision,
                      running=bool(job.get('running')))
        return result


def _control(action, key, refresh):
    task = _tasks.get(key)
    if not task or task.view['finishing'] or task.view['cancelling']:
        raise ValueError('下载任务已变化')
    if action == 'resume':
        if task.view['state'] not in ('paused', 'failed'):
            raise ValueError('任务尚未暂停')
        task.stop.clear()
        task.refresh = refresh
        task.view.update(state='queued', phase='排队中', error=None)
        _tasks[key] = _tasks.pop(key)
        _schedule()
    elif task is _active:
        task.stop.set()
        cancel = action == 'cancel'
        task.view.update(cancelling=cancel, phase='正在清理' if cancel else '正在暂停')
        job.update(task.view, paused=not cancel)
    elif action == 'cancel':
        task.cleanup()
        del _tasks[key]
    elif task.view['state'] == 'queued':
        task.view.update(state='paused', phase='已暂停')
    elif task.view['state'] != 'paused':
        raise ValueError('任务未在下载')
    return dict(ok=True, id=key)


def online(payload, root, catalog, refresh):
    action = payload.get('action')
    try:
        root = Path(root).resolve()
        if action in ('pause', 'resume', 'cancel'):
            with lock:
                _load(root)
                return _control(action, payload.get('id'), refresh)
        repo = payload.get('repo')
        info = manifest(repo)
        rows = list(variants(info, root, catalog, repo))
        if action == 'variants':
            return dict(ok=True, rows=rows, sha=info['sha'])
        row = next((r for r in rows if r['file'] == payload.get('file')), None)
        if action != 'online' or not row or payload.get('sha') != info['sha']:
            raise ValueError('仓库已变化，请重新展开')
        if row.get('checking'):
            raise ValueError('本地模型校验中，请稍后重试')
        if row['installed']:
            raise ValueError('该版本已下载')
        name = row['file']
        items = {s['rfilename']: s for s in info['siblings']}
        sizes = [int(items[f]['size']) for f in library.parts(name)]
        with lock:
            _load(root)
            if any(t.data['identity'] == row['identity'] for t in _tasks.values()):
                raise ValueError('相同模型已在下载列表中')
            target = target_rel(repo, name, info, root)
            key = uuid.uuid4().hex
            task = Transfer(root, dict(id=key, created=time.time_ns(), repo=repo, file=name,
                            owner=payload.get('owner', ''), sha=info['sha'], identity=row['identity'],
                            sizes=sizes, target=str(target)), refresh)
            for rel in task.rels:
                safe_target(root, rel)
            task.stage.mkdir(parents=True)
            task.save()
            task.view.update(state='queued', phase='排队中')
            _tasks[key] = task
            _schedule()
            return dict(ok=True, id=key)
    except (OSError, HTTPException, ValueError, KeyError, TypeError) as exc:
        return dict(ok=False, error=_error(exc))
