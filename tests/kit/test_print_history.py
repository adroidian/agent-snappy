"""Synthetic offline attempts only. Test real transports and a relocated notebook."""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent
import fabrication
import print_history as h

ROOT = Path(__file__).resolve().parents[2]
A = dict(job_id='run1', printer='demo', revision='r1', sha256='a'*64)
B = dict(A, job_id='run2', revision='r2', sha256='b'*64)
MIXED = dict(machine='completed', inspection='mixed', satisfaction='mixed',
             parts={'ring': dict(inspection='pass', satisfaction='positive', repeat='Round edge'),
                    'clip': dict(inspection='fail', satisfaction='negative', observed='Lifted',
                                 avoid='Narrow foot', hypothesis='Draft?'),
                    'pin': dict(inspection='skipped')},
             actual=dict(grams=12.5, spool_g={'T0': 10}, seconds=0))
WRITE = 'record_print_outcome'
GET = 'get_print_history'
COMPARE = 'compare_print_history'
EXPORT = 'export_print_history'
ARGS = dict(key=A, expected_version=0, outcome=MIXED)


@unittest.skipUnless(os.name == 'posix', 'POSIX private directory adapter')
class History(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.root/'private'
        self.folder.mkdir(mode=0o700)
        self.file = self.folder/'history.json'
        self.env = dict(SNAPPY_OUTPUT=str(self.root/'models'), SNAPPY_HISTORY_DIR=str(self.folder),
                        PATH=os.environ['PATH'], TMPDIR=str(self.root))
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        for key in (A, B):
            h.register(h.Plan.model_validate(dict(key=key, geometry='fastener', parts=['ring','clip','pin','cap'],
                units_on_plate=1, nozzle_mm=0.4, plate='PEI', materials={'T0':'PLA','T1':'PETG'},
                prices={'T0':dict(price=22, net_g=1000)}, currency='USD',
                estimated=dict(grams=12, seconds=600, spool_g={'T0':9, 'T1':3}))))

    def cli(self, op, args, fail=False):
        raw = args if isinstance(args, str) else json.dumps(args)
        p = subprocess.run([sys.executable, str(ROOT/'fabrication.py'), op, '-'], input=raw,
                           text=True, capture_output=True, env=self.env, timeout=30)
        self.assertEqual(p.returncode, 2 if fail else 0, p.stderr)
        if fail:
            self.assertFalse(p.stdout)
            return {}
        return json.loads(p.stdout)

    async def session(self, requests):
        params = StdioServerParameters(command=sys.executable, args=[str(ROOT/'snappy_mcp.py')], env=self.env)
        results = []
        async with stdio_client(params) as pipes, ClientSession(*pipes) as client:
            await client.initialize()
            names = {t.name for t in (await client.list_tools()).tools}
            self.assertTrue({GET, WRITE, COMPARE, EXPORT} <= names)
            self.assertNotIn('register', names)
            for op, args, fail in requests:
                r = await client.call_tool(op, args)
                self.assertEqual(r.model_dump(by_alias=True)['isError'], fail, r.content)
                if not fail:
                    text = r.content[0]
                    assert isinstance(text, TextContent)
                    results.append(json.loads(text.text))
        return results

    async def test_cross_session(self):
        first, = await self.session([(WRITE, ARGS, False)])
        self.assertFalse(first['duplicate'] or first['publication_authorized'])
        self.assertTrue(self.cli(WRITE, ARGS)['duplicate'])
        report = self.cli(GET, dict(key=A))
        self.assertTrue(self.cli(WRITE, dict(ARGS, expected_version=1, outcome=report['latest']))['duplicate'])
        self.assertEqual(report['version'], 1)
        self.assertEqual(report['actual_minus_estimated'], dict(grams=.5, seconds=-600, spool_g={'T0':1,'T1':None}))
        self.assertEqual(report['latest']['machine'], 'completed')
        self.assertEqual(report['latest']['parts']['cap']['satisfaction'], 'unknown')
        self.assertEqual(report['latest']['parts']['clip']['avoid'], 'Narrow foot')
        self.cli(WRITE, dict(key=B, expected_version=0, outcome={}))
        pair = dict(left=A, right=B)
        again, side, exported = await self.session([(GET,dict(key=A),False), (COMPARE,pair,False), (EXPORT,{},False)])
        self.assertEqual(again, report)
        self.assertEqual(side, self.cli(COMPARE, pair))
        self.assertEqual(side['differing_fields'], ['revision','sha256'])
        self.assertIsNone(side['right']['actual_minus_estimated']['grams'])
        for field in ('machine','inspection','satisfaction'):
            self.assertEqual(side['right']['latest'][field], 'unknown')
        self.assertEqual(exported, self.cli(EXPORT, {}))
        restored = self.root/'relocated'
        restored.mkdir(mode=0o700)
        target = restored/'history.json'
        target.touch(mode=0o600)
        target.write_text(json.dumps(exported))
        self.env['SNAPPY_HISTORY_DIR'] = str(restored)
        self.assertEqual(self.cli(GET, dict(key=A)), report)
        self.assertEqual(self.cli(EXPORT, {}), exported)

    async def test_rejections(self):
        original = self.file.read_bytes()
        invalid: list[dict] = [dict(ARGS, key=dict(A, **{k:v})) for k,v in dict(B, printer='other').items()]
        invalid += [dict(ARGS, **change) for change in [dict(expected_version=True), dict(path='elsewhere'),
            dict(outcome='{}'), dict(outcome={'actual':{'grams':-1}}), dict(outcome={'transcript':'no'}),
            dict(outcome={'parts':{'extra':{}}}), dict(outcome={'inspection':'completed'})]]
        await self.session([(WRITE,x,True) for x in invalid] + [(GET,dict(key=dict(A,revision='r2')),True)])
        for args in invalid + ['{"key":{},"key":{}}', '['*2000, '{']:
            self.cli(WRITE, args, True)
        self.assertEqual(self.file.read_bytes(), original)

    def test_versions_and_filters(self):
        self.cli(WRITE, ARGS)
        changed = dict(ARGS, outcome=dict(MIXED, satisfaction='positive'))
        self.cli(WRITE, changed, True)
        self.cli(WRITE, dict(changed, expected_version=1))
        self.cli(WRITE, ARGS, True)
        r = self.cli(GET, dict(key=A))
        self.assertEqual([x['outcome']['satisfaction'] for x in r['reviews']], ['mixed','positive'])
        self.assertFalse(r['publication_authorized'])
        self.assertEqual(self.cli(GET, dict(match={'plate':'smooth'}))['total'], 0)
        self.assertEqual(self.cli(GET, dict(match={'printer':'demo','geometry':'fastener','nozzle_mm':.4}))['total'], 2)

    def test_unsafe_storage(self):
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        for path in ('', 'relative', str(self.root)):
            with patch.dict(os.environ, SNAPPY_HISTORY_DIR=path):
                self.assertNotIn(GET, fabrication.tools())
        self.folder.chmod(0o755)
        self.assertNotIn(WRITE, fabrication.tools())
        self.folder.chmod(0o700)
        self.file.rename(self.root/'original')
        self.file.symlink_to(self.root/'original')
        self.cli(WRITE, ARGS, True)
        self.cli(EXPORT, {}, True)

    def test_lock_and_pin(self):
        before = self.file.read_bytes()
        with h.locked() as (book, _, _fd):
            plan = book.attempts['run1'].plan
            self.cli(WRITE, ARGS, True)
        with self.assertRaises(ValueError):
            h.register(plan)
        with patch.object(h.os, 'replace', side_effect=OSError):
            with self.assertRaises(OSError):
                h.record_print_outcome(plan.key, 0, h.Outcome.model_validate(MIXED))
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(list(self.folder.iterdir()), [self.file])

    def test_machine_is_not_a_rating(self):
        self.cli(WRITE, dict(ARGS, outcome={'machine':'completed'}))
        row = self.cli(GET, dict(key=A))['latest']
        self.assertEqual((row['inspection'], row['satisfaction']), ('unknown','unknown'))
        self.cli(WRITE, dict(ARGS, expected_version=1, outcome=dict(row, satisfaction='negative')))
        row = self.cli(GET, dict(key=A))['latest']
        self.assertEqual((row['inspection'], row['satisfaction']), ('unknown','negative'))

    def test_bad_disk_never_repaired(self):
        for raw in [b'{', b'{"format":"snappy-history-v1","attempts":{},"attempts":{}}',
                    b'{' + b'"x":['*2000, b'{"format":"v2","attempts":{}}', b' '*(h.MAX_BYTES+1)]:
            self.file.write_bytes(raw)
            self.cli(WRITE, ARGS, True)
            self.cli(GET, {}, True)
            self.assertEqual(self.file.read_bytes(), raw)
