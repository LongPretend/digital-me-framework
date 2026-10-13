#!/usr/bin/env python3
import importlib.util,sys,tempfile,unittest,argparse,os
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent))
P=Path(__file__).with_name('digital-me-context-pack.py'); S=importlib.util.spec_from_file_location('pack',P); M=importlib.util.module_from_spec(S); sys.modules['pack']=M; S.loader.exec_module(M)
class T(unittest.TestCase):
 def test_audit_failure_still_returns_retrieval(self):
  import io,sqlite3
  from unittest.mock import patch
  import digital_me_recall_audit as audit
  for error in (PermissionError('denied'),sqlite3.OperationalError('readonly')):
   with self.subTest(error=type(error).__name__), patch.object(audit,'connect',side_effect=error), patch.object(M,'read_state',return_value={}), patch.object(M,'load_cache',return_value=None), patch.object(M,'build',return_value=('RECALL RESULT',True,{},None,{'triggered':False})), patch.object(M,'save_cache') as cache, patch.object(M,'OV_BIN',Path(__file__)), patch.object(M,'LOCAL_CONFIG',Path(__file__)), patch.object(M,'MIGRATION_LOCK',Path('/nonexistent-recall-test-lock')), patch.object(sys,'argv',['pack','--thread-id','test-thread','--turn-id','test-turn','audit test']), patch('sys.stdout',new_callable=io.StringIO) as out, patch('sys.stderr',new_callable=io.StringIO) as err:
    self.assertEqual(M.main(),0)
    self.assertIn('RECALL RESULT',out.getvalue())
    self.assertIn('audit evidence incomplete',err.getvalue())
    cache.assert_not_called()
 def test_cache_schema_in_key(self):
  a=argparse.Namespace(task_key='k',scope='auto',include_private=False,include_unconfirmed=False); self.assertNotEqual(M.cache_key(a,'q','v'),M.cache_key(a,'q','v2'))
 def test_rerank_audit_alignment(self):
  xs=[{'uri':'u','score':.9,'tags':['layer=x','lifecycle=active','default_recall=true'],'abstract':'a'}]; s=M.rerank(xs,3); a=M._audit_items(xs,s); self.assertTrue(a[0]['selected']); self.assertEqual(a[0]['selected_rank'],1)
 def test_simple_pattern(self): self.assertTrue(M.SIMPLE_PATTERN.search('翻译 hello'))
 def test_fallback_on_health_failure(self):
  a=argparse.Namespace(scope='workspace',include_private=False,include_unconfirmed=False); old=M.find
  try:
   M.find=lambda *x,**k: (_ for _ in ()).throw(RuntimeError('health failure'))
   out,ok,items,err,hydration=M.build(a,'q'); self.assertFalse(ok); self.assertIn('回退',out); self.assertIn('health failure',err); self.assertIsNone(hydration)
  finally: M.find=old
 def test_workspace_and_memory_share_bounded_budget(self):
  a=argparse.Namespace(scope='workspace',include_private=False,include_unconfirmed=False)
  old=M.find
  try:
   M.find=lambda prompt,uri,*x,**k: [
    {'uri':uri+'/item','score':.9,'tags':['lifecycle=active','default_recall=true'],'abstract':'x'*900}
   ]
   out,ok,items,err,hydration=M.build(a,'project memory')
   self.assertTrue(ok)
   self.assertIn('Workspace L0 candidates',out)
   self.assertIn('Session memory candidates',out)
   body=''.join(line for line in out.splitlines() if line.startswith('  ') or line.startswith('- 1.'))
   self.assertLessEqual(len(body),M.WORKSPACE_MEMORY_LIMIT+250)
  finally: M.find=old
 def test_memory_query_uses_all_memory_levels(self):
  a=argparse.Namespace(scope='workspace',include_private=False,include_unconfirmed=False)
  calls=[];old=M.find
  try:
   def fake(prompt,uri,limit,tags=None,timeout=12,levels='0'):
    calls.append((uri,levels));return []
   M.find=fake;M.build(a,'memory preference')
   self.assertIn((M.WORKSPACE_URI,'0'),calls)
   self.assertIn((M.MEMORY_URI,'0,1,2'),calls)
  finally:M.find=old
 def test_find_result_accepts_memory_bucket(self):
  old_run=M.subprocess.run
  try:
   class R:
    returncode=0;stderr='';stdout='{"result":{"memories":[{"uri":"m","score":1}]}}'
   M.subprocess.run=lambda *a,**k:R()
   self.assertEqual(M.find('q','u',1)[0]['uri'],'m')
  finally:M.subprocess.run=old_run
 def test_timeout_fallback(self):
  import subprocess
  a=argparse.Namespace(scope='workspace',include_private=False,include_unconfirmed=False); old=M.find
  try:
   M.find=lambda *x,**k: (_ for _ in ()).throw(subprocess.TimeoutExpired('ov',12))
   out,ok,items,err,hydration=M.build(a,'q'); self.assertFalse(ok); self.assertIn('回退',out); self.assertIsNone(hydration)
  finally: M.find=old
if __name__=='__main__': unittest.main()
