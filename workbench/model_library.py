"""Local GGUF inventory. Only explicit refreshes walk the directory tree."""
from collections import defaultdict
import hashlib
import json
import os
import re
import stat
import struct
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


_GGUF_SKIP = 9  # ARRAY; other types packed below
_GGUF_SIZE = {0:1, 1:1, 2:2, 3:2, 4:4, 5:4, 6:4, 7:1, 10:8, 11:8, 12:8}


def _gguf_str(f):
    n = struct.unpack('<Q', f.read(8))[0]
    if n > 4096:
        f.seek(n, 1)
        return ''
    return f.read(n).decode('utf-8', 'replace')


def _gguf_skip(f, typ):
    if typ == 8:
        n = struct.unpack('<Q', f.read(8))[0]
        f.seek(n, 1)
        return
    if typ == 9:
        inner = struct.unpack('<I', f.read(4))[0]
        count = struct.unpack('<Q', f.read(8))[0]
        if count > 2_000_000:
            raise ValueError('gguf array too large')
        if inner == 8:
            for _ in range(count):
                n = struct.unpack('<Q', f.read(8))[0]
                f.seek(n, 1)
            return
        if inner == 9:
            for _ in range(min(count, 32)):
                _gguf_skip(f, 9)
            return
        size = _GGUF_SIZE.get(inner)
        if size is None:
            raise ValueError('gguf type')
        f.seek(size * count, 1)
        return
    size = _GGUF_SIZE.get(typ)
    if size is None:
        raise ValueError('gguf type')
    f.seek(size, 1)


def _gguf_val(f, typ):
    if typ == 4:
        return struct.unpack('<I', f.read(4))[0]
    if typ == 5:
        return struct.unpack('<i', f.read(4))[0]
    if typ == 10:
        return struct.unpack('<Q', f.read(8))[0]
    if typ == 11:
        return struct.unpack('<q', f.read(8))[0]
    if typ == 7:
        return bool(f.read(1)[0])
    if typ == 8:
        return _gguf_str(f)
    _gguf_skip(f, typ)
    return None


def read_gguf_info(path):
    """Read architecture and context_length from GGUF header. Offline, no full file load."""
    info = {}
    try:
        with open(path, 'rb') as f:
            if f.read(4) != b'GGUF':
                return info
            ver = struct.unpack('<I', f.read(4))[0]
            if ver < 2:
                return info
            f.read(8)
            n_kv = struct.unpack('<Q', f.read(8))[0]
            limit = f.tell() + 2_000_000
            for _ in range(min(int(n_kv), 256)):
                if f.tell() > limit:
                    break
                key = _gguf_str(f)
                typ = struct.unpack('<I', f.read(4))[0]
                if key in ('general.architecture', 'general.name', 'general.type') or key.endswith('.context_length'):
                    val = _gguf_val(f, typ)
                    if val is not None:
                        info[key] = val
                else:
                    _gguf_skip(f, typ)
                if 'general.architecture' in info and any(k.endswith('.context_length') for k in info):
                    if len(info) >= 2:
                        break
    except (OSError, struct.error, ValueError, IndexError):
        return {}
    return info


