"""Size the active runtime separately from models and obsolete installations."""
import hashlib
import json
import os
import re
import shutil
import stat
from pathlib import Path

VERSION = re.compile(r'\d+\.\d+\.\d+')
LLAMA = re.compile(r'llama-b(\d+)-cu124(?:\.old-\d+)?')
COMMIT = re.compile(r'[a-f0-9]{40}')
SHAPE = re.compile(r'(\d+\.\d+\.\d+)(-windows-x86_64-cuda-cuda\d+)')
IGNORE = {'models', 'model', 'weights', 'cache', 'hub', 'logs', 'sessions', 'datasets',
          'downloads', 'updates', 'update-downloads', '__pycache__', '.cache', '.updates'}
WEIGHTS = {'.gguf', '.ggml', '.safetensors', '.onnx', '.pt', '.pth', '.ckpt', '.gguf_file', '.gguf.part'}


def _plain(p):
    s = p.lstat()
    return not (stat.S_ISLNK(s.st_mode) or getattr(s, 'st_file_attributes', 0) & 0x400)


def _children(p):
    try:
        return [d for d in p.iterdir() if d.is_dir() and _plain(d) and not d.name.startswith('.')]
    except OSError:
        return []


def _version(v):
    return tuple(map(int, v.split('.'))) if VERSION.fullmatch(v or '') else ()


def _ignored(name):
    name = name.lower()
    return (name in IGNORE or name.startswith(('.partial', '.parts_', 'models--')) or
            name.endswith(('.part', '.tmp', '.zip', '.tar.gz', '.7z', '.log', '.sqlite')) or
            any(name.endswith(ext) for ext in WEIGHTS) or '.gguf.' in name)


def size(roots, *, binaries=False):
    """Do not traverse nested junctions. Count shared hard links once."""
    stack, seen, total = list(roots), set(), 0
    while stack:
        p = stack.pop()
        if not p:
            continue
        try:
            if not _plain(p) or _ignored(p.name):
                continue
            if p.is_dir():
                stack.extend(x for x in p.iterdir() if not binaries or x.suffix.lower() in ('.exe', '.dll'))
            elif p.is_file():
                s = p.stat()
                key = (s.st_dev, s.st_ino) if s.st_ino else str(p)
                if key not in seen:
                    total += s.st_size
                    seen.add(key)
        except OSError:
            continue
    return total


def strata_roots(root, version, vision):
    control = root / 'components' / 'control' / version if _version(version) else None
    if not control or not control.is_dir():
        control = (root / 'terminal' / 'current').resolve()
    return [control, vision.parent if vision else None]


def magnitude_roots(root, version, cli):
    roots = [cli]
    if _version(version):
        platform = root / 'releases' / 'artifacts' / version / 'windows-x64-msvc'
        for package in _children(platform):
            roots.extend(d for d in _children(package) if re.fullmatch('[a-f0-9]{64}', d.name)
                         and (d / 'bin' / 'magnitude-inference.exe').is_file())
    return roots


def _fingerprint(folder, models, engine):
    """Reject links, model data and folders overlapping the user's model library."""
    absolute = folder.resolve(strict=True)
    if absolute != folder.absolute() or absolute == models or absolute in models.parents or models in absolute.parents:
        return None
    pending, total = [folder], 0
    digest = hashlib.sha256()
    while pending:
        p = pending.pop()
        name = p.name.lower()
        if not _plain(p) or (p.is_dir() and (name in IGNORE or name in {'checkpoints', 'snapshots', 'adapters'} or name.startswith(('models--', '.partial', '.parts_')))):
            return None
        if p.is_dir():
            if p != folder and engine in ('llama.cpp', 'DSpine'):
                return None
            s = p.stat()
            digest.update(str((str(p), s.st_ino, s.st_mtime_ns)).encode())
            pending.extend(sorted(p.iterdir()))
            continue
        if not p.is_file() or any(name.endswith(s) or s + '.' in name for s in WEIGHTS) or name.endswith(('.bin', '.model', '.sft', '.npz', '.npy', '.pdf', '.docx', '.xlsx', '.zip', '.part', '.tmp')):
            return None
        if engine in ('llama.cpp', 'DSpine') and not (name.endswith(('.exe', '.dll')) or name.startswith('license-')):
            return None
        s = p.stat()
        if s.st_nlink == 1:
            total += s.st_size
        digest.update(str((str(p), s.st_ino, s.st_size, s.st_mtime_ns)).encode())
    return total, digest.hexdigest()


