import io
import json
import os
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import pack_console
import server as wb
import update_guard as guard


class UpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.site = self.root / 'workbench'
        self.site.mkdir()
        self.old = {'index.html': 'old', 'server.py': 'old = True', 'config.json': 'private',
                    'version.json': json.dumps({'version': wb.WB_VERSION})}
        for name, content in self.old.items():
            (self.site / name).write_text(content)
        self.plan = {name: b'pass' for name in guard.NAMES}
        self.plan[guard.META] = json.dumps(dict(version='1.0.0', github=wb.WB_GITHUB)).encode()
        self.lock = threading.Lock()
        env = patch.multiple(wb, HERE=self.site, ROOT=self.root, _RESTART_LOCK=self.lock,
                             ENGINE_JOBS={}, PENDING={}, BIND_HOST='127.0.0.1')
        env.start()
        self.addCleanup(env.stop)

    def package(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as z:
            for n, data in self.plan.items():
                z.writestr(n, data)
            z.writestr('README-升级.txt', 'notes')
        return stream.getvalue()

    def prepare(self):
        with patch.object(guard, 'download', return_value=self.plan):
            return guard.prepare(self.root, wb.WB_VERSION, {'latest':'1.0.0'})

    def check_old(self):
        for n, content in self.old.items():
            self.assertEqual((self.site / n).read_text(), content)
        self.assertFalse((self.site / 'access.py').exists())

    def test_partial_install(self):
        prepared = self.prepare()
        replace = os.replace
        def fail(src, dst):
            if dst.name == 'server.py' and Path(src).read_bytes() == b'pass':
                raise PermissionError('busy')
            replace(src, dst)
        with patch.object(os, 'replace', side_effect=fail), patch.object(guard, 'launch'):
            guard.switch(self.root, 1, prepared)
        self.assertTrue(guard.state(self.root)['result']['recovered'])
        self.check_old()

    def test_restart_rejected(self):
        with patch.object(guard, 'launch', side_effect=[RuntimeError('failed'), object()]) as launch:
            guard.switch(self.root, 1, self.prepare())
        self.assertEqual(launch.call_count, 2)
        self.check_old()

    def test_invalid_package(self):
        self.plan['workbench/server.py'] = b'def bad('
        with self.assertRaises(SyntaxError):
            guard.unpack(self.package(), '1.0.0')
        self.check_old()

    def test_manual_restore(self):
        with patch.object(guard, 'launch'):
            guard.switch(self.root, 1, self.prepare())
            self.assertEqual((self.site/'config.json').read_text(), 'private')
            guard.switch(self.root, 1, guard.prepare(self.root, '1.0.0'), True)
        self.check_old()

    def test_release_allowlist(self):
        self.assertTrue(all(p.is_file() for p in pack_console.files()))
        self.assertEqual(guard.unpack(self.package(), '1.0.0'), self.plan)
        self.plan['workbench/config.json'] = b'no'
        with self.assertRaises(ValueError):
            guard.unpack(self.package(), '1.0.0')
        self.assertFalse({'config.json','private.py','models_extra.json'} & set(guard.PUBLIC_FILES))

    def test_rollback_blocked_preserves_backup(self):
        prepared = self.prepare()
        with patch.object(guard, 'install', side_effect=PermissionError('busy')):
            with self.assertRaises(PermissionError):
                guard.switch(self.root, 1, prepared)
        self.assertEqual((prepared[1]/'workbench/index.html').read_text(), 'old')
        self.assertFalse(guard.state(self.root)['result']['recovered'])

    def test_asset_required(self):
        for assets in ([], [{'name':'other-console.zip'}]):
            with self.assertRaises(ValueError):
                guard.release(dict(tag_name='v1.0.0',assets=assets))

    def test_digest_mismatch(self):
        data = self.package()
        with patch.object(guard.urllib.request,'urlopen',return_value=io.BytesIO(data)):
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                guard.download(dict(zip='https://example.invalid/test',size=len(data),digest='0'*64))
        self.check_old()

    def test_busy(self):
        with patch.dict(wb.model_download.job, running=True):
            self.assertFalse(wb.apply_workbench_update()['ok'])
        with patch.dict(wb.ENGINE_JOBS, test={'state':'queued'}):
            self.assertFalse(wb.apply_workbench_update()['ok'])
        self.assertFalse(self.lock.locked())

    def test_thread_failure(self):
        with patch.object(wb,'workbench_update',return_value=dict(ok=True,newer=True,latest='1.0.0')), patch.object(
                guard,'download',return_value=self.plan), patch.object(threading.Thread,'start',side_effect=RuntimeError('busy')):
            self.assertFalse(wb.apply_workbench_update()['ok'])
        self.assertFalse(self.lock.locked())
        self.assertFalse(guard.state(self.root)['pending'])
        self.check_old()
