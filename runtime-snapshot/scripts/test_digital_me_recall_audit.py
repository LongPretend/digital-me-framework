#!/usr/bin/env python3
import os,tempfile,unittest,importlib.util,sys,time,json,sqlite3
from pathlib import Path
P=Path(__file__).with_name('digital_me_recall_audit.py'); S=importlib.util.spec_from_file_location('audit',P); M=importlib.util.module_from_spec(S); sys.modules['audit']=M; S.loader.exec_module(M)
class AuditTest(unittest.TestCase):
 def setUp(self): self.t=tempfile.TemporaryDirectory(); M.ROOT=Path(self.t.name); M.DB=M.ROOT/'a.db'
 def tearDown(self): self.t.cleanup()
 # Credential-shaped samples below are inert synthetic redaction fixtures.
 def test_schema_redaction(self):
  samples=('Bearer abc','Authorization: Bearer xyz','Auth: topsecret','token=tok','api_key=key','{"authorization":"Bearer json-secret"}','-----BEGIN RSA PRIVATE KEY-----\nprivate\n-----END RSA PRIVATE KEY-----')
  for sample in samples:
   redacted=M.redact(sample); self.assertNotIn('abc',redacted); self.assertNotIn('xyz',redacted); self.assertNotIn('topsecret',redacted); self.assertNotIn('json-secret',redacted); self.assertNotIn('private',redacted)
  cx=M.connect();
  try: self.assertEqual(cx.execute('select version from schema_meta').fetchone()[0],6)
  finally: cx.close()
 def test_event_candidates(self):
  th,tr=M.register_turn('/x','k','api_key=xyz',False); e=M.record_recall(thread_id=th,turn_id=tr,workspace='/x',task_key='k',query='q',scope='workspace',origin='real',scope_candidates={'workspace':[{'uri':'u','score':1,'layer':'x','selected':True,'selected_rank':1}]}); self.assertTrue(e); cx=M.connect();
  try: self.assertEqual(cx.execute('select count(*) from candidates').fetchone()[0],1)
  finally: cx.close()
 def test_active_hook_turn_resolver_and_close(self):
  self.assertEqual(M.register_turn('/x','','one',False,'s','t1',source='hook'),('s','t1'))
  self.assertEqual(M.register_turn('/x','task','context',False,'s',None),('s','t1'))
  M.register_turn('/x','','two',False,'s','t2',source='hook')
  self.assertEqual(M.resolve_active_ids('s',None,'task'),('s','t2'))
  self.assertEqual(M.resolve_active_ids('s','explicit','task'),('s','explicit'))
  M.close_session('s'); self.assertIsNone(M.active_turn('s'))
 def test_migration_and_retention_keeps_proposal(self):
  cx=M.connect(); cx.execute('update schema_meta set version=1'); cx.commit(); cx.close(); cx=M.connect();
  try: self.assertIn('source_identities',M._cols(cx,'proposals'))
  finally: cx.close()
 def test_proposal_column_mapping_and_orphan_retention(self):
  cx=M.connect(); now=time.time()-20*86400
  cols=('dedup_key','project','topic','target_file','stage','path','first_seen','last_seen','session_count','source_count','source_sessions','evidence','source_identities','evidence_history','sync_status','sync_error')
  cx.execute(f"insert into proposals ({','.join(cols)}) values ({','.join('?' for _ in cols)})",('k','p','t','f','pending','/tmp/p',now,now,2,2,'["s"]','["e"]','["src"]','["e"]','ok',None))
  cx.execute('insert into sessions values(?,?,?,?,?)',('old','/x',now,None,'closed'))
  cx.execute('insert into turns(turn_id,thread_id,turn_key,task_key,query,simple,created_at) values(?,?,?,?,?,?,?)',('turn','old','turn','k','q',0,now)); cx.commit(); cx.close()
  cx=M.connect(); row=cx.execute('select source_identities,evidence_history,sync_status from proposals where dedup_key="k"').fetchone(); self.assertEqual(json.loads(row['source_identities']),['src']); self.assertEqual(json.loads(row['evidence_history']),['e']); self.assertEqual(row['sync_status'],'ok');
  old_event=M.record_recall(thread_id='old',turn_id='old-turn',workspace='/x',task_key='k',query='q',scope='workspace',origin='real',scope_candidates={'workspace':[{'uri':'old','score':1}]})
  cx.execute('update recalls set created_at=? where event_id=?',(now,old_event)); cx.execute('update candidates set event_id=? where event_id=?',('old-event',old_event)); cx.execute('update turns set created_at=? where turn_id=?',(now,'old-turn')); cx.execute('update sessions set started_at=? where thread_id=?',(now,'old')); cx.commit(); cx.close()
  self.assertEqual(M.prune(14),1); cx=M.connect();
  try:
   self.assertIsNone(cx.execute('select 1 from recalls where event_id=?',(old_event,)).fetchone()); self.assertIsNone(cx.execute('select 1 from candidates where event_id=?',(old_event,)).fetchone()); self.assertIsNone(cx.execute('select 1 from turns where turn_id="old-turn"').fetchone()); self.assertIsNone(cx.execute('select 1 from sessions where thread_id="old"').fetchone()); self.assertIsNotNone(cx.execute('select 1 from proposals where dedup_key="k"').fetchone())
  finally: cx.close()

 def test_v3_migration_backup_preservation_and_label_self_heal(self):
  db=M.DB; root=M.ROOT; root.mkdir(parents=True,exist_ok=True)
  cx=sqlite3.connect(db)
  cx.executescript('''create table schema_meta(version integer not null); insert into schema_meta values(3);
   create table sessions(thread_id text primary key,workspace text,started_at real,ended_at real,status text);
   create table turns(turn_id text primary key,thread_id text,turn_key text,task_key text,query text,simple integer,created_at real,source text,status text,updated_at real);
   create table recalls(event_id text primary key,thread_id text,turn_id text,workspace text,task_key text,query text,scope text,index_version text,origin text,cache_source_event_id text,injected_text text,latency_ms integer,fallback integer,error text,created_at real);
   create table candidates(id integer primary key,event_id text,scope text,ordinal integer,selected integer,selected_rank integer,uri text,score real,layer text,tags text,abstract text);
   create table distillations(receipt_id text primary key,thread_id text,turn_id text,project text,topic text,target_file text,outcome text,proposal_path text,evidence text,created_at real);
   create table proposals(dedup_key text primary key,project text,topic text,target_file text,stage text,path text,first_seen real,last_seen real,session_count integer,source_count integer,source_sessions text,evidence text);''')
  full='/path/to/Digital Me'
  cx.execute('insert into turns values(?,?,?,?,?,?,?,?,?,?)',('turn','hook-thread-v3','turn','task','question',0,time.time(),'hook','closed',time.time()))
  cx.execute('insert into recalls values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',('event','recall-audit-e2e-v3','turn',full,'task','question','workspace','v3','real',None,'injected',1,0,None,time.time()))
  cx.commit(); cx.close()
  cx=M.connect()
  try:
   self.assertEqual(cx.execute('select version from schema_meta').fetchone()[0],6)
   self.assertEqual(cx.execute('select query from recalls where event_id="event"').fetchone()[0],'question')
   self.assertEqual(cx.execute('select environment from recalls where event_id="event"').fetchone()[0],'test')
   self.assertEqual(cx.execute('select conversation_label from recalls where event_id="event"').fetchone()[0],'Digital Me · question')
  finally: cx.close()
  self.assertTrue((root/'recall-audit.sqlite3.pre-v4.bak').is_file())
  cx=M.connect()
  try:
   cx.execute('update recalls set query=?,conversation_label=?,display_title=? where event_id="event"',('old','/path/to/Digital Me · old','/path/to/Digital Me · old')); cx.commit()
  finally: cx.close()
  cx=M.connect()
  try:
   self.assertEqual(cx.execute('select conversation_label from recalls where event_id="event"').fetchone()[0],'Digital Me · old')
  finally: cx.close()
if __name__=='__main__': unittest.main()
