#!/usr/bin/env python3
from __future__ import annotations
import hashlib,json,os,re,shutil,sqlite3,time,uuid
from pathlib import Path
from typing import Any
SCHEMA_VERSION=6
# Shared by CLI, hooks and dashboard; independent of the caller's cwd.
ROOT=Path(os.environ.get('DIGITAL_ME_RECALL_AUDIT_DIR',str(Path(__file__).resolve().parent.parent/'tmp/digital-me-recall-audit')))
DB=Path(os.environ.get('DIGITAL_ME_RECALL_AUDIT_DB',str(ROOT/'recall-audit.sqlite3')))
ROOT=DB.parent
PATTERNS=[re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----'),re.compile(r'(?i)((?:auth(?:orization)?|bearer)\s*:\s*bearer\s+|(?:auth(?:orization)?|bearer)\s*:\s*|bearer\s+|api[_-]?key\s*[:=]\s*|token\s*[:=]\s*|password\s*[:=]\s*|secret\s*[:=]\s*)([^\s,;"}]+)'),re.compile(r'(?i)("(?:auth|authorization|api[_-]?key|token|password|secret)"\s*:\s*")([^"]+)(")')]
def redact(v:Any)->Any:
 if isinstance(v,str):
  for p in PATTERNS: v=p.sub(lambda m:(m.group(1)+'[REDACTED]'+(m.group(3) if m.lastindex and m.lastindex>=3 else '')) if m.lastindex else '[REDACTED_PRIVATE_KEY]',v)
  return v
 if isinstance(v,list): return [redact(x) for x in v]
 if isinstance(v,dict): return {k:redact(x) for k,x in v.items()}
 return v
def _cols(cx,t): return {r[1] for r in cx.execute(f'pragma table_info({t})')}
def _backup_before_v4() -> None:
 """Keep one recoverable pre-v4 snapshot before changing an existing DB."""
 if not DB.is_file():
  return
 backup = ROOT / "recall-audit.sqlite3.pre-v4.bak"
 if not backup.exists():
  shutil.copy2(DB, backup)
  os.chmod(backup, 0o600)

def _classify_environment(value: str | None, *parts: str | None) -> str:
 text = " ".join(str(x or "") for x in parts).lower()
 if value in {"production", "demo", "test"}:
  return value
 if any(token in text for token in ("recall-audit-e2e", "distill-correction-e2e", "hook-thread", "fixture", "test proposal", "e2e")):
  return "test"
 if any(token in text for token in ("demo", "sample")):
  return "demo"
 return "production"

def conversation_label(workspace: str | None, query: str | None) -> str:
 """Deterministic user-facing label; no model call and no full thread id."""
 base = Path(str(workspace or "Workspace")).name or "Workspace"
 excerpt = re.sub(r"\s+", " ", str(query or "未命名任务")).strip()
 if len(excerpt) > 54:
  excerpt = excerpt[:53].rstrip() + "…"
 return f"{base} · {excerpt}"

def normalize_conversation_label(label: str | None, workspace: str | None, query: str | None) -> str:
 """Normalize old path-based labels without changing already-canonical labels."""
 if workspace:
  return conversation_label(workspace, query)
 raw = str(label or "").strip()
 if " · " in raw:
  prefix, excerpt = raw.split(" · ", 1)
  if prefix.startswith("/"):
   prefix = Path(prefix).name or "Workspace"
  return conversation_label(prefix, excerpt or query)
 return conversation_label("Workspace", query or raw)

def requested_layers(value: str | list[str] | tuple[str, ...] | None, scope: str | None = None) -> list[str]:
 if isinstance(value, str):
  try: parsed = json.loads(value)
  except (TypeError, json.JSONDecodeError): parsed = [x for x in value.split(",") if x]
 else:
  parsed = value
 result = [str(x) for x in (parsed or ([scope] if scope else [])) if str(x)]
 return list(dict.fromkeys(result))

def connect()->sqlite3.Connection:
 existing_before=DB.is_file(); ROOT.mkdir(parents=True,exist_ok=True); os.chmod(ROOT,0o700); cx=sqlite3.connect(DB); cx.row_factory=sqlite3.Row; cx.execute('pragma foreign_keys=on'); cx.execute('pragma journal_mode=wal')
 cx.executescript('''CREATE TABLE IF NOT EXISTS schema_meta(version INTEGER NOT NULL);CREATE TABLE IF NOT EXISTS sessions(thread_id TEXT PRIMARY KEY,workspace TEXT,started_at REAL,ended_at REAL,status TEXT);CREATE TABLE IF NOT EXISTS turns(turn_id TEXT PRIMARY KEY,thread_id TEXT,turn_key TEXT,task_key TEXT,query TEXT,simple INTEGER,created_at REAL,source TEXT,status TEXT,updated_at REAL,environment TEXT,conversation_label TEXT,display_title TEXT,workspace TEXT);CREATE TABLE IF NOT EXISTS recalls(event_id TEXT PRIMARY KEY,thread_id TEXT,turn_id TEXT,workspace TEXT,task_key TEXT,query TEXT,scope TEXT,index_version TEXT,origin TEXT,cache_source_event_id TEXT,injected_text TEXT,latency_ms INTEGER,fallback INTEGER,error TEXT,created_at REAL,environment TEXT,requested_layers TEXT,conversation_label TEXT,display_title TEXT);CREATE TABLE IF NOT EXISTS candidates(id INTEGER PRIMARY KEY,event_id TEXT,scope TEXT,ordinal INTEGER,selected INTEGER,selected_rank INTEGER,uri TEXT,score REAL,layer TEXT,tags TEXT,abstract TEXT);CREATE TABLE IF NOT EXISTS distillations(receipt_id TEXT PRIMARY KEY,thread_id TEXT,turn_id TEXT,project TEXT,topic TEXT,target_file TEXT,outcome TEXT,proposal_path TEXT,evidence TEXT,created_at REAL,environment TEXT);CREATE TABLE IF NOT EXISTS proposals(dedup_key TEXT PRIMARY KEY,project TEXT,topic TEXT,target_file TEXT,stage TEXT,path TEXT,first_seen REAL,last_seen REAL,session_count INTEGER,source_count INTEGER,source_sessions TEXT,evidence TEXT,environment TEXT);''')
 meta=cx.execute('select version from schema_meta limit 1').fetchone()
 if not meta:
  cx.execute('insert into schema_meta values(1)'); meta=(1,)
 current=int(meta[0])
 if current < 4 and existing_before:
  cx.execute('pragma wal_checkpoint(passive)')
  _backup_before_v4()
 # Idempotent v1 -> v2 migration.
 for col,typ in [('source_identities','TEXT'),('evidence_history','TEXT'),('sync_status','TEXT'),('sync_error','TEXT')]:
  if col not in _cols(cx,'proposals'): cx.execute(f'alter table proposals add column {col} {typ}')
 for col,typ in [('sync_status','TEXT'),('sync_error','TEXT')]:
  if col not in _cols(cx,'distillations'): cx.execute(f'alter table distillations add column {col} {typ}')
 for table, columns in {
  'turns': [('environment','TEXT'),('conversation_label','TEXT'),('display_title','TEXT'),('workspace','TEXT')],
  'recalls': [('environment','TEXT'),('requested_layers','TEXT'),('conversation_label','TEXT'),('display_title','TEXT')],
  'distillations': [('environment','TEXT')],
  'proposals': [('environment','TEXT')],
 }.items():
  for col,typ in columns:
   if col not in _cols(cx,table): cx.execute(f'alter table {table} add column {col} {typ}')
 for col,typ in [('source','TEXT'),('status','TEXT'),('updated_at','REAL')]:
  if col not in _cols(cx,'turns'): cx.execute(f'alter table turns add column {col} {typ}')
 cx.execute("update turns set source=coalesce(source,'legacy'),status=coalesce(status,'closed'),updated_at=coalesce(updated_at,created_at),environment=coalesce(environment,'production'),conversation_label=coalesce(conversation_label,substr(query,1,54)),display_title=coalesce(display_title,substr(query,1,54))")
 cx.execute("update recalls set environment=coalesce(environment,'production'),requested_layers=coalesce(requested_layers,scope)")
 for table in ('turns','recalls'):
  rows=cx.execute(f"select rowid,* from {table} where workspace is not null or conversation_label is not null or display_title is not null").fetchall()
  for row in rows:
   d=dict(row); label=normalize_conversation_label(d.get('conversation_label'),d.get('workspace'),d.get('query')); title=normalize_conversation_label(d.get('display_title'),d.get('workspace'),d.get('query'))
   if label != d.get('conversation_label') or title != d.get('display_title'):
    cx.execute(f"update {table} set conversation_label=?,display_title=? where rowid=?",(label,title,d['rowid']))
 cx.execute("update distillations set environment=coalesce(environment,'production')")
 cx.execute("update proposals set environment=coalesce(environment,'production')")
 # Known historical fixtures remain available for audit but are hidden from the default monitor.
 for table in ('turns','recalls','distillations'):
  cx.execute(f"update {table} set environment='test' where lower(coalesce(thread_id,'')) like '%recall-audit-e2e%' or lower(coalesce(thread_id,'')) like '%distill-correction-e2e%' or lower(coalesce(thread_id,'')) like '%hook-thread%'")
 cx.execute("update proposals set environment='test' where lower(coalesce(path,'')) like '%e2e%' or lower(coalesce(topic,'')) like '%e2e%' or lower(coalesce(topic,'')) like '%test%'")
 cx.execute('''create table if not exists fact_reads(
   read_id text primary key, thread_id text, turn_id text, task_key text,
   content_identity text, canonical_path text, source text,
   local_sha256 text, ov_sha256 text, fallback integer,
   duplicate_suppressed integer, semantic_refresh integer,
   snapshot_commit text, created_at real, environment text)''')
 # V10.2 progressive disclosure: per-recall L2 hydration receipts.
 cx.execute('''create table if not exists hydrations(
   hydration_id text primary key, event_id text, thread_id text, turn_id text,
   triggered integer, trigger_reasons text, l2_candidates text, l2_selected text,
   ambiguity integer, section_sha256s text, source_verify text,
   fallback integer, error text, latency_ms integer,
   created_at real, environment text)''')
 cx.executescript('create index if not exists idx_recalls_thread_turn on recalls(thread_id,turn_id);create index if not exists idx_candidates_event on candidates(event_id);create index if not exists idx_distill_thread_turn on distillations(thread_id,turn_id);create index if not exists idx_turns_active on turns(thread_id,status,updated_at);create index if not exists idx_fact_reads_thread_turn on fact_reads(thread_id,turn_id);create index if not exists idx_hydrations_event on hydrations(event_id);')
 cx.execute('update schema_meta set version=?',(SCHEMA_VERSION,)); cx.commit(); os.chmod(DB,0o600); return cx
def resolve_ids(thread_id=None,turn_id=None,task_key=''):
 thread=thread_id or os.environ.get('CODEX_THREAD_ID') or os.environ.get('CODEX_SESSION_ID') or 'local-'+hashlib.sha256(os.getcwd().encode()).hexdigest()[:12]; turn=turn_id or os.environ.get('CODEX_TURN_ID') or f'{thread}:{task_key or int(time.time())}'; return thread,turn
def active_turn(thread_id:str)->str|None:
 cx=connect()
 try:
  row=cx.execute("select turn_id from turns where thread_id=? and source='hook' and status='active' order by updated_at desc limit 1",(thread_id,)).fetchone()
  return row[0] if row else None
 finally: cx.close()
def resolve_active_ids(thread_id=None,turn_id=None,task_key=''):
 th,tr=resolve_ids(thread_id,turn_id,task_key)
 explicit=turn_id or os.environ.get('CODEX_TURN_ID')
 if explicit:return th,tr
 current=active_turn(th)
 return th,current or tr
def register_turn(workspace,task_key,query,simple,thread_id=None,turn_id=None,source='context'):
 th,tr=(resolve_active_ids if source=='context' else resolve_ids)(thread_id,turn_id,task_key); now=time.time()
 label=conversation_label(workspace,query); env=_classify_environment(None,th,tr,task_key,query)
 cx=connect()
 try:
  cx.execute('insert or ignore into sessions values(?,?,?,?,?)',(th,workspace,now,None,'active'))
  if source=='hook': cx.execute("update turns set status='closed',updated_at=? where thread_id=? and source='hook' and status='active' and turn_id<>?",(now,th,tr))
  cx.execute('''insert into turns(turn_id,thread_id,turn_key,task_key,query,simple,created_at,source,status,updated_at,environment,conversation_label,display_title,workspace)
   values(?,?,?,?,?,?,?,?,?,?,?,?,?,?) on conflict(turn_id) do update set task_key=excluded.task_key,query=excluded.query,simple=excluded.simple,source=case when turns.source='hook' then turns.source else excluded.source end,status=case when turns.source='hook' then turns.status else excluded.status end,updated_at=excluded.updated_at,environment=coalesce(turns.environment,excluded.environment),conversation_label=excluded.conversation_label,display_title=excluded.display_title,workspace=excluded.workspace''',(tr,th,tr,task_key,redact(query),int(simple),now,source,'active' if source=='hook' else 'closed',now,env,label,label,workspace)); cx.commit()
 finally: cx.close()
 return th,tr
def close_session(thread_id:str):
 now=time.time(); cx=connect()
 try:
  cx.execute('update sessions set ended_at=?,status=? where thread_id=?',(now,'closed',thread_id)); cx.execute("update turns set status='closed',updated_at=? where thread_id=? and status='active'",(now,thread_id)); cx.commit()
 finally: cx.close()
def record_recall(**k):
 eid=k.get('event_id') or str(uuid.uuid4()); now=time.time()
 label=k.get('conversation_label') or conversation_label(k.get('workspace'),k.get('query'))
 env=_classify_environment(k.get('environment'),k.get('thread_id'),k.get('turn_id'),k.get('task_key'),k.get('query'))
 layers=requested_layers(k.get('requested_layers'),k.get('scope'))
 cx=connect()
 try:
  cx.execute('''insert into recalls(event_id,thread_id,turn_id,workspace,task_key,query,scope,index_version,origin,cache_source_event_id,injected_text,latency_ms,fallback,error,created_at,environment,requested_layers,conversation_label,display_title)
   values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',(eid,k['thread_id'],k['turn_id'],k['workspace'],k.get('task_key'),redact(k.get('query','')),k.get('scope'),k.get('index_version'),k.get('origin'),k.get('cache_source_event_id'),redact(k.get('injected_text','')),k.get('latency_ms',0),int(k.get('fallback',False)),redact(k.get('error')),now,env,json.dumps(layers,ensure_ascii=False),label,k.get('display_title') or label))
  for scope,items in k.get('scope_candidates',{}).items():
   for i,x in enumerate(items,1): cx.execute('insert into candidates(event_id,scope,ordinal,selected,selected_rank,uri,score,layer,tags,abstract) values(?,?,?,?,?,?,?,?,?,?)',(eid,scope,i,int(x.get('selected',False)),x.get('selected_rank'),x.get('uri'),x.get('score'),x.get('layer'),json.dumps(redact(x.get('tags',{})),ensure_ascii=False),redact(x.get('abstract',''))))
  cx.commit()
 finally: cx.close()
 return eid

def record_fact_read(**k):
 """Record controlled L2 fact reads without storing full transcript content."""
 rid=k.get('read_id') or str(uuid.uuid4()); now=time.time()
 env=_classify_environment(k.get('environment'),k.get('thread_id'),k.get('turn_id'),k.get('task_key'),k.get('canonical_path'))
 cx=connect()
 try:
  cx.execute('''insert or replace into fact_reads(read_id,thread_id,turn_id,task_key,content_identity,canonical_path,source,local_sha256,ov_sha256,fallback,duplicate_suppressed,semantic_refresh,snapshot_commit,created_at,environment)
   values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',(rid,k.get('thread_id'),k.get('turn_id'),k.get('task_key'),redact(k.get('content_identity','')),redact(k.get('canonical_path','')),k.get('source'),k.get('local_sha256'),k.get('ov_sha256'),int(k.get('fallback',False)),int(k.get('duplicate_suppressed',False)),int(k.get('semantic_refresh',False)),k.get('snapshot_commit'),now,env)); cx.commit()
 finally: cx.close()
 return rid

def record_hydration(**k):
 """Record one V10.2 L2 hydration receipt; section checksums only, never full sensitive body."""
 hid=k.get('hydration_id') or str(uuid.uuid4()); now=time.time()
 env=_classify_environment(k.get('environment'),k.get('thread_id'),k.get('turn_id'),k.get('event_id'),k.get('l2_selected'))
 cx=connect()
 try:
  cx.execute('''insert or replace into hydrations(hydration_id,event_id,thread_id,turn_id,triggered,trigger_reasons,l2_candidates,l2_selected,ambiguity,section_sha256s,source_verify,fallback,error,latency_ms,created_at,environment)
   values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',(hid,k.get('event_id'),k.get('thread_id'),k.get('turn_id'),int(k.get('triggered',False)),json.dumps(redact(k.get('trigger_reasons',[])),ensure_ascii=False),json.dumps(redact(k.get('l2_candidates',[])),ensure_ascii=False),json.dumps(redact(k.get('l2_selected',[])),ensure_ascii=False),int(k.get('ambiguity',False)),json.dumps(redact(k.get('section_sha256s',[])),ensure_ascii=False),k.get('source_verify'),int(k.get('fallback',False)),redact(k.get('error')),k.get('latency_ms',0),now,env)); cx.commit()
 finally: cx.close()
 return hid

def upsert_proposal(cx, **proposal):
 cols=('dedup_key','project','topic','target_file','stage','path','first_seen','last_seen',
       'session_count','source_count','source_sessions','evidence','source_identities',
       'evidence_history','sync_status','sync_error')
 values=tuple(proposal.get(col) for col in cols)
 placeholders=','.join('?' for _ in cols)
 cx.execute(f"insert or replace into proposals ({','.join(cols)}) values ({placeholders})",values)

def prune(days=14):
 cutoff=time.time()-days*86400
 cx=connect()
 try:
  old=[r[0] for r in cx.execute('select event_id from recalls where created_at<?',(cutoff,))]; cx.executemany('delete from candidates where event_id=?',[(x,) for x in old]); cx.execute('delete from recalls where created_at<?',(cutoff,)); cx.execute('delete from turns where created_at<? and not exists(select 1 from distillations d where d.turn_id=turns.turn_id)',(cutoff,)); cx.execute('delete from sessions where started_at<? and not exists(select 1 from distillations d where d.thread_id=sessions.thread_id)',(cutoff,)); cx.commit(); return len(old)
 finally: cx.close()