ENGINES = {'llamacpp':'llama.cpp', 'dspine':'DSpine', 'strata':'Strata', 'magnitude':'Magnitude'}


def _json(path):
    try:
        obj = json.loads(path.read_text(encoding='utf-8-sig'))
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def _refs(state):
    refs = {}
    def visit(node, role=None):
        if isinstance(node, dict):
            for k,v in node.items():
                visit(v, k if k in ('previous','active','pinned','pending','unproven') else role)
        elif isinstance(node, list):
            for v in node:
                visit(v, role)
        elif role and isinstance(node,str):
            refs[node] = role
    visit(state)
    return refs


def candidates(wb, keep=None, versions=None, only=None):
    """Only enumerate older, positively identified release directories. Never accept caller paths."""
    keep = {} if keep is None else keep
    versions = {} if versions is None else versions
    result = []
    models = wb.MODELS.resolve()
    protected = [wb.RUNTIME, wb.DSPINE_EXE.parent, wb.STRATA_LOCAL / 'terminal' / 'current']
    if wb.DSPINE_PREVIOUS:
        protected.append(wb.DSPINE_PREVIOUS.parent)
    import engine_versions
    previous = engine_versions.llama_target(wb)
    if previous:
        protected.append(previous)
        keep[previous] = (previous.name,'保留最近可回退的完整版本')
    protected = {p.resolve() for p in protected}

    def add(engine, folder):
        try:
            if folder.resolve() in protected:
                return
            scan = _fingerprint(folder, models, engine)
            if scan and scan[0]:
                result.append((engine, folder, *scan))
        except OSError:
            pass

    def older(engine, folders, active):
        if not active or not any(v == active for v, _ in folders):
            return
        for v, d in folders:
            if v < active:
                add(engine, d)

    running = LLAMA.fullmatch(wb.RUNTIME.name)
    if only in (None,"llamacpp") and running and not os.environ.get('WB_RUNTIME'):
        builds = []
        for d in _children(wb.ROOT):
            match = LLAMA.fullmatch(d.name)
            if match and (d / 'llama-server.exe').is_file() and (d / 'ggml-cuda.dll').is_file():
                builds.append((int(match[1]), d))
        older('llama.cpp', builds, int(running[1]))
    if (only in (None,'dspine') and wb.DSPINE_PREVIOUS and wb.DSPINE_PREVIOUS.is_file() and wb.DSPINE_EXE.is_file()
            and COMMIT.fullmatch(wb.DSPINE_EXE.parent.name)):
        cutoff = min(p.parent.stat().st_ctime_ns for p in (wb.DSPINE_EXE, wb.DSPINE_PREVIOUS))
        for d in _children(wb.DSPINE_STATE.parent):
            if COMMIT.fullmatch(d.name) and d.stat().st_ctime_ns < cutoff and (d / 'llama-server.exe').is_file() and (d / 'ggml-cuda.dll').is_file():
                add('DSpine', d)

    if only in (None,'magnitude') and wb.default_mag_cmd().is_file():
        current = _version(versions['magnitude'] if 'magnitude' in versions else wb._magnitude_version())
        releases = wb.MAG_LOCAL / 'releases' / 'artifacts'
        complete = [(_version(d.name), d) for d in _children(releases) if _version(d.name) and
                    len(magnitude_roots(wb.MAG_LOCAL, d.name, wb.default_mag_cmd())) > 1]
        previous = engine_versions.target(wb,'magnitude','.'.join(map(str,current)))
        if previous:
            prior = releases/previous
            protected.add(prior.resolve())
            keep[prior] = ('Magnitude '+previous,'保留最近可回退的完整版本')
        # Do not remove fallback engines while the current release is incomplete.
        older('Magnitude', complete, current)

    if only in (None,'strata') and wb.default_strata_cmd().is_file():
        root = wb.STRATA_LOCAL / 'components'
        state = _json(root/'.updates'/'state.json')
        base = root/'control'
        active = _json(base/'active.json')
        current = versions['strata'] if 'strata' in versions else wb._strata_version()[0]
        control = _refs(state.get('control', {}))
        pointer = active.get('folder') or control.get(current) == 'active' and current
        ok = bool(state and _version(current) and pointer == current and active.get('version',current) == current)
        reasons = {'previous':'官方指定的回退版本', 'pinned':'官方固定版本', 'pending':'等待切换',
                   'unproven':'尚待验证', 'active':'官方标记为使用中'}

        def inspect_component(folder, label, live, refs, verified, shape=None):
            entries = []
            for d in _children(folder):
                m = SHAPE.fullmatch(d.name) if shape else None
                if shape and (not m or m[2] != shape[2]):
                    continue
                version = m[1] if m else d.name
                marker = d/'strata-vision.exe' if shape else d/'bin'/'strata.cmd'
                if not _version(version) or not marker.is_file():
                    continue
                entries.append((_version(version),d))
                if d.name == live:
                    continue
                role = refs.get(d.name) or refs.get(version)
                reason = reasons.get(role)
                if reason and role == 'previous' and refs.get(live) == 'unproven':
                    reason += '，新版尚待验证'
                if not verified and not reason:
                    reason = '版本状态无法核实'
                if reason:
                    protected.add(d.resolve())
                    keep[d] = (label+' '+version,reason)
            if verified:
                older('Strata',entries,_version(shape[1] if shape else live))

        inspect_component(base,'控制组件',current,control,ok)
        vision = wb._find_strata_vision_exe()
        match = SHAPE.fullmatch(vision.parent.name) if vision else None
        if match:
            folder = vision.parent.parent
            local = _json(folder.parent/'.updates'/'state.json')
            refs = _refs(state.get('engine',{}))
            refs.update(_refs(local.get('engine',{})))
            live = vision.parent.name
            verified = bool(local and refs.get(live) in ('active','unproven'))
            inspect_component(folder,'推理引擎',live,refs,verified,match)
    return sorted(result, key=lambda row: (row[0], str(row[1])))


