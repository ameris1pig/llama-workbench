import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock
import engine_versions as ev


class Versions(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        root=self.root=Path(tmp.name)
        self.w=SimpleNamespace(ROOT=root,HERE=root,STRATA_LOCAL=root,MAG_LOCAL=root,LOCK=threading.Lock(),
                               _VER={},_job_log=Mock(),MAG_PORT=10100,mag_process=lambda:None,port_busy=lambda p:False)
        env=patch.dict('os.environ',{'WB_RUNTIME':'','WB_MAG_CMD':''})
        env.start()
        self.addCleanup(env.stop)

    def put(self,p):
        p.parent.mkdir(exist_ok=True,parents=True)
        p.write_bytes(b'placeholder')
        return p

    def test_llama(self):
        for number in [10,20,30]:
            d=self.root/f'llama-b{number}-cu124'
            for f in ('llama-server.exe','ggml-cuda.dll','cublas64_12.dll','cublasLt64_12.dll','cudart64_12.dll'):
                self.put(d/f)
        self.w.RUNTIME=d
        with self.assertRaises(RuntimeError):
            ev.rollback(self.w,'llamacpp',dict(target='llama-b10-cu124'))
        ev.rollback(self.w,'llamacpp',dict(target='llama-b20-cu124'))
        self.assertEqual(self.w.RUNTIME.name,'llama-b20-cu124')
        self.assertEqual(json.loads((self.root/'llama-active.json').read_text())['folder'],self.w.RUNTIME.name)

    def test_shape(self):
        self.w.STRATA_CMD=self.put(self.root/'strata.cmd')
        base=self.root/'components'/'shapes'/'q4_lite'
        old='0.1.9-windows-x86_64-cuda-cuda13'
        new='0.1.100-windows-x86_64-cuda-cuda13'
        for name in [new,old]:
            for f in ('strata.exe','strata-vision.exe'):
                self.put(base/'engine'/name/f)
        state=self.put(base/'.updates'/'state.json')
        state.write_text(json.dumps(dict(engine=dict(previous=old))))
        self.assertEqual(ev.target(self.w,'strata'),old)
        def switch(cmd,*args,**kwargs):
            self.assertIn('components use '+old+' --family shape:q4_lite',cmd)
            state.write_text(json.dumps(dict(engine=dict(previous=old,pinned=old))))
            return 0
        self.w._stream_cmd=switch
        self.w._strata_cmd_shell=str
        ev.rollback(self.w,'strata',dict(target=old))
        self.assertFalse(ev.target(self.w,'strata'))
        self.assertEqual(ev.shape_upgrade(self.root).name,new)

    def test_mag(self):
        self.w.MAG_CMD=self.put(self.root/'magnitude.exe')
        p=ev.mag_backup(self.root,'0.3.59')
        self.put(p.parents[1]/'windows-x64-msvc'/'pkg'/('a'*64)/'bin'/'magnitude-inference.exe')
        self.w._magnitude_version=lambda:'0.3.59'
        ev.backup_mag(self.w)
        self.w._magnitude_version=lambda:'0.3.60'
        self.w._run_readonly=lambda *a,**kw:(0,'0.3.59')
        self.assertEqual(ev.target(self.w,'magnitude'),'0.3.59')
        ev.rollback(self.w,'magnitude',dict(target='0.3.59'))
        self.assertEqual(self.w.MAG_CMD,p)
        p.write_bytes(b'changed')
        with self.assertRaises(RuntimeError):
            ev.rollback(self.w,'magnitude',dict(target='0.3.59'))

    def test_dspine(self):
        self.w.DSPINE_STATE=self.root/'active.json'
        self.w.DSPINE_PREVIOUS=self.put(self.root/'llama-server.exe')
        self.w._activate_dspine=Mock()
        ev.rollback(self.w,'dspine',dict(target='base'))
        self.w._activate_dspine.assert_called_once_with(self.w.DSPINE_PREVIOUS)
