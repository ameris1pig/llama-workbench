import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import server as wb
import model_library


class LibraryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.multiple(wb, MODELS=self.root, CATALOG=[], PENDING={},
                             CONFIG_FILE=self.root/'settings.json', _magnitude_config=lambda:(None,None),
                             _psutil_procs=lambda:[], mag_state=lambda force:{})
        env.start()
        self.addCleanup(env.stop)

    def put(self, name):
        p = self.root/name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b'GGUF-test')
        return p

    def refresh(self):
        result = wb.models_edit(dict(action='refresh'))
        self.assertTrue(result['ok'], result.get('error'))
        return result['models']

    def test_inventory(self):
        self.assertEqual(self.refresh(), [])
        for name in ['.parts_x/m.gguf', 'mmproj-F16.gguf', 'dflash-m.gguf', 'm.gguf.part', 'dir/x-00001-of-00002.gguf']:
            self.put(name)
        self.assertEqual(self.refresh(), [])
        self.put('dir/x-00002-of-00002.gguf')
        self.assertEqual(len(self.refresh()), 1)
        self.put('x.gguf')
        with patch.object(wb.model_library,'scan',side_effect=AssertionError):
            self.assertEqual(len(wb.catalog()), 1)
        self.assertEqual(len(self.refresh()), 2)
        empty=self.root/'empty'
        empty.mkdir()
        self.assertEqual(wb.save_models_dir(str(empty))['models'], [])

    def test_strata_pack_stays_out_of_list(self):
        ultra=self.put('strata/models/qwen4-35b-a3b/main/ultra/Ultra.gguf')
        self.put('strata/models/qwen4-35b-a3b/Qwen4-35B-A3B-PLE-Q4.gguf')
        self.put('real/model.gguf')
        self.assertEqual([m['name'] for m in self.refresh()], ['model'])
        self.assertTrue(ultra.exists())

    def test_remove(self):
        first, second = wb.BASE_CATALOG[:2]
        files = [self.put(f) for c in (first,second) for f in wb.model_library.parts(c['file'])]
        shared = self.put(first['mmproj'])
        self.assertEqual(len(self.refresh()), 2)
        mid=first['id']
        plan=wb.models_edit(dict(action='preview-remove', id=mid))
        self.assertEqual(set(plan['files']), set(map(str,files[:2])))
        req=dict(action='remove', id=mid, stamp=plan['stamp'])
        with patch.object(wb,'_psutil_procs',return_value=[{'cmd':str(files[0])}]):
            self.assertFalse(wb.models_edit(req)['ok'])
        self.assertFalse(wb.models_edit(dict(action='remove',id=mid))['ok'])
        files[0].write_bytes(b'GGUF-changed')
        self.assertFalse(wb.models_edit(req)['ok'])
        req['stamp']=wb.models_edit(dict(action='preview-remove',id=mid))['stamp']
        self.assertTrue(wb.models_edit(req)['ok'])
        self.assertFalse(any(p.exists() for p in files[:2]))
        self.assertTrue(all(p.exists() for p in files[2:]+[shared]))
        self.assertEqual(len(self.refresh()), 1)

    def test_exclusive_auxiliary(self):
        c=next(c for c in wb.BASE_CATALOG if c.get('dspine'))
        main=self.put(c['file'])
        draft=self.put(c['draft'])
        plan=wb.models_edit(dict(action='preview-remove',id=c['id']))
        self.assertEqual(set(plan['files']), {str(main),str(draft)})
        self.assertTrue(wb.models_edit(dict(action='remove',id=c['id'],stamp=plan['stamp']))['ok'])
        self.assertFalse(main.exists() or draft.exists())
        self.assertEqual(self.refresh(), [])

    def test_probe_gguf_and_mmproj(self):
        def put_gguf(name, arch='qwen2', ctx=32768):
            def s(text):
                b = text.encode()
                return struct.pack('<Q', len(b)) + b
            kvs = [(s('general.architecture'), 8, s(arch)),
                   (s(arch + '.context_length'), 4, struct.pack('<I', ctx))]
            blob = b'GGUF' + struct.pack('<I', 3) + struct.pack('<Q', 0) + struct.pack('<Q', len(kvs))
            for key, typ, val in kvs:
                blob += key + struct.pack('<I', typ) + val
            p = self.root/name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(blob)
            return p
        put_gguf('pack/Qwen2-7B-Q4_K_M.gguf', 'qwen2', 32768)
        self.put('pack/mmproj-F16.gguf')
        rows = self.refresh()
        self.assertEqual(len(rows), 1)
        m = rows[0]
        self.assertEqual(m['max_ctx'], 32768)
        self.assertEqual(m['ctx'], 8192)
        self.assertTrue(m['vision'])
        self.assertTrue(m['vision_selectable'])
        self.assertEqual(m['engines'], ['llamacpp'])
        info = model_library.read_gguf_info(self.root/'pack/Qwen2-7B-Q4_K_M.gguf')
        self.assertEqual(info.get('general.architecture'), 'qwen2')

    def test_builtin_overlay_still_probes_vision(self):
        def s(text):
            b = text.encode()
            return struct.pack('<Q', len(b)) + b
        first = next(c for c in wb.BASE_CATALOG if not c['file'].endswith('-00001-of-00002.gguf') and not c.get('dspine'))
        blob = b'GGUF' + struct.pack('<I', 3) + struct.pack('<Q', 0) + struct.pack('<Q', 2)
        blob += s('general.architecture') + struct.pack('<I', 8) + s('qwen3')
        blob += s('qwen3.context_length') + struct.pack('<I', 4) + struct.pack('<I', 131072)
        p = self.root/first['file']
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(blob)
        self.put(str(Path(first['file']).parent/'mmproj-F16.gguf'))
        rows = {m['id']: m for m in self.refresh()}
        m = rows[first['id']]
        self.assertEqual(m['max_ctx'], 131072)
        self.assertTrue(m['vision'])

    def test_projection_identity(self):
        name = 'pack/TextOnly-7B.gguf'
        other = 'pack/mmproj-OtherVision.gguf'
        generic = 'pack/mmproj-F16.gguf'
        exact = 'pack/mmproj-TextOnly-7B-F16.gguf'
        pair = model_library.pair_mmproj
        self.assertIsNone(pair(name, [name, other]))
        self.assertIsNone(pair(name, [name, 'pack/Other.gguf', generic]))
        self.assertIsNone(pair(name, [name, exact, 'pack/mmproj-TextOnly-7B-F32.gguf']))
        self.assertEqual(pair(name, [name, exact, other]), exact)