def _mag_current_only(wb):
    try:
        import psutil
        current = wb.MAG_LOCAL / 'releases' / 'artifacts' / wb._magnitude_version()
        found = False
        for proc in psutil.process_iter(['name', 'exe']):
            if (proc.info['name'] or '').lower() == 'magnitude-inference.exe':
                if not proc.info['exe'] or current.resolve() not in Path(proc.info['exe']).resolve().parents:
                    return False
                found = True
        return found
    except Exception:
        return False


def inventory(wb, versions=None, only=None):
    keep = {}
    versions = dict(versions or {})
    if only:
        for name in ('strata','magnitude'):
            if only != name:
                versions[name]=''
    if 'strata' not in versions:
        versions['strata'] = wb._strata_version()[0] if wb.default_strata_cmd().is_file() else ''
    if 'magnitude' not in versions:
        versions['magnitude'] = wb._magnitude_version() if wb.default_mag_cmd().is_file() else ''
    rows = candidates(wb, keep, versions, only)
    root = wb.STRATA_LOCAL
    terminal = root/'terminal'/'current'
    current = terminal.resolve()
    try:
        version = (terminal/'VERSION').read_text(encoding='utf-8-sig').strip()
        if _version(version):
            current = terminal.parent/version
    except OSError:
        pass
    for d in _children(terminal.parent):
        if _version(d.name) and d != current:
            keep[d] = ('启动器 '+d.name,'独立启动器，由 Strata 管理')
    vision = wb._find_strata_vision_exe()
    control = root/'components'/'control'/versions['strata'] if _version(versions['strata']) else None
    cli = wb.default_mag_cmd()
    if cli.name.lower() == 'magnitude.exe' and cli.parent.name.lower() == 'magnitude cli':
        for p in cli.parent.glob('magnitude-retired-*.exe'):
            keep[p] = ('旧版命令行程序','由 Magnitude 安装器管理')
    mag = wb.MAG_LOCAL/'releases'/'artifacts'
    dsp = wb.DSPINE_STATE.parent
    if wb.DSPINE_PREVIOUS:
        keep[wb.DSPINE_PREVIOUS.parent] = ('DSpine 回退版本','工作台指定的回退版本')
    builds = [p for p in _children(wb.ROOT) if LLAMA.fullmatch(p.name)]
    roots = {'llamacpp':builds + [wb.RUNTIME], 'dspine':[dsp], 'strata':[root],
             'magnitude':[wb.MAG_LOCAL/'releases',cli,getattr(wb,'installed_mag_cmd',wb.default_mag_cmd)()]+[p for p in keep if p.parent == cli.parent]}
    active = {'llamacpp':[wb.RUNTIME], 'dspine':[wb.DSPINE_EXE.parent],
              'strata':[control, current, vision.parent if vision else None],
              'magnitude':[cli, mag/versions['magnitude'] if _version(versions['magnitude']) else None]}
    models = wb.MODELS.resolve()
    reports = {}
    for key, label in ENGINES.items():
        if only and key != only:
            continue
        clean = {p:n for e,p,n,_ in rows if e == label}
        counts = dict(current=0, protected=0, removable=0, other=0)
        retained, seen, visited = {}, {}, set()
        logical = {}
        priority = {'current':0,'protected':1,'other':2}
        incomplete = False
        stack = [(p,'other',None) for p in roots[key] if p.exists()]
        while stack:
            p, group, owner = stack.pop()
            if p in visited or p == models:
                continue
            visited.add(p)
            try:
                if not _plain(p):
                    continue
                if p in clean:
                    counts['removable'] += clean[p]
                    continue
                if p in keep:
                    group, owner = 'protected', p
                elif p in active[key]:
                    group, owner = 'current', None
                elif key == 'dspine' and p.parent == dsp and COMMIT.fullmatch(p.name):
                    group, owner = 'other', None
                if p.is_dir():
                    if p.name.lower() in ('models','weights','hub','datasets','sessions','logs'):
                        continue
                    if key == 'llamacpp' and p == wb.ROOT:
                        continue
                    stack.extend((child,group,owner) for child in p.iterdir())
                elif p.is_file() and not p.name.lower().endswith(tuple(WEIGHTS)):
                    s = p.stat()
                    ident = (s.st_dev,s.st_ino) if s.st_ino else str(p)
                    if owner:
                        logical[owner] = logical.get(owner,0) + s.st_size
                    if ident not in seen or priority[group] < priority[seen[ident][0]]:
                        seen[ident] = (group,owner,s.st_size)
            except OSError:
                incomplete = True
        for group,owner,n in seen.values():
            counts[group] += n
            if owner:
                retained[owner] = retained.get(owner,0) + n
        fmt = wb._fmt_bytes
        total = sum(counts.values())
        reports[key] = dict(total=fmt(total), total_bytes=total, bytes=counts, incomplete=incomplete,
            **{k:fmt(n) for k,n in counts.items()},
            shared=fmt(sum(logical.values())-counts['protected']),
            retained=[dict(name=keep[p][0],reason=keep[p][1],path=str(p),size=fmt(retained.get(p,0)),
                           size_bytes=retained.get(p,0),folder_size=fmt(n),folder_bytes=n)
                      for p,n in sorted(logical.items())])
    return rows, reports


