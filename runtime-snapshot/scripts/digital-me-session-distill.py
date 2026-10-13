#!/usr/bin/env python3
from __future__ import annotations
import argparse,hashlib,json,subprocess,sys,time,uuid,os
from pathlib import Path
from digital_me_recall_audit import connect,resolve_active_ids,redact
ROOT=Path(os.environ.get("DIGITAL_ME_WORKSPACE", os.environ.get("DIGITAL_ME_ROOT", str(Path(__file__).resolve().parents[1])))); OUTCOMES={'no_change','candidate_created','candidate_updated','pending_created','pending_updated','implemented_artifact','deferred'}
def slug(s): return ''.join(c.lower() if c.isalnum() else '-' for c in s).strip('-')[:80] or 'update'
def display_line(outcome,path=None):
 if outcome=='no_change': return 'Digital Me 更新建议：无新增'
 if outcome.startswith('candidate'):
  label=Path(path).name if path else 'candidate'
  return f'Digital Me 更新建议：candidate - {label}'
 if outcome.startswith('pending'):
  label=Path(path).name if path else 'pending'
  return f'Digital Me 更新建议：pending - {label}'
 if outcome=='implemented_artifact': return 'Digital Me 更新建议：implemented'
 return 'Digital Me 更新建议：deferred'
def jload(s,default):
 try:return json.loads(s) if s else default
 except:return default
def record(a):
 th,tr=resolve_active_ids(a.thread_id,a.turn_id,a.topic); now=time.time(); key=hashlib.sha256(f'{a.project}\n{a.topic}\n{a.target}'.encode()).hexdigest(); cx=connect(); old=cx.execute('select * from proposals where dedup_key=?',(key,)).fetchone(); sessions=set(jload(old['source_sessions'],[]) if old else []); sources=set(jload(old['source_identities'],[]) if old else []); evidence=list(jload(old['evidence_history'],[]) if old else []); sessions.add(th)
 if a.source:sources.add(a.source)
 if a.evidence and a.evidence not in evidence:evidence.append(redact(a.evidence))
 material=a.material or len(sessions)>=2 or len(sources)>=2 or a.operator_confirmed or (old and old['stage']=='pending')
 semantic='no_change' if a.canonical_covered or a.temporary or not a.evidence else ('pending_updated' if old and material else 'pending_created' if material else 'candidate_updated' if old else 'candidate_created')
 outcome=a.outcome or semantic
 if outcome not in OUTCOMES: raise SystemExit('invalid outcome')
 if old and old['stage']=='pending' and outcome in {'candidate_created','candidate_updated','pending_created'}: outcome='pending_updated'
 proposal_outcomes={'candidate_created','candidate_updated','pending_created','pending_updated'}; path=None; sync_status='not_applicable'; sync_error=None
 if outcome in proposal_outcomes:
  stage='pending' if outcome.startswith('pending') or (old and old['stage']=='pending') else 'observed'; folder=ROOT/'proposals'/('pending' if stage=='pending' else 'candidates'); folder.mkdir(parents=True,exist_ok=True); path=folder/f'{time.strftime("%Y-%m-%d")}-{slug(a.project+"-"+a.topic)}.md'
  old_path=Path(old['path']) if old and old['path'] else None
  if stage=='pending' and old_path and old_path.exists() and old_path!=path: old_path.replace(path)
  body=f'# {a.topic}\n\n- Project: {a.project}\n- Target canonical: `{a.target}`\n- Stage: {stage}\n- Default recall: false\n- First seen: {time.strftime("%Y-%m-%d",time.localtime(old["first_seen"] if old else now))}\n- Last seen: {time.strftime("%Y-%m-%d")}\n- Source sessions: {", ".join(sorted(sessions))}\n- Source identities: {", ".join(sorted(sources))}\n\n## Evidence\n\n'+ '\n\n'.join(f'- {x}' for x in evidence)+'\n'; path.write_text(body,encoding='utf-8')
  try:
   q=subprocess.run([sys.executable,str(ROOT/'scripts/sync-digital-me-openviking.py'),'sync','--scope','workspace','--json','--paths',str(path.relative_to(ROOT))],cwd=ROOT,text=True,capture_output=True,timeout=30); sync_status='ok' if q.returncode==0 else 'failed'; sync_error=None if q.returncode==0 else redact(q.stderr or q.stdout)
  except Exception as e: sync_status='failed'; sync_error=redact(str(e))
  cols=('dedup_key','project','topic','target_file','stage','path','first_seen','last_seen','session_count','source_count','source_sessions','evidence','source_identities','evidence_history','sync_status','sync_error')
  values=(key,a.project,a.topic,a.target,stage,str(path),old['first_seen'] if old else now,now,len(sessions),len(sources),json.dumps(sorted(sessions)),json.dumps(evidence,ensure_ascii=False),json.dumps(sorted(sources)),json.dumps(evidence,ensure_ascii=False),sync_status,sync_error)
  cx.execute(f"insert or replace into proposals ({','.join(cols)}) values ({','.join('?' for _ in cols)})",values)
 rid=str(uuid.uuid4()); cx.execute('insert into distillations(receipt_id,thread_id,turn_id,project,topic,target_file,outcome,proposal_path,evidence,created_at,sync_status,sync_error) values(?,?,?,?,?,?,?,?,?,?,?,?)',(rid,th,tr,a.project,a.topic,a.target,outcome,str(path) if path else None,redact(a.evidence),now,sync_status,sync_error)); cx.commit()
 decision_log_status='not_applicable'; decision_log_error=None
 if outcome=='implemented_artifact':
  try:
   q=subprocess.run([sys.executable,str(ROOT/'scripts/build-digital-me-decision-log.py'),str(ROOT)],cwd=ROOT,text=True,capture_output=True,timeout=20); decision_log_status='ok' if q.returncode==0 else 'failed'; decision_log_error=None if q.returncode==0 else redact(q.stderr or q.stdout)
  except Exception as e: decision_log_status='failed'; decision_log_error=redact(str(e))
 cx.close(); print(json.dumps({'receipt_id':rid,'thread_id':th,'turn_id':tr,'outcome':outcome,'path':str(path) if path else None,'display':display_line(outcome,path),'sync_status':sync_status,'sync_error':sync_error,'decision_log_status':decision_log_status,'decision_log_error':decision_log_error},ensure_ascii=False)); return 0
