import importlib.util
import io
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('query',Path(__file__).with_name('ov-v05-query.py'))
query=importlib.util.module_from_spec(spec);spec.loader.exec_module(query)

class FakeOV:
    def __init__(self):self.calls=[];self.fail=False
    def verify_health(self):return {'version':'0.5.0'}
    def request(self,method,path,body=None):
        self.calls.append((method,path,body))
        if self.fail and '/search/search' in path:raise TimeoutError()
        return {'resources':[]}
    def append_batch(self,sid,messages):self.calls.append(('APPEND',sid,messages))

class Tests(unittest.TestCase):
    def setUp(self):
        self.ov=FakeOV();self.power=SimpleNamespace(ac=True,charged=True,percent=100,thermal_normal=True)
        ctrl=SimpleNamespace(OVHTTP=lambda *a,**kw:self.ov,read_power_status=lambda:self.power)
        self.mock=patch.object(query,'load_controller',return_value=ctrl);self.mock.start()
        self.stdout=patch('sys.stdout',new_callable=io.StringIO);self.stdout.start()
    def tearDown(self):self.stdout.stop();self.mock.stop()
    def test_auto_stays_fast_without_session(self):
        query.main(['test'])
        self.assertEqual([c[1] for c in self.ov.calls],['/api/v1/search/find'])
    def test_low_battery_prevents_deep_submission(self):
        self.power.percent=84;query.main(['test','--mode','thinking'])
        self.assertEqual(self.ov.calls,[])
    def test_charging_on_ac_allows_explicit_deep_query(self):
        self.power.charged=False;query.main(['test','--mode','thinking'])
        self.assertIn('/api/v1/search/search',[c[1] for c in self.ov.calls])
    def test_thermal_gate_still_prevents_deep_query(self):
        self.power.thermal_normal=False;query.main(['test','--mode','thinking'])
        self.assertEqual(self.ov.calls,[])
    def test_deep_has_context_and_cleanup_and_never_commits(self):
        query.main(['test','--mode','thinking','--context','previous question'])
        paths=[c[1] for c in self.ov.calls]
        self.assertIn('/api/v1/search/search',paths)
        search=next(c for c in self.ov.calls if c[1]=='/api/v1/search/search')
        self.assertIn('session_id',search[2]);self.assertNotIn('mode',search[2])
        self.assertEqual(self.ov.calls[-1][0],'DELETE')
        self.assertFalse(any('commit' in c[1] for c in self.ov.calls))
    def test_deep_failure_still_cleans_ephemeral_session(self):
        self.ov.fail=True
        with self.assertRaises(TimeoutError):query.main(['test','--mode','thinking'])
        self.assertEqual(self.ov.calls[-1][0],'DELETE')
    def test_scope_rejects_other_accounts(self):
        with self.assertRaises(ValueError):query.main(['test','--target','viking://user/other/memories'])
        self.assertFalse(self.ov.calls)

if __name__=='__main__':unittest.main(verbosity=2)
