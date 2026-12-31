import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import engine_storage as es


class StorageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        r = self.r = Path(tmp.name)
        self.w = SimpleNamespace(ROOT=r, MODELS=r/'models', RUNTIME=r/'llama-b40-cu124',
            DSPINE_STATE=r/'dspine'/'active.json', DSPINE_EXE=r/'dspine'/'llama-server.exe',
            DSPINE_PREVIOUS=None, STRATA_LOCAL=r/'strata', MAG_LOCAL=r/'mag',
            default_mag_cmd=lambda:r/'magnitude.exe', default_strata_cmd=lambda:r/'strata.cmd',
            _magnitude_version=lambda:'0.3.59', _strata_version=lambda:('0.1.99','0.2.47'),
            _find_strata_vision_exe=lambda:None, _fmt_bytes=str, ENGINE_JOBS={},
            _psutil_procs=lambda:[], PENDING={}, mag_process=lambda:None, MAG_PORT=10100,
            port_busy=lambda port:False, ENGINE_LOCK=threading.Lock(),
            LOCK=threading.Lock(), _MODELS_LOCK=threading.RLock())
        for b in (10,20,30,40):
            p=r/f'llama-b{b}-cu124'
            p.mkdir()
            (p/'llama-server.exe').write_bytes(b'abc')
            (p/'ggml-cuda.dll').write_bytes(b'def')
        env = patch.dict('os.environ', {'WB_RUNTIME':''})
        env.start()
        self.addCleanup(env.stop)

    def preview(self):
        return es.cleanup(self.w,{'action':'preview'})

    def test_preview_and_delete(self):
        plan=self.preview()
        self.assertEqual(plan['size'],'18')
        self.assertTrue((self.r/'llama-b10-cu124').exists())
        result=es.cleanup(self.w,dict(action='delete',stamp=plan['stamp'],path=str(self.w.RUNTIME)))
        self.assertTrue(result['ok'])
        self.assertFalse((self.r/'llama-b10-cu124').exists())
        self.assertFalse((self.r/'llama-b30-cu124').exists())
        self.assertTrue(self.w.RUNTIME.exists())
        self.assertFalse(self.preview()['items'])

    def test_changed_or_busy(self):
        before=self.preview()
        old=self.r/'llama-b10-cu124'
        (old/'weights.GGUF').write_bytes(b'protected')
        self.assertFalse(es.cleanup(self.w,dict(action='delete',stamp=before['stamp']))['ok'])
        self.assertEqual(len(self.preview()['items']),2)
        self.w._psutil_procs=lambda:[{'pid':123}]
        self.assertFalse(es.cleanup(self.w,dict(action='delete',stamp=self.preview()['stamp']))['ok'])
        self.assertTrue((old/'weights.GGUF').exists())
        self.w.ENGINE_JOBS['strata']={'state':'running'}
        self.assertFalse(self.preview()['ok'])

    def test_exclusions(self):
        p=self.w.RUNTIME
        (p/'models').mkdir()
        (p/'models'/'large.bin').write_bytes(b'x'*46)
        (p/'test.safetensors').write_bytes(b'1234567')
        (p/'weights.gguf').write_bytes(b'1234567')
        self.assertEqual(es.size([p,p]),6)
        self.w.MODELS=self.r/'llama-b20-cu124'/'unused'
        self.assertEqual(len(self.preview()['items']),2)

    def test_unknown_files_and_changes(self):
        old=self.r/'llama-b10-cu124'
        plan=self.preview()
        (old/'notes.txt').write_bytes(b'mine')
        self.assertEqual(len(self.preview()['items']),2)
        self.assertFalse(es.cleanup(self.w,dict(action='delete',stamp=plan['stamp']))['ok'])
        (old/'notes.txt').unlink()
        (old/'ggml-cuda.dll').write_bytes(b'new dll')
        self.assertFalse(es.cleanup(self.w,dict(action='delete',stamp=plan['stamp']))['ok'])
        self.w._psutil_procs=lambda:None
        self.assertFalse(es.cleanup(self.w,dict(action='delete',stamp=self.preview()['stamp']))['ok'])
        self.assertTrue(old.exists())

    def test_partial_magnitude(self):
        cli=self.w.default_mag_cmd()
        cli.write_bytes(b'cli')
        for v in ('0.3.9','0.3.10','0.3.56','0.3.59'):
            d=self.w.MAG_LOCAL/'releases'/'artifacts'/v/'windows-x64-msvc'/'icn-base-windows-x64-msvc'/(('.partial-' if v=='0.3.59' else '')+'a'*64)
            (d/'bin').mkdir(parents=True)
            (d/'bin'/'magnitude-inference.exe').write_bytes(b'engine')
        self.assertEqual(es.size(es.magnitude_roots(self.w.MAG_LOCAL,'0.3.59',cli)),3)
        self.assertEqual(es.size(es.magnitude_roots(self.w.MAG_LOCAL,'0.3.56',cli)),9)
        self.assertFalse([x for x in self.preview()['items'] if x['engine']=='Magnitude'])
        d.rename(d.with_name('a'*64))
        self.assertEqual(sorted(x['name'] for x in self.preview()['items'] if x['engine']=='Magnitude'),['0.3.10','0.3.56','0.3.9'])
        self.w.port_busy=lambda port:True
        self.w.mag_state=lambda force:{'up':False}
        self.assertFalse(es.cleanup(self.w,dict(action='delete',stamp=self.preview()['stamp']))['ok'])

    def test_engine_filter(self):
        cli=self.w.default_mag_cmd()
        cli.write_bytes(b'cli')
        for v in ('0.3.56','0.3.59'):
            d=self.w.MAG_LOCAL/'releases'/'artifacts'/v/'windows-x64-msvc'/'pkg'/('a'*64)
            (d/'bin').mkdir(parents=True)
            (d/'bin'/'magnitude-inference.exe').write_bytes(b'engine')
        self.assertEqual(sorted({x['engine'] for x in self.preview()['items']}),['Magnitude','llama.cpp'])
        magp=es.cleanup(self.w,{'action':'preview','engine':'magnitude'})
        self.assertTrue(magp['ok'])
        self.assertEqual([x['name'] for x in magp['items']],['0.3.56'])
        llap=es.cleanup(self.w,{'action':'preview','engine':'llamacpp'})
        self.assertEqual(sorted(x['name'] for x in llap['items']),['llama-b10-cu124','llama-b20-cu124','llama-b30-cu124'])
        dsp=es.cleanup(self.w,{'action':'preview','engine':'dspine'})
        self.assertTrue(dsp['ok'])
        self.assertFalse(dsp['items'])
        self.assertFalse(es.cleanup(self.w,{'action':'preview','engine':'nope'})['ok'])
        global_plan=self.preview()
        self.assertFalse(es.cleanup(self.w,dict(action='delete',stamp=global_plan['stamp'],engine='magnitude'))['ok'])
        result=es.cleanup(self.w,dict(action='delete',stamp=magp['stamp'],engine='magnitude'))
        self.assertTrue(result['ok'])
        self.assertEqual(result['removed'],['0.3.56'])
        self.assertFalse((self.w.MAG_LOCAL/'releases'/'artifacts'/'0.3.56').exists())
        self.assertTrue((self.w.MAG_LOCAL/'releases'/'artifacts'/'0.3.59').exists())
        self.assertEqual(sorted(x['name'] for x in self.preview()['items']),['llama-b10-cu124','llama-b20-cu124','llama-b30-cu124'])

    def test_strata_protected(self):
        self.w.default_strata_cmd().touch()
        root=self.w.STRATA_LOCAL/'components'
        (root/'.updates').mkdir(parents=True)
        (root/'.updates'/'state.json').write_text(json.dumps({'control':{'pinned':'0.1.60','active':'0.1.99','previous':'0.1.96'}}))
        for v in ('0.1.60','0.1.80','0.1.96','0.1.99'):
            p=root/'control'/v/'bin'
            p.mkdir(parents=True)
            (p/'strata.cmd').write_bytes(b'control')
        self.assertEqual([x['name'] for x in self.preview()['items'] if x['engine']=='Strata'],['0.1.80'])
        self.assertEqual(es.size(es.strata_roots(self.w.STRATA_LOCAL,'0.1.99',None)),7)

    def test_strata_real_layout(self):
        self.w.default_strata_cmd().touch()
        root=self.w.STRATA_LOCAL/'components'
        def put(p, text='abc'):
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_text(text)
        put(root/'control'/'active.json',json.dumps(dict(folder='0.1.99',version='0.1.99')))
        put(root/'.updates'/'state.json',json.dumps({'control':{'previous':{'folder':'0.1.96','version':'0.1.96'}}}))
        for v in ('0.1.80','0.1.96','0.1.99'):
            put(root/'control'/v/'bin'/'strata.cmd')
        shape=root/'shapes'/'q4_lite'
        old='0.1.79-windows-x86_64-cuda-cuda13'
        live='0.1.99-windows-x86_64-cuda-cuda13'
        put(shape/'.updates'/'state.json',json.dumps({'engine':{'previous':old,'unproven':{'folder':live}}}))
        for v in (old,live):
            put(shape/'engine'/v/'strata-vision.exe')
        self.w._find_strata_vision_exe=lambda:shape/'engine'/live/'strata-vision.exe'
        put(root.parent/'terminal'/'current'/'VERSION','0.1.79')
        for v in ('0.1.78','0.1.79'):
            put(root.parent/'terminal'/v/'run.exe')
        plan=es.cleanup(self.w,dict(action='preview',engine='strata'))
        self.assertEqual([item['name'] for item in plan['items']],['0.1.80'])
        s=plan['storage']
        self.assertEqual(s['bytes']['protected'],9)
        self.assertEqual(s['bytes']['current'],9)
        self.assertEqual(s['bytes']['removable'],3)
        self.assertTrue(any('尚待验证' in r['reason'] for r in s['retained']))
        self.assertEqual(s['total_bytes'],sum(p.stat().st_size for p in root.parent.rglob('*') if p.is_file()))
        self.assertTrue(es.cleanup(self.w,dict(action='delete',engine='strata',stamp=plan['stamp']))['ok'])
        after=es.cleanup(self.w,dict(action='preview',engine='strata'))
        self.assertFalse(after['items'])
        self.assertEqual(after['storage']['retained'],s['retained'])
        self.assertEqual(after['storage']['total_bytes'],s['total_bytes']-3)
        shared=shape/'engine'/old/'shared.dll'
        source=shape/'engine'/live/'strata-vision.exe'
        put(shared)
        real_stat=Path.stat
        def linked_stat(path,*args,**kwargs):
            return real_stat(source if path==shared else path,*args,**kwargs)
        with patch.object(Path,'stat',linked_stat):
            report=es.cleanup(self.w,dict(action='preview',engine='strata'))['storage']
        self.assertEqual(report['total_bytes'],after['storage']['total_bytes'])
        self.assertEqual(report['shared'],'3')
        self.assertEqual(report['bytes']['current'],9)
        self.assertEqual(report['bytes']['protected'],9)
