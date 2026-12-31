"""Local GGUF inventory. Only explicit refreshes walk the directory tree."""
import hashlib
import os
import re
import stat
from pathlib import Path

SPLIT = re.compile(r'(.+)-(\d{5})-of-(\d{5})\.gguf$', re.I)
AUX = re.compile(r'(?:^|[-_. ])(?:mmproj|dflash|dspine|draft|ple|engram|ngram|mtp|projector|clip|adapter|lora|vocab|tokenizer)(?:[-_. ]|$)', re.I)
ULTRA = 'strata/models/qwen4-35b-a3b/main/ultra/Ultra.gguf'


def plain(p):
    s = p.lstat()
    return not (stat.S_ISLNK(s.st_mode) or getattr(s, 'st_file_attributes', 0) & 0x400)


def parts(name):
    m = SPLIT.fullmatch(name)
    if not m:
        return [name]
    if int(m[2]) != 1 or not 1 <= int(m[3]) <= 4096:
        return []
    return [f'{m[1]}-{i:05}-of-{m[3]}{name[-5:]}' for i in range(1, int(m[3])+1)]


def scan(root, profiles, reserved=()):
    files = {}
    def fail(exc):
        raise exc
    for folder, dirs, names in os.walk(root, onerror=fail):
        parent = Path(folder)
        # strata/ 是引擎自带权重包，由正式条目的 Strata 模板使用，不能再生成一条模型。
        dirs[:] = [d for d in dirs if not d.startswith('.') and plain(parent/d)
                   and not (parent == root and d.lower() == 'strata')]
        for name in names:
            if name.startswith('.') or not name.lower().endswith('.gguf'):
                continue
            p = parent/name
            if plain(p) and p.is_file() and p.stat().st_size:
                files[p.relative_to(root).as_posix()] = p.stat().st_size
    known = {c['file']: c for c in profiles}
    aux = {c.get(k) for c in profiles for k in ('mmproj','draft','ple')}
    ports = set(reserved) | {c['port'] for c in profiles}
    result = []
    for name in sorted(files, key=str.casefold):
        path = Path(name)
        if name in aux or (name not in known and AUX.search(path.name)):
            continue
        chunks = parts(name)
        if not chunks or not all(f in files for f in chunks):
            continue
        if name in known:
            c = dict(known[name])
        else:
            key = hashlib.sha256(name.encode()).hexdigest()[:12]
            port = 12000 + int(key, 16) % 20000
            while port in ports:
                port += 1
            ports.add(port)
            c = dict(id='local-'+key, alias='local-'+key, name=re.sub(r'-00001-of-\d{5}$','',path.stem),
                     port=port, file=name, ctx=8192, max_ctx=8192, vision=False, role='本地 GGUF',
                     engines=['llamacpp'], extra=['-ngl','999','-fa','on','--jinja','-np','1'])
        c['_parts'] = chunks
        c['_bytes'] = sum(files[f] for f in chunks)
        result.append(c)
    order = {name:i for i,name in enumerate(known)}
    return sorted(result, key=lambda c: order.get(c['file'],len(order)))


def owned(c):
    return set(c['_parts']) | {c[k] for k in ('draft','ple','mmproj') if c.get(k)}


def plan(root, rows, mid):
    target = next((c for c in rows if c['id'] == mid), None)
    if not target:
        raise ValueError('模型已变化，请刷新模型库')
    shared = {f.casefold() for c in rows if c is not target for f in owned(c)}
    files, identity = [], []
    root = root.resolve(strict=True)
    for name in sorted(owned(target)):
        if name.casefold() in shared:
            if name in target['_parts']:
                raise ValueError('主权重正由其他模型共用')
            continue
        p = root/name
        if not p.is_file() and name not in target['_parts']:
            continue
        if (not p.is_relative_to(root) or p.suffix.lower() != '.gguf' or ':' in name
                or p.resolve(strict=True) != p or not plain(p) or not p.is_file()):
            raise ValueError('拒绝删除链接或模型库外文件')
        s = p.stat()
        files.append(p)
        identity.append((str(p),s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns))
    return files, hashlib.sha256(repr((mid,identity)).encode()).hexdigest()
