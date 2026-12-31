"""Local rollback targets. Never accept a caller-supplied executable path."""
import hashlib
import json
import os
import re
import shutil
from pathlib import Path
import engine_storage as storage


def pointer(path, name):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps({'folder':name}), encoding='utf8')
    tmp.replace(path)


def llama_ok(p):
    return (re.fullmatch(r'llama-b\d+-cu124',p.name) and p.is_dir() and storage._plain(p)
            and not (p/'.incomplete').exists() and all((p/f).is_file() for f in
            ('llama-server.exe','ggml-cuda.dll','cublas64_12.dll','cublasLt64_12.dll','cudart64_12.dll')))


def llama_target(w):
    if os.environ.get('WB_RUNTIME') or not llama_ok(w.RUNTIME):
        return None
    current = int(storage.LLAMA.fullmatch(w.RUNTIME.name)[1])
    return max((p for p in w.ROOT.glob('llama-b*-cu124') if llama_ok(p) and
                int(storage.LLAMA.fullmatch(p.name)[1]) < current),
               key=lambda p:int(storage.LLAMA.fullmatch(p.name)[1]),default=None)


def shape_info(root):
    base = root/'components'/'shapes'/'q4_lite'
    state = storage._json(base/'.updates'/'state.json').get('engine') or {}
    paths = {d.name:d for d in storage._children(base/'engine') if storage.SHAPE.fullmatch(d.name)
             and (d/'strata-vision.exe').is_file() and (d/'strata.exe').is_file()}
    current = paths.get(state.get('pinned')) or max(paths.values(),default=None,
              key=lambda d:storage._version(storage.SHAPE.fullmatch(d.name)[1]))
    prev = paths.get(state.get('previous'))
    if prev and current and (prev == current or storage.SHAPE.fullmatch(prev.name)[2] != storage.SHAPE.fullmatch(current.name)[2]):
        prev = None
    return current,prev


def shape_upgrade(root):
    current,_=shape_info(root)
    if not current:
        return None
    match=storage.SHAPE.fullmatch(current.name)
    options=[p for p in storage._children(current.parent) if storage.SHAPE.fullmatch(p.name)
             and storage.SHAPE.fullmatch(p.name)[2]==match[2] and (p/'strata.exe').is_file()
             and (p/'strata-vision.exe').is_file()]
    latest=max(options,key=lambda p:storage._version(p.name.split('-')[0]),default=current)
    return latest if latest!=current else None


def switch_shape(w,name,op):
    if not storage.SHAPE.fullmatch(name):
        raise RuntimeError('未知推理组件')
    cmd=w._strata_cmd_shell('components use '+name+' --family shape:q4_lite --wait 0')
    if w._stream_cmd(cmd,w.STRATA_LOCAL,'strata',op,timeout=120):
        raise RuntimeError('Strata 未能切换推理组件，请检查模型占用和更新日志')
    current,_=shape_info(w.STRATA_LOCAL)
    if not current or current.name!=name:
        raise RuntimeError('未确认 Strata 推理组件已切换')


def mag_backup(root, version):
    return root/'releases'/'artifacts'/version/'workbench-cli'/'magnitude.exe'


def mag_ready(root, version):
    if not storage._version(version):
        return False
    p = mag_backup(root,version)
    return (p.is_file() and storage._plain(p) and p.resolve()==p.absolute() and
            len(storage.magnitude_roots(root,version,p))>1)


def backup_mag(w):
    version = w._magnitude_version()
    if not storage._version(version) or os.environ.get('WB_MAG_CMD'):
        return
    p = mag_backup(w.MAG_LOCAL,version)
    if p == w.MAG_CMD or len(storage.magnitude_roots(w.MAG_LOCAL,version,w.MAG_CMD))<2:
        return
    if p.resolve()!=p.absolute():
        raise RuntimeError('回退目录不能使用链接')
    p.parent.mkdir(exist_ok=True)
    tmp = p.with_suffix('.tmp')
    shutil.copy2(w.MAG_CMD,tmp)
    tmp.replace(p)
    p.with_suffix('.sha256').write_text(digest(p),encoding='ascii')


def digest(p):
    h=hashlib.sha256()
    with p.open('rb') as f:
        for b in iter(lambda:f.read(1048576),b''):
            h.update(b)
    return h.hexdigest()


def target(w,key,version=None):
    if key=='llamacpp':
        p=llama_target(w)
        return p.name if p else ''
    if key=='strata':
        current,p=shape_info(w.STRATA_LOCAL)
        return p.name if current and p and p!=current and w.STRATA_CMD.is_file() else ''
    if key=='dspine':
        p=w.DSPINE_PREVIOUS
        return ('base' if p.parent==w.DSPINE_STATE.parent else p.parent.name) if p and p.is_file() else ''
    if key=='magnitude' and not os.environ.get('WB_MAG_CMD'):
        active=storage._version(w._magnitude_version() if version is None else version)
        return max((p.name for p in storage._children(w.MAG_LOCAL/'releases'/'artifacts')
                    if storage._version(p.name)<active and mag_ready(w.MAG_LOCAL,p.name)
                    and mag_backup(w.MAG_LOCAL,p.name).with_suffix('.sha256').is_file()),
                   key=storage._version,default='')
    return ''


def activate_llama(w,dst):
    if not llama_ok(dst) or dst.parent!=w.ROOT:
        raise RuntimeError('目标引擎不完整')
    with w.LOCK:
        pointer(w.HERE/'llama-active.json',dst.name)
        w.RUNTIME=dst
        w.EXE=dst/'llama-server.exe'
        w._VER.update(ts=0,v='')


def rollback(w,key,job):
    name=target(w,key)
    if not name or name!=job.get('target'):
        raise RuntimeError('回退版本已变化，请刷新后重试')
    job['phase']='正在回退'
    if key=='llamacpp':
        activate_llama(w,w.ROOT/name)
    elif key=='dspine':
        w._activate_dspine(w.DSPINE_PREVIOUS)
    elif key=='strata':
        switch_shape(w,name,'rollback')
    elif key=='magnitude':
        with w.LOCK:
            if w.mag_process() or w.port_busy(w.MAG_PORT):
                raise RuntimeError('请先关闭 Magnitude 服务')
            p=mag_backup(w.MAG_LOCAL,name)
            if digest(p)!=p.with_suffix('.sha256').read_text(encoding='ascii'):
                raise RuntimeError('回退文件已变化')
            rc,text=w._run_readonly([str(p),'--version'],timeout=20)
            if rc or name not in text:
                raise RuntimeError('回退版本校验失败')
            pointer(w.HERE/'magnitude-active.json',name)
            w.MAG_CMD=p
    w._job_log(key,'rollback','已切换到 '+name)
