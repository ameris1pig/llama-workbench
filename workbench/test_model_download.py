"""Offline regression tests for online model downloads."""
import hashlib
import io
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
import model_download as dl


class Response(io.BytesIO):
    def __init__(self, body, offset=0):
        super().__init__(body[offset:])
        self.status = 206 if offset else 200
        self.headers = {'Content-Range': f'bytes {offset}-{len(body)-1}/{len(body)}',
                        'Content-Length': str(len(body)-offset)}


class QueueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data = {'demo-Q4_K_M.gguf': b'GGUF' + bytes(1200000), 'demo-Q8_0.gguf': b'GGUFsecond'}
        self.catalog = []
        self.calls = []
        self.callback = lambda: None
        self.open = self.normal
        for p in (patch.object(dl, 'manifest', lambda repo: self.info()),
                  patch.object(dl.urllib.request, 'urlopen', lambda req, **kw: self.open(req))):
            p.start()
            self.addCleanup(p.stop)
        dl.snapshot(self.root)

    def info(self):
        return dict(sha='a'*40, siblings=[dict(rfilename=n, size=len(b), lfs={'sha256':hashlib.sha256(b).hexdigest()}) for n,b in self.data.items()])

    def normal(self, req):
        offset = int(req.headers.get('Range','bytes=0-')[6:-1])
        self.calls.append(offset)
        return Response(self.data[req.full_url.split('/')[-1]], offset)

    def action(self, action, **args):
        return dl.online(dict(action=action, repo='org/demo', sha='a'*40, owner='123456abcdef', **args), self.root, self.catalog, self.callback)

    def add(self, index=0):
        result = self.action('online', file=list(self.data)[index])
        self.assertTrue(result['ok'],result)
        return result['id']

    def idle(self):
        for _ in range(2000):
            state = dl.snapshot(self.root)
            if not state['running']:
                return state['tasks']
            time.sleep(.01)
        self.fail('worker did not finish')

    def test_restart_range_and_cancel(self):
        def partial(req):
            response = self.normal(req)
            read = response.read
            def interrupted(n):
                if response.tell():
                    raise ValueError('offline')
                return read(70000)
            response.read = interrupted
            return response
        self.open = partial
        key = self.add()
        self.assertEqual(self.idle()[0]['received'],70000)
        dl._root = None  # force a fresh read of durable state
        state = dl.snapshot(self.root)['tasks'][0]
        self.assertEqual((state['state'],state['owner']),('paused','123456abcdef'))
        self.open = self.normal
        self.assertTrue(self.action('resume',id=key)['ok'])
        self.assertEqual(self.idle(),[])
        self.assertEqual(self.calls,[0,70000])
        name = next(iter(self.data))
        self.assertEqual((self.root/'org__demo'/name).read_bytes(),self.data[name])
        self.assertFalse(self.action('online',file=name)['ok'])

    def test_range_ignored_keeps_prefix(self):
        name = next(iter(self.data))
        def short(req):
            result = Response(self.data[name][:64000])
            result.headers.clear()
            return result
        self.open = short
        key = self.add()
        state = self.idle()[0]
        self.assertEqual(state['received'],64000)
        self.open = lambda req: Response(b'x'*len(self.data[name]))
        self.action('resume',id=key)
        self.assertEqual(self.idle()[0]['received'],64000)
        self.open = lambda req: Response(self.data[name])
        self.action('resume',id=key)
        self.assertEqual(self.idle(),[])
        self.assertEqual((self.root/'org__demo'/name).read_bytes(),self.data[name])

    def test_pause_releases_queue(self):
        gate = threading.Event()
        def block(req):
            gate.wait(3)
            return self.normal(req)
        self.open = block
        first = self.add()
        second = self.add(1)
        self.assertFalse(self.action('online',file=list(self.data)[1])['ok'])
        self.assertEqual([t['state'] for t in dl.snapshot(self.root)['tasks']],['running','queued'])
        self.assertTrue(self.action('pause',id=first)['ok'])
        gate.set()
        self.assertEqual([t['id'] for t in self.idle()],[first])
        self.assertTrue(self.action('cancel',id=first)['ok'])
        self.assertFalse((self.root/'.tmp-hf-queue'/first).exists())
        self.assertFalse((self.root/'.tmp-hf-queue'/second).exists())
        self.assertTrue((self.root/'org__demo'/list(self.data)[1]).is_file())

    def test_revision_and_content(self):
        name = next(iter(self.data))
        dest = self.root/'org__demo'/name
        dest.parent.mkdir()
        old = b'x'*len(self.data[name])
        dest.write_bytes(old)
        row = self.action('variants')['rows'][0]
        self.assertTrue(row['update'] and not row['installed'])
        self.add()
        self.assertEqual(self.idle(),[])
        self.assertEqual(dest.read_bytes(),old)
        self.assertTrue(self.action('variants')['rows'][0]['installed'])
        other = self.root/'renamed.gguf'
        other.write_bytes(self.data[list(self.data)[1]])
        self.catalog.append(dict(file=other.name))
        self.assertTrue(self.action('variants')['rows'][1]['installed'])

    def test_shards_rollback_and_retry(self):
        self.data = {f'weights-{i:05}-of-00002.gguf':b'GGUF'+bytes([i]) for i in (1,2)}
        def fail():
            raise ValueError('refresh failed')
        self.callback = fail
        key = self.add()
        task = self.idle()[0]
        self.assertEqual(task['state'],'failed')
        self.assertFalse(list(self.root.rglob('*.gguf')))
        self.assertEqual(len(list(self.root.rglob('*.part'))),2)
        self.callback = lambda: None
        self.assertTrue(self.action('resume',id=key)['ok'])
        self.assertEqual(self.idle(),[])
        self.assertEqual(len(self.calls),2)
        self.assertEqual(len(list(self.root.rglob('*.gguf'))),2)

    def test_bad_hash_retained_until_cancel(self):
        self.open = lambda req: Response(b'x'*len(next(iter(self.data.values()))))
        key = self.add()
        self.assertEqual(self.idle()[0]['state'],'failed')
        self.assertTrue(list(self.root.rglob('*.bad-*')))
        self.assertTrue(self.action('cancel',id=key)['ok'])
        self.assertFalse(list(self.root.rglob('*.bad-*')))
