"""Failure, cancellation and readback tests without local inference."""
import hashlib
import importlib.util
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('semantic',Path(__file__).with_name('ov-v05-semantic.py'))
sem=importlib.util.module_from_spec(spec);spec.loader.exec_module(sem)

class FakeOV:
    def __init__(self,status='completed',error=None):
        self.status=status;self.error=error;self.posts=0;self.cancels=0
        self.l2='canonical source';self.l0='native abstract';self.l1='native overview';self.submitted=None
    def verify_health(self):return {'version':'0.5.0'}
    def request(self,method,path,body=None):
        if method=='POST':
            self.posts+=1
            self.submitted=body
            if self.error:raise self.error
            return {'status':'accepted','task_id':'test-task'}
        if path.startswith('/api/v1/fs/ls?'):
            return [{'uri':'viking://resources/digital-me/v2/test/note.md','size':16,'isDir':False}]
        if path.startswith('/api/v1/tasks?'):
            return [{'task_id':'test-task','status':self.status,'created_at':time.time()}]
        if '.abstract.md' in path:return self.l0
        if '.overview.md' in path:return self.l1
        return self.l2
    def get_task(self,task_id):return {'status':self.status,'result':{'failed_records':[]}}
    def cancel_task(self,task_id):self.cancels+=1;self.status='cancelled'

class Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir='/private/tmp')
        self.app=Path(self.temp.name)
        self.paths=patch.multiple(sem,APP=self.app,STATE=self.app/'materials-semantic-state.json');self.paths.start()
        self.asset=SimpleNamespace(relative='test/note.md',uri='viking://resources/digital-me/v2/test/note.md',sha256=hashlib.sha256(b'canonical source').hexdigest(),blocked_reason=None)
        self.power=SimpleNamespace(eligible=True)
    def tearDown(self):self.paths.stop();self.temp.cleanup()
    def run_job(self,ov,**kw):
        with patch.object(sem.time,'sleep',return_value=None):
            return sem.run_one([self.asset],url='http://127.0.0.1:1933',power_reader=lambda:self.power,ov=ov,**kw)
    def test_complete_requires_native_summaries_and_unchanged_l2(self):
        ov=FakeOV();self.assertEqual(self.run_job(ov)['status'],'completed')
        self.assertTrue(sem.load()['items'][self.asset.relative]['verified'])
        self.assertTrue((self.app/'recall-generation.json').exists())
        self.assertEqual(self.run_job(ov)['status'],'idle');self.assertEqual(ov.posts,1)
    def test_semantic_reindex_uses_bounded_parent_directory(self):
        ov=FakeOV();self.run_job(ov)
        self.assertEqual(ov.submitted['uri'],'viking://resources/digital-me/v2/test')
        self.assertTrue(ov.submitted['recursive'])
        self.assertEqual(ov.submitted['mode'],'semantic_and_vectors')
    def test_empty_overview_is_failed_not_ready(self):
        ov=FakeOV();ov.l1=''
        with self.assertRaisesRegex(RuntimeError,'native_summary_missing'):self.run_job(ov)
        self.assertEqual(sem.summarize()['failed'],1)
    def test_metadata_only_summary_is_failed_not_ready(self):
        ov=FakeOV();ov.l0='---\ngenerated_by: SemanticProcessor\n---\n\n'
        with self.assertRaisesRegex(RuntimeError,'native_summary_missing'):self.run_job(ov)
        self.assertEqual(sem.summarize()['failed'],1)
    def test_l2_change_is_failed(self):
        ov=FakeOV()
        def completed(task_id):ov.l2='changed';return {'status':'completed'}
        ov.get_task=completed
        with self.assertRaisesRegex(RuntimeError,'changed_canonical'):self.run_job(ov)
        self.assertFalse((self.app/'recall-generation.json').exists())
    def test_power_loss_cancels_and_retains_task_identity(self):
        ov=FakeOV('running')
        reads=iter([SimpleNamespace(eligible=True),SimpleNamespace(eligible=False)])
        with patch.object(sem.time,'sleep',return_value=None):
            result=sem.run_one([self.asset],url='http://127.0.0.1:1933',ov=ov,power_reader=lambda:next(reads))
        self.assertEqual(result['status'],'cancelled');self.assertEqual(ov.cancels,1)
        self.assertEqual(sem.load()['items'][self.asset.relative]['task_id'],'test-task')
    def test_closed_power_gate_does_not_submit(self):
        self.power.eligible=False;ov=FakeOV()
        self.assertEqual(self.run_job(ov)['reason'],'power_gate');self.assertEqual(ov.posts,0)
    def test_uncertain_post_reconciles_without_second_post(self):
        ov=FakeOV(error=TimeoutError())
        self.assertEqual(self.run_job(ov)['status'],'submit_pending')
        self.assertEqual(self.run_job(ov)['status'],'completed');self.assertEqual(ov.posts,1)
    def test_definite_rejection_backs_off_and_releases_heavy_gate(self):
        ov=FakeOV(error=RuntimeError('openviking_http_403'))
        self.assertEqual(self.run_job(ov)['status'],'failed');self.assertFalse(sem.busy())
        self.assertEqual(self.run_job(ov)['status'],'idle');self.assertEqual(ov.posts,1)
    def test_short_budget_does_not_submit(self):
        ov=FakeOV();self.assertEqual(self.run_job(ov,max_seconds=299)['reason'],'cycle_budget')
        self.assertEqual(ov.posts,0)
    def test_nested_directory_is_not_recursively_reprocessed(self):
        ov=FakeOV();original=ov.request
        ov.request=lambda method,path,body=None:([{'uri':self.asset.uri.rsplit('/',1)[0]+'/child','size':0,'isDir':True}] if '/fs/ls?' in path else original(method,path,body))
        self.assertEqual(self.run_job(ov)['status'],'idle');self.assertEqual(ov.posts,0)
    def test_unmanaged_sibling_is_not_reprocessed(self):
        ov=FakeOV();original=ov.request
        ov.request=lambda method,path,body=None:([{'uri':self.asset.uri.rsplit('/',1)[0]+'/other.md','size':16,'isDir':False}] if '/fs/ls?' in path else original(method,path,body))
        self.assertEqual(self.run_job(ov)['status'],'idle');self.assertEqual(ov.posts,0)
    def test_resumed_task_is_not_cancelled_at_observation_window_end(self):
        ov=FakeOV('running')
        sem.save({'items':{self.asset.relative:{'uri':self.asset.uri,'sha256':self.asset.sha256,'task_id':'test-task','status':'running','deadline_epoch':time.time()+600}}})
        result=self.run_job(ov,max_seconds=0)
        self.assertEqual(result['reason'],'observation_window_complete');self.assertEqual(ov.cancels,0)
    def test_material_task_blocks_session_commit(self):
        ctrl=sem.controller_module()
        sem.save({'items':{'test':{'status':'running'}}})
        config={'state_dir':str(self.app/'controller-state')}
        result=ctrl._submit_one_commit(None,None,config,None,True,0)
        self.assertEqual(result['reason'],'native_material_task_in_flight')

if __name__=='__main__':unittest.main(verbosity=2)
