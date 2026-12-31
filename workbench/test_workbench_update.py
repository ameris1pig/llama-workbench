import io
import os
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import pack_console
import server as wb


class UpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.site = self.root / 'workbench'
        self.site.mkdir()
        self.old = {'index.html': 'old', 'server.py': 'old = True', 'config.json': 'private'}
        for name, content in self.old.items():
            (self.site / name).write_text(content)
        self.data = {'a.py': 'added = True', 'server.py': 'updated = True',
                     'index.html': 'new', 'config.json': 'replace', 'version.json': '{"version":"1.0"}'}
        self.lock = threading.Lock()
        env = patch.multiple(wb, HERE=self.site, ROOT=self.root, _RESTART_LOCK=self.lock,
                             workbench_update=lambda **kw: dict(ok=True, newer=True, latest='1.0',
                                                               zip='https://example.invalid/test'))
        env.start()
        self.addCleanup(env.stop)

    def run_update(self, restart=True):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as z:
            for name, text in self.data.items():
                z.writestr('workbench/' + name, text)
        stream.seek(0)
        with patch.object(wb.urllib.request, 'urlopen', return_value=stream), patch.object(
                wb, '_start_restart_worker', return_value=dict(ok=restart)):
            return wb.apply_workbench_update()

    def check_old(self):
        self.assertFalse(self.lock.locked())
        self.assertEqual({p.name: p.read_text() for p in self.site.iterdir()}, self.old)

    def test_partial_install(self):
        replace = os.replace
        def fail(src, dst):
            if dst.name == 'server.py':
                raise PermissionError('busy')
            replace(src, dst)
        with patch.object(os, 'replace', side_effect=fail):
            self.assertIn('已回滚', self.run_update()['error'])
        self.check_old()

    def test_restart_rejected(self):
        self.assertFalse(self.run_update(False)['ok'])
        self.check_old()

    def test_invalid_package(self):
        self.data['server.py'] = 'def broken('
        self.assertFalse(self.run_update()['ok'])
        self.check_old()

    def test_success_and_busy(self):
        self.assertTrue(self.run_update()['ok'])
        self.assertEqual((self.site / 'config.json').read_text(), 'private')
        self.assertEqual((self.site / 'index.html').read_text(), 'new')
        self.assertFalse(self.run_update()['ok'])

    def test_release_allowlist(self):
        self.assertTrue(all(p.is_file() for p in pack_console.files()))
        (self.site / 'private.py').touch()
        with patch.multiple(pack_console, HERE=self.site, ROOT=self.root):
            names = {p.name for p in pack_console.files()}
            self.assertFalse(names & {'private.py', 'models_extra.json', 'config.json'})

    def test_rollback_blocked_preserves_backup(self):
        replace = os.replace
        def fail(src, dst):
            if dst.name == 'server.py' or ('backup' in src.parts and dst.name == 'index.html'):
                raise PermissionError('busy')
            replace(src, dst)
        with patch.object(os, 'replace', side_effect=fail):
            self.assertIn('回滚未完成', self.run_update()['error'])
        backup, = self.site.glob('.update-*/backup/workbench/index.html')
        self.assertEqual(backup.read_text(), 'old')
        self.assertFalse((self.site / 'a.py').exists())
        self.assertFalse(self.lock.locked())
