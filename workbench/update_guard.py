"""Verified GitHub upgrades. The old process supervises the new one until healthy."""
import hashlib
import http.client
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

REPO = 'ameris1pig/llama-workbench'
LIMIT = 16 * 1024 * 1024
VERSION = re.compile(r'[0-9]+\.[0-9]+\.[0-9]+')
ROOT_FILES = ('info.md', '启动控制台.bat', '生成局域网入口.cmd')
PUBLIC_FILES = (
    "CHANGELOG.md",
    "LanClient.cs",
    "access.py",
    "bench_all.py",
    "bench_catalog.py",
    "bench_contexts.py",
    "bench_dspine.py",
    "bench_fallback.py",
    "build-dspine.cmd",
    "engine_storage.py",
    "engine_versions.py",
    "fix-lan-ADMIN.bat",
    "index.html",
    "lan_tls.py",
    "make_client.py",
    "model_download.py",
    "model_library.py",
    "open-lan.bat",
    "performance.py",
    "server.py",
    "start-workbench.bat",
    "strata-template.json",
    "update_guard.py",
    "version.json",
)



NAMES = tuple('workbench/' + n for n in PUBLIC_FILES) + ROOT_FILES
META = 'workbench/version.json'


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def release(body):
    tag = body.get('tag_name', '')
    require(tag.startswith('v') and VERSION.fullmatch(tag[1:]) and not body.get('draft')
            and not body.get('prerelease'), '不是受支持的正式版本')
    name = 'Workbench-Console-' + tag[1:] + '.zip'
    url = f'https://github.com/{REPO}/releases/download/{tag}/{name}'
    assets = [a for a in body.get('assets', []) if a.get('name') == name]
    require(len(assets) == 1 and assets[0].get('browser_download_url') == url,
            '缺少唯一匹配的官方控制台升级包')
    asset = assets[0]
    digest = asset.get('digest') or ''
    require(re.fullmatch('sha256:[0-9a-f]{64}', digest), 'GitHub 未提供有效的 SHA-256')
    require(0 < asset.get('size', 0) <= LIMIT, '升级包大小异常')
    return dict(tag=tag, latest=tag[1:], zip=url, digest=digest[7:], size=asset['size'],
                url=f'https://github.com/{REPO}/releases/tag/{tag}')


def download(info):
    req = urllib.request.Request(info['zip'], headers={'User-Agent': 'llama-workbench'})
    with urllib.request.urlopen(req, timeout=60) as response:
        data = response.read(info['size'] + 1)
    require(len(data) == info['size'] and sha(data) == info['digest'], '升级包长度或 SHA-256 校验失败')
    return unpack(data, info['latest'])


def unpack(data, target):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        require(len(names) == len(set(names)) and set(names) == set(NAMES) | {'README-升级.txt'},
                '升级包文件不符合白名单，已取消')
        require(sum(e.file_size for e in archive.infolist()) <= 4 * LIMIT, '解压大小异常')
        plan = {n: archive.read(n) for n in NAMES}
    meta = json.loads(plan[META])
    require(meta.get('version') == target and meta.get('github') == 'https://github.com/' + REPO,
            '版本或来源不符')
    for name, content in plan.items():
        require(content, '升级包包含空文件：' + name)
        if name.endswith('.py'):
            compile(content, name, 'exec')
    return plan


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix='.wb-')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def write_json(path, obj):
    atomic(path, json.dumps(obj, ensure_ascii=False).encode())


def read(path):
    return json.loads(path.read_bytes())


def plain(path):
    if path.is_symlink() or path.exists():
        require(not path.is_symlink() and not (getattr(path.lstat(), 'st_file_attributes', 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT), '拒绝重定向路径：' + path.name)


def state(root):
    store = root / 'workbench' / '.update-online'
    plain(store)
    result = {}
    for key in ('last', 'result'):
        p = store / (key + '.json')
        if p.is_file():
            result[key] = read(p)
    result['pending'] = (store / 'pending.json').exists()
    return result


def prepare(root, current, info=None):
    plain(root / 'workbench')
    store = root / 'workbench' / '.update-online'
    status = state(root)
    require(not status['pending'], '上次升级未完成，请先检查 .update-online 备份和日志')
    require(read(root / META)['version'] == current, '运行版与磁盘版本不同，请先重启')
    if info is not None:
        plan, target = download(info), info['latest']
    else:
        last = status.get('last', {})
        require(last.get('new') == current and re.fullmatch('[0-9]+', last.get('id', '')), '无可用恢复点')
        plan, target = restore_plan(store / last['id']), last['old']
    folder = store / str(time.time_ns())
    records = {}
    for name in NAMES:
        dst = root / name
        plain(dst)
        data = dst.read_bytes() if dst.exists() else None
        if info is None:
            require((sha(data) if data is not None else None) == last['after'][name],
                    '升级后文件有改动，取消覆盖：' + name)
        if data is not None:
            atomic(folder / name, data)
        records[name] = sha(data) if data is not None else None
    marker = dict(id=folder.name, old=current, new=target,
                  after={n: sha(b) if b is not None else None for n,b in plan.items()})
    write_json(folder / 'manifest.json', records)
    return store, folder, plan, marker


def restore_plan(folder):
    plain(folder)
    records = read(folder / 'manifest.json')
    require(set(records) == set(NAMES), '备份清单异常')
    plan = {}
    for name, checksum in records.items():
        data = (folder / name).read_bytes() if checksum is not None else None
        require(data is None or sha(data) == checksum, '备份损坏：' + name)
        plan[name] = data
    return plan


def install(root, plan):
    for name in sorted(plan, key=lambda n: n == META):
        dst = root / name
        plain(dst)
        if plan[name] is None:
            dst.unlink(missing_ok=True)
        else:
            atomic(dst, plan[name])


def healthy(port, pid, version):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=1)
    try:
        conn.request('GET', '/api/health')
        r = conn.getresponse()
        h = json.loads(r.read(32768))
        return r.status == 200 and isinstance(h, dict) and h.get('ok') is True and h.get('pid') == pid and h.get('version') == version
    except (ValueError, OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def launch(root, port, version, timeout=50):
    wb = root / 'workbench'
    log = root / 'logs/workbench/update-start.log'
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('ab') as out:
        proc = subprocess.Popen([sys.executable, '-B', str(wb / 'server.py'), str(port)], cwd=wb,
                                stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        deadline = time.monotonic() + timeout
        streak = 0
        while time.monotonic() < deadline and proc.poll() is None:
            streak = streak + 1 if healthy(port, proc.pid, version) else 0
            if streak >= 3 and proc.poll() is None:
                return proc
            time.sleep(1)
        raise RuntimeError('启动验证未通过：' + version)
    except BaseException:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)
        raise


def switch(root, port, prepared, rollback=False):
    store, folder, plan, marker = prepared
    pending = store / 'pending.json'
    result = dict(old=marker['old'], new=marker['new'], time=int(time.time()), action='restore' if rollback else 'update')
    try:
        install(root, plan)
        proc = launch(root, port, marker['new'])
    except Exception as error:
        result.update(ok=False, error=str(error))
        try:
            install(root, restore_plan(folder))
            proc = launch(root, port, marker['old'])
            result['recovered'] = True
        except Exception as recovery:
            result.update(recovered=False, recovery_error=str(recovery))
            write_json(store / 'result.json', result)
            raise
    else:
        result['ok'] = True
        if rollback:
            (store / 'last.json').unlink(missing_ok=True)
        else:
            write_json(store / 'last.json', marker)
    write_json(store / 'result.json', result)
    pending.unlink(missing_ok=True)
    return proc
