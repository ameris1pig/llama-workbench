"""Source and upgrade-package regression checks. No models or real installation needed."""
import builtins
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import symtable
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import builtin_models
import pack_console
import server
import source_bundle
import update_guard
import usage_store


HERE = Path(__file__).resolve().parent


class SourceTests(unittest.TestCase):
    def test_no_missing_module_globals(self):
        def walk(table):
            yield table
            for child in table.get_children():
                yield from walk(child)
        for name in source_bundle.MODULES + ('server',):
            p = HERE / (name + '.py')
            symbols = symtable.symtable(p.read_text(encoding='utf-8'), str(p), 'exec')
            defined = {x.get_name() for x in symbols.get_symbols() if x.is_assigned() or x.is_imported()}
            defined.update(vars(builtins))
            defined.update(('__file__', '__name__', '__class__'))
            missing = {x.get_name() for scope in walk(symbols) for x in scope.get_symbols()
                       if x.is_global() and x.is_referenced() and x.get_name() not in defined}
            self.assertFalse(missing, (name, missing))

    def test_runtime_interfaces(self):
        for name in ('_get_procs_uncached','_psutil_procs','_mag_db_ro','get_gpus','usage_track'):
            self.assertTrue(callable(getattr(server, name)), name)

    def test_catalog_instances_are_independent(self):
        def create():
            return builtin_models.builtin_catalog(Path('weights.gguf'), 'draft.gguf')
        a, b = create(), create()
        a[0]['extra'].append('changed')
        self.assertNotIn('changed', b[0]['extra'])
        self.assertEqual(len({c['id'] for c in a}), len(a))

    def test_source_and_release_frontend(self):
        html = source_bundle.render_html()
        self.assertEqual(server._html_bytes(), html)
        self.assertNotIn(b'wb-include:', html)
        self.assertIn(server.WB_VERSION.encode(), html)
        self.assertIn(b'wb-restore', html)
        self.assertIn(b'wb-login-complete', html)
        if shutil.which('node'):
            for script in re.findall(b'<script>(.*?)</script>', html, re.S):
                subprocess.run(['node', '--check'], input=script, check=True, timeout=20)

    def test_usage_no_double_count_on_missing_sample(self):
        with tempfile.TemporaryDirectory() as folder, patch.multiple(
                usage_store, USAGE_FILE=Path(folder)/'usage.json', USAGE_ACTIVE={},
                _USAGE={'mtime':0,'data':None}, _USAGE_SAVE_TS=0):
            sample = dict(pid=42, id='model', engine='llamacpp', metrics={'tokens_total':12})
            for item in (sample, dict(sample, metrics={}), sample):
                d = usage_store.usage_track([item])
                self.assertEqual(d['sessions'], [])
            d = usage_store.usage_track([])
            self.assertEqual(d['sessions'][0]['tokens_out'],12)
            self.assertEqual(d['model_stats']['model']['engines']['llamacpp']['output'],12)
            self.assertTrue(usage_store.USAGE_FILE.is_file())


class ReleaseTests(unittest.TestCase):
    def test_packaged_upgrade_and_failed_restart(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            wb = root / 'workbench'
            wb.mkdir()
            (root/'MODELS').mkdir()
            target = root/'console.zip'
            pack_console.pack(target)
            g = update_guard
            version = server.WB_VERSION
            plan = g.unpack(target.read_bytes(), version)
            self.assertEqual(len(plan), 27)  # frozen v0.9.5 update manifest
            self.assertEqual(plan['workbench/index.html'], source_bundle.render_html())
            self.assertNotIn(b'from host_probe import', plan['workbench/server.py'])
            g.install(root, plan)
            config = wb/'config.json'
            config.write_bytes(b'{"theme":"test"}')
            with socket.socket() as s:
                s.bind(('127.0.0.1',0))
                port = s.getsockname()[1]
            env = dict(WB_MODELS=str(root/'MODELS'), LOCALAPPDATA=str(root/'profile'),
                       WB_BIND='127.0.0.1', WB_TOKEN='', PYTHONPATH='')
            with patch.dict(os.environ, env):
                proc = g.launch(root, port, version, timeout=25)
                try:
                    self.assertTrue(g.healthy(port,proc.pid,version))
                    self.assertFalse(g.healthy(port,proc.pid+1,version))
                    conn = http.client.HTTPConnection('127.0.0.1',port,timeout=5)
                    try:
                        conn.request('GET','/')
                        self.assertEqual(conn.getresponse().read(),plan['workbench/index.html'])
                        conn.request('GET','/api/models')
                        self.assertEqual(conn.getresponse().status,401)
                    finally:
                        conn.close()
                finally:
                    proc.terminate()
                    proc.wait(timeout=10)
                bad = dict(plan)
                bad['workbench/server.py'] = b'raise SystemExit(2)'
                with patch.object(g, 'download', return_value=bad):
                    prepared = g.prepare(root, version, {'latest':'99.0.0'})
                g.write_json(prepared[0]/'pending.json',prepared[3])
                proc = g.switch(root,port,prepared)
                try:
                    self.assertTrue(g.healthy(port,proc.pid,version))
                    self.assertTrue(g.state(root)['result']['recovered'])
                    self.assertEqual(config.read_bytes(),b'{"theme":"test"}')
                finally:
                    proc.terminate()
                    proc.wait(timeout=10)


class RankingTests(unittest.TestCase):
    def test_input_counts_and_missing_samples(self):
        import performance, sqlite3, time
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            performance.report(folder, folder, [], '7d')
            db = sqlite3.connect(folder/'performance.sqlite')
            try:
                with db:
                    for i, tokens in enumerate((100, None, 25)):
                        db.execute('INSERT INTO samples(key,ts,mid,engine,prompt,output,ms) VALUES(?,?,?,?,?,?,?)',
                                   (str(i),time.time()-1,'model','llama.cpp',tokens,10,200))
            finally:
                db.close()
            row, = performance.report(folder,folder,[],'7d')['groups']
            self.assertEqual((row['input_tokens'],row['input_samples'],row['count']), (125,2,3))

    @unittest.skipUnless(shutil.which('node'), 'Node.js unavailable')
    def test_model_ranking_and_size(self):
        html = source_bundle.render_html().decode()
        functions = html[html.index('function rankModels('):html.index('let rankExpanded=')]
        functions += html[html.index('function librarySize('):html.index('let capacityCatalog')]
        script = r"""
const rows=[{id:'a',output:100,count:1,ms:1000,cached:9,cache_input:10,input_samples:1,input_tokens:20},
            {id:'a',output:100,count:3,ms:9000,cached:1,cache_input:90},
            {id:'b',output:150,count:4,ms:3000,accepted:3,drafted:4}];
const top=key=>rankModels(rows,key)[0];
const verify=(ok)=>{if(!ok) throw Error('ranking assertion failed')};
verify(top('output').id==='a' && top('output').value===200);
verify(top('speed').id==='b' && rankModels(rows,'speed')[1].value===20);
verify(top('average').value===50 && top('duration').value===10);
verify(top('cache').value===10 && top('draft').value===75);
verify(rankModels(rows,'cache').length===1 && rankModels(rows,'input').length===1);
verify(rankModels(rows,'count').every(x=>x.rank===1));
verify(rankModels([],'speed').length===0 && librarySize(0)==='0 B');
verify(librarySize(2**30)==='1.0 GiB' && librarySize(2**40)==='1.00 TiB');
"""
        subprocess.run(['node','-'], input=(functions+script).encode(), check=True, timeout=20)
