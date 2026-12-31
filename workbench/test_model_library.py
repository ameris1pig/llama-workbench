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

    def test_strata_bundle(self):
        ultra=self.put('strata/models/qwen4-35b-a3b/main/ultra/Ultra.gguf')
        self.mark_generated(ultra)
        self.put('strata/models/qwen4-35b-a3b/Qwen4-35B-A3B-PLE-Q4.gguf')
        self.put('strata/models/other/ordinary.gguf')
        self.put('real/model.gguf')
        models = self.refresh()
        self.assertEqual(len(models), 2)
        self.assertEqual(sorted(m['file'] for m in wb.CATALOG), ['real/model.gguf', 'strata/models/other/ordinary.gguf'])
        self.assertTrue(ultra.exists())

    def mark_generated(self, path):
        path.with_name(path.name+'.prepared.json').write_text('{"tool":"converter","source":{"size":100}}')
        self.put((path.parent.relative_to(self.root)/'pack/dense.bin').as_posix())

    def test_moved_runtime_and_real_namesake(self):
        self.mark_generated(self.put('new/location/renamed.gguf'))
        self.put('new/location/standalone.gguf')
        self.put('other/main/ultra/Ultra.gguf')
        self.put('other/main/ultra/Ultra.gguf.prepared.json')
        self.refresh()
        self.assertEqual(sorted(m['file'] for m in wb.CATALOG),
                         ['new/location/standalone.gguf','other/main/ultra/Ultra.gguf'])

    def test_roles_without_filename_hints(self):
        self.put('a.gguf'); self.put('b.gguf'); self.put('c.gguf'); self.put('Draft-7B.gguf')
        data = {'a.gguf':{'general.type':'mmproj'}, 'b.gguf':{'general.architecture':'dflash'},
                'c.gguf':{'general.type':'adapter'}, 'Draft-7B.gguf':{'general.type':'model',
                'general.architecture':'test','test.context_length':8192}}
        with patch.object(model_library,'read_gguf_info',side_effect=lambda p:data[p.name]):
            self.refresh()
        self.assertEqual([c['file'] for c in wb.CATALOG], ['Draft-7B.gguf'])

    def test_library_capacity_deduplicates_shared_files(self):
        a, b = wb.BASE_CATALOG[:2]
        names = set(model_library.parts(a['file']) + model_library.parts(b['file']))
        names.add(a['mmproj'])
        self.assertEqual(a['mmproj'], b['mmproj'])
        for name in names:
            self.put(name)
        self.put('not-in-use/mmproj-F16.gguf')
        self.put('unfinished.gguf.part')
        rows = self.refresh()
        self.assertEqual(len(rows), 2)
        expected = sum((self.root/n).stat().st_size for n in names)
        self.assertEqual(sum(r['library_contribution_bytes'] for r in rows), expected)
        with patch.object(model_library.os, 'walk', side_effect=AssertionError):
            self.assertEqual(sum(r['library_contribution_bytes'] for r in wb.catalog()), expected)
        (self.root/a['mmproj']).unlink()
        self.assertEqual(sum(r['library_contribution_bytes'] for r in self.refresh()),
                         expected-len(b'GGUF-test'))

    def test_nested_family(self):
        for f in ['A-7B-Q4_K_M','A-7B-UD-IQ2_XS','B-7B-Q8_0']:
            self.put('深层/任意/混放/'+f+'.gguf')
        self.put('other/C-9B/Q5_K_M.gguf')
        self.assertEqual(sorted(m['name'] for m in self.refresh()),
                         ['A-7B (Q4_K_M)', 'A-7B (UD-IQ2_XS)', 'B-7B (Q8_0)', 'C-9B (Q5_K_M)'])

    def test_relocated_profile(self):
        self.put('new/path/Foo-Q4.gguf')
        profile = dict(file='old/Foo-Q4.gguf', id='foo', port=12345)
        self.assertEqual(model_library.scan(self.root,[profile])[0]['id'],'foo')
        self.put('second/Foo-Q4.gguf')
        self.assertNotIn('foo',[m['id'] for m in model_library.scan(self.root,[profile])])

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

    def test_builtin_overlay_preserves_fixed_context_and_native_vision(self):
        def s(text):
            b = text.encode()
            return struct.pack('<Q', len(b)) + b
        first = next(c for c in wb.BASE_CATALOG if c['engines'] == ['magnitude'])
        for chunk in model_library.parts(first['file']):
            self.put(chunk)
        blob = b'GGUF' + struct.pack('<I', 3) + struct.pack('<Q', 0) + struct.pack('<Q', 2)
        blob += s('general.architecture') + struct.pack('<I', 8) + s('qwen3')
        blob += s('qwen3.context_length') + struct.pack('<I', 4) + struct.pack('<I', 131072)
        p = self.root/first['file']
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(blob)
        self.put(str(Path(first['file']).parent/'mmproj-F16.gguf'))
        rows = {m['id']: m for m in self.refresh()}
        m = rows[first['id']]
        for field in ('ctx', 'max_ctx', 'ctx_selectable'):
            self.assertEqual(m[field], first[field])
        self.assertFalse(m['vision_selectable'])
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

        self.assertIsNone(pair(name, [name, generic, other]))
        self.assertIsNone(pair(name, [name, 'pack/mmproj-00001-of-00002.gguf']))

    def test_profile_projector_policy(self):
        name = 'pack/Alpha.gguf'
        generic = 'pack/mmproj-F16.gguf'
        chosen = 'other/mmproj-F32.gguf'
        self.put(name)
        self.put(generic)
        def row(**options):
            return model_library.scan(self.root, [dict(file=name, port=1234, **options)])[0]
        self.assertEqual(row()['mmproj'], generic)
        for path in (None, chosen):
            m = row(mmproj=path, vision=True)
            self.assertIsNone(m['mmproj'])
            self.assertFalse(m['vision'])
            self.assertNotIn(generic, model_library.owned(m))
        self.put(chosen)
        m = row(mmproj=chosen, vision=False)
        self.assertEqual(m['mmproj'], chosen)
        self.assertFalse(m['vision'])

    def test_builtin_context_and_vision_defaults_without_header(self):
        for c in wb.BASE_CATALOG:
            for part in model_library.parts(c['file']):
                self.put(part)
            if c.get('mmproj'):
                self.put(c['mmproj'])
        rows = {m['id']: m for m in model_library.scan(self.root, wb.BASE_CATALOG)}
        for c in wb.BASE_CATALOG:
            with self.subTest(profile=c['id']):
                for field in ('ctx', 'max_ctx', 'ctx_selectable', 'mmproj', 'vision'):
                    self.assertEqual(rows[c['id']][field], c[field], field)

    def test_invalid_entries_do_not_hide_good_profiles(self):
        valid = dict(file='sample.gguf', port=12123, ctx=16384, max_ctx=32768,
                     ctx_selectable=False, role='说明')
        self.put(valid['file'])
        with patch.object(wb,'_load_models_extra', return_value={'add': [
                {}, {'file':'a.gguf'}, dict(valid, ctx='bad'), dict(valid,mmproj=[]), valid]}):
            self.assertEqual(len(wb._profiles()),len(wb.BASE_CATALOG)+1)
            m, = self.refresh()
            self.assertEqual((m['role'],m['ctx'],m['max_ctx']),('说明',16384,32768))
            self.assertFalse(m['ctx_selectable'])
            self.assertEqual(wb.resolve_ctx(m,'32')[0],16384)
        with patch.object(wb,'_load_models_extra',return_value={'add':None}):
            self.assertEqual(wb._profiles(),wb.BASE_CATALOG)