def _align_ctx(n):
    n = int(n)
    if n < 512:
        return 512
    if n > 1048576:
        return 1048576
    if n % 1024 == 0:
        return n
    return max(1024, (n // 1024) * 1024)


def _model_tokens(name):
    stem = re.sub(r'-00001-of-\d{5}$', '', Path(name).stem.casefold())
    stem = re.sub(r'(?:^|[-_. ])(?:ud[-_])?(?:i?q\d[\w_]*|bf16|f16|f32)$', '', stem)
    return tuple(t for t in re.split(r'[-_. ]+', stem) if t and t not in ('mmproj', 'projector'))


def pair_mmproj(rel, files):
    folder = Path(rel).parent
    identity = _model_tokens(rel)
    exact, generic, models = [], [], []
    candidates = 0
    for name in files:
        p = Path(name)
        if p.parent != folder:
            continue
        if re.search(r'(?:^|[-_. ])(?:mmproj|projector)(?:[-_. ]|$)', p.name, re.I):
            candidates += 1
            if SPLIT.fullmatch(p.name):
                continue
            tokens = _model_tokens(name)
            if not tokens:
                generic.append(name)
            elif tokens == identity:
                exact.append(name)
        elif not AUX.search(p.name) and parts(name):
            models.append(name)
    if exact:
        return exact[0] if len(exact) == 1 else None
    if rel in models and identity and all(_model_tokens(m) == identity for m in models) and candidates == 1 and generic:
        return generic[0]
    return None


def component_reason(path, meta):
    """Return evidence that a file is a component rather than a standalone model."""
    kind = str(meta.get('general.type', '')).strip().casefold()
    arch = str(meta.get('general.architecture', '')).strip().casefold()
    if kind in {'mmproj', 'adapter', 'projector', 'vocab', 'tokenizer', 'draft'}:
        return 'type:' + kind
    if arch in {'clip', 'dflash', 'mtp', 'draft', 'ple'} or arch.endswith(('-ple', '-projector')):
        return 'architecture:' + arch
    # A converted GGUF alone can be a real model. Require both a matching
    # preparation record and an external tensor pack, not just a folder name.
    record = path.with_name(path.name + '.prepared.json')
    pack = path.parent / 'pack'
    try:
        if not (record.is_file() and plain(record) and record.stat().st_size <= 65536
                and pack.is_dir() and plain(pack)):
            return None
        with record.open('rb') as stream:
            data = json.loads(stream.read(65537))
        source = data.get('source') if isinstance(data, dict) else None
        if (isinstance(source, dict) and data.get('tool') and source.get('size')
                and any((pack/f).is_file() and plain(pack/f) for f in ('native_experts.txt', 'dense.bin'))):
            return 'prepared:external-weights'
    except (OSError, ValueError, RecursionError):
        pass
    return None


def probe_local(root, rel, files, meta=None):
    if meta is None:
        meta = read_gguf_info(Path(root) / rel)
    arch = str(meta.get('general.architecture') or '').strip()
    ctx_len = 0
    for key, val in meta.items():
        if key.endswith('.context_length'):
            try:
                ctx_len = max(ctx_len, int(val))
            except (TypeError, ValueError):
                pass
    max_ctx = _align_ctx(ctx_len) if ctx_len else 8192
    ctx = min(8192, max_ctx)
    mmproj = pair_mmproj(rel, files)
    role = '本地 GGUF'
    if arch:
        role = '本地 GGUF · ' + arch
    return dict(ctx=ctx, max_ctx=max_ctx, ctx_selectable=max_ctx > ctx,
                vision=bool(mmproj), mmproj=mmproj, engines=['llamacpp'], role=role)


_QUANT = re.compile(r'(?:^|[-_. ]+)((?:UD[-_])?(?:[IT]?Q\d|[BF]*F(?:16|32)|MXFP4|NVFP4)[\w.-]*)$', re.I)

def _label(root, rel):
    path = Path(rel)
    stem = re.sub(r'-00001-of-\d{5}$', '', path.stem, flags=re.I)
    quant = _QUANT.search(stem)
    base = stem[:quant.start()] if quant else stem
    version = quant[1] if quant else ''
    if not base or base.lower() in ('model', 'weights', 'ggml', 'gguf'):
        meta = read_gguf_info(root / rel)
        folder = next((p.name for p in path.parents if p.name and not _QUANT.fullmatch(p.name)
                       and p.name.lower() not in ('gguf','main','weights','models')), '')
        base = str(meta.get('general.name') or folder or base or stem)
        base = re.sub(r'(?i)[-_ ]gguf$', '', base.split('__')[-1])
        base = _QUANT.sub('', base) or stem
    if not version and _QUANT.fullmatch(path.parent.name):
        version = path.parent.name
    return base + (' (' + version + ')' if version else '')


def scan(root, profiles, reserved=()):
    files = {}
    def fail(exc):
        raise exc
    for folder, dirs, names in os.walk(root, onerror=fail):
        parent = Path(folder)
        dirs[:] = [d for d in dirs if not d.startswith(('.parts_', '.tmp', '.git')) and plain(parent/d)]
        for name in names:
            if name.startswith('.') or not name.lower().endswith('.gguf'):
                continue
            p = parent/name
            if plain(p) and p.is_file() and p.stat().st_size:
                files[p.relative_to(root).as_posix()] = p.stat().st_size
    # Only reuse a moved profile when the filename is unambiguous on both sides.
    by_leaf = defaultdict(list)
    for rel in files:
        by_leaf[Path(rel).name.casefold()].append(rel)
    def locate(rel):
        if not rel or rel in files:
            return rel
        matches = by_leaf[Path(rel).name.casefold()]
        return matches[0] if len(matches) == 1 else rel
    known = {c['file']: c for c in profiles}
    for c in profiles:
        moved = locate(c['file'])
        if moved not in known and sum(locate(x['file']) == moved for x in profiles) == 1:
            copy = dict(c, file=moved)
            for field in ('mmproj','draft','ple'):
                if copy.get(field):
                    sibling = (Path(moved).parent / Path(copy[field]).name).as_posix()
                    if sibling in files:
                        copy[field] = sibling
                    elif field != 'mmproj' or _model_tokens(copy[field]):
                        copy[field] = locate(copy[field])
            known[moved] = copy
    aux = {c.get(k) for c in known.values() for k in ('mmproj','draft','ple')}
    ports = set(reserved) | {c['port'] for c in profiles}
    result = []
    for name in sorted(files, key=str.casefold):
        path = Path(name)
        if name in aux:
            continue
        chunks = parts(name)
        if not chunks or not all(f in files for f in chunks):
            continue
        meta = read_gguf_info(root / path)
        if name not in known:
            if component_reason(root / path, meta):
                continue
            # Legacy files without a declared model role: use filename hints last.
            if AUX.search(path.name) and not (meta.get('general.type') == 'model' and
                    meta.get('general.architecture') and any(k.endswith('.context_length') for k in meta)):
                continue
        probed = probe_local(root, name, files, meta)
        key = hashlib.sha256(name.encode()).hexdigest()[:12]
        port = 12000 + int(key, 16) % 20000
        while port in ports:
            port += 1
        ports.add(port)
        c = dict(id='local-'+key, alias='local-'+key,
                 name=_label(root, name),
                 port=port, file=name,
                 extra=['-ngl','999','-fa','on','--jinja','-np','1'], **probed)
        if name in known:
            overlay = known[name]
            for field in ('id','alias','name','port','extra','engines','draft','draft_min','draft_max',
                          'draft_default','ple','dspine','magnitude_id','pin_gpu','embedding',
                          'role','weight_bytes','ctx_safe','ctx','max_ctx','ctx_selectable'):
                if overlay.get(field) not in (None, '', []):
                    c[field] = overlay[field]
            # Fill only missing bounds from the header for partial profiles.
            if not overlay.get('ctx'):
                c['ctx'] = min(c['ctx'], c['max_ctx'])
            c['max_ctx'] = max(c['ctx'], c['max_ctx'])
            if overlay.get('ctx_selectable') is None:
                c['ctx_selectable'] = c['max_ctx'] > c['ctx']
            # None explicitly opts out. Never substitute another projector for a
            # missing file: associations also affect removal ownership.
            if 'mmproj' in overlay:
                chosen = overlay['mmproj']
                c['mmproj'] = chosen if chosen in files else None
            native = c['engines'] == ['magnitude']
            c['vision'] = bool(overlay.get('vision', bool(c['mmproj'])) and
                               (c['mmproj'] or native))
        c['_parts'] = chunks
        c['_bytes'] = sum(files[f] for f in chunks)
        # Retain the scan snapshot: catalog requests must not walk the model tree.
        c['_library_files'] = {f: files[f] for f in owned(c) if f in files}
        result.append(c)
    order = {name:i for i,name in enumerate(known)}
    return sorted(result, key=lambda c: order.get(c['file'],len(order)))


def owned(c):
    return set(c['_parts']) | {c[k] for k in ('draft','ple','mmproj') if c.get(k)}


def plan(root, rows, mid):
    target = next((c for c in rows if c['id'] == mid), None)
    if not target:
        raise ValueError('模型已变化，请刷新模型库')
    if target.get('strata_bundle'):
        raise ValueError('Strata 权重包由引擎管理，不可单独删除其中的 GGUF')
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