def cleanup(wb, payload):
    with wb.ENGINE_LOCK, wb.LOCK, wb._MODELS_LOCK:
        if any(j.get('state') in ('queued', 'running') for j in wb.ENGINE_JOBS.values()):
            return {'ok': False, 'error': '请等待引擎任务完成'}
        key = payload.get('engine')
        rows, reports = inventory(wb)
        if hasattr(wb,'ENGINE_CACHE'):
            wb.ENGINE_CACHE.pop('inventory',None)
        if key is not None:
            engine = ENGINES.get(str(key))
            if not engine:
                return {'ok': False, 'error': '未知引擎: %s' % payload.get('engine')}
            rows = [r for r in rows if r[0] == engine]
        items = [dict(engine=e, name=p.name, path=str(p), size=wb._fmt_bytes(n)) for e, p, n, _ in rows]
        stamp = hashlib.sha256(repr((key,rows)).encode()).hexdigest()
        if payload.get('action') == 'preview':
            return dict(ok=True, items=items, stamp=stamp, storage=reports.get(key), size=wb._fmt_bytes(sum(r[2] for r in rows)))
        if payload.get('action') != 'delete' or payload.get('stamp') != stamp or not rows:
            return {'ok': False, 'error': '清理范围有变化，请重新预览'}
        procs = wb._psutil_procs()
        if procs is None:
            return {'ok': False, 'error': '无法确认运行中的进程，请检查 psutil'}
        if procs or wb.PENDING:
            return {'ok': False, 'error': '请先停止推理实例'}
        if any(e == 'Magnitude' for e, *_ in rows) and (wb.mag_process() or wb.port_busy(wb.MAG_PORT)):
            state = wb.mag_state(force=True)
            if not state.get('up') or state.get('active') or not _mag_current_only(wb):
                return {'ok': False, 'error': 'Magnitude 正在运行或无法核实进程版本，请先关闭服务'}
        removed, failed, freed = [], [], 0
        for engine, path, n, digest in rows:
            try:
                if _fingerprint(path, wb.MODELS.resolve(), engine) != (n, digest):
                    raise OSError('目录已变化')
                shutil.rmtree(path)
                removed.append(path.name)
                freed += n
            except OSError as exc:
                failed.append(f'{engine} {path.name} · {exc}')
        return dict(ok=not failed, removed=removed, size=wb._fmt_bytes(freed), error='\n'.join(failed))