def receipt(cx,th,tr): return cx.execute('select * from distillations where thread_id=? and turn_id=? order by created_at desc limit 1',(th,tr)).fetchone()
def verify_data(cx,th,tr):
 row=receipt(cx,th,tr); data={'thread_id':th,'turn_id':tr,'has_receipt':bool(row),'receipt':dict(row) if row else None,'display':display_line(row['outcome'],row['proposal_path']) if row else None}
 if row and row['proposal_path']:
  prop=cx.execute('select * from proposals where path=?',(row['proposal_path'],)).fetchone(); data.update({'artifact_exists':Path(row['proposal_path']).is_file(),'db_link':bool(prop),'stage_consistent':bool(prop and (row['outcome'].startswith(prop['stage']) or (prop['stage']=='observed' and row['outcome'].startswith('candidate'))))}); data['valid']=all(data[x] for x in ('artifact_exists','db_link','stage_consistent'))
 else: data['valid']=bool(row and row['outcome'] in {'no_change','deferred','implemented_artifact'})
 return data
def main():
 p=argparse.ArgumentParser(); s=p.add_subparsers(dest='cmd',required=True); r=s.add_parser('record')
 for x in ('project','topic','target','evidence'):r.add_argument('--'+x,default='')
 r.add_argument('--source'); r.add_argument('--outcome',choices=sorted(OUTCOMES)); r.add_argument('--material',action='store_true'); r.add_argument('--operator-confirmed',action='store_true'); r.add_argument('--temporary',action='store_true'); r.add_argument('--canonical-covered',action='store_true')
 for qn in ('status','session','verify','display'):
  q=s.add_parser(qn); q.add_argument('--thread-id'); q.add_argument('--turn-id')
 for q in (r,): q.add_argument('--thread-id'); q.add_argument('--turn-id')
 a=p.parse_args()
 if a.cmd=='record': return record(a)
 th,tr=resolve_active_ids(a.thread_id,a.turn_id,''); cx=connect()
 try:
  if a.cmd=='session': print(json.dumps({'thread_id':th,'recalls':[dict(x) for x in cx.execute('select * from recalls where thread_id=? order by created_at',(th,))],'distillations':[dict(x) for x in cx.execute('select * from distillations where thread_id=? order by created_at',(th,))]},ensure_ascii=False)); return 0
  data=verify_data(cx,th,tr)
  if a.cmd=='display':
   if not data['has_receipt']: return 1
   print(data['display']); return 0
  print(json.dumps(data,ensure_ascii=False)); return 0 if data.get('valid',data['has_receipt']) else 1
 finally:
  cx.close()
if __name__=='__main__': raise SystemExit(main())
