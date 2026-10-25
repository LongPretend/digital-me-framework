#!/usr/bin/env python3
"""One URI-scoped native semantic task with durable identity and power cancellation."""
import hashlib
import importlib.util
import json
import os
import signal
import sys
import time
import urllib.parse
from pathlib import Path

APP=Path.home()/'Library/Application Support/Digital Me/openviking-v05'
STATE=APP/'materials-semantic-state.json'
ACTIVE={'submit_pending','accepted','pending','running','cancelling'}
TERMINAL={'completed','failed','cancelled'}

def controller_module():
    spec=importlib.util.spec_from_file_location('ov05_semantic_controller',Path(__file__).parent/'ov-v05-controller.py')
    module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
    return module

def load():
    return json.loads(STATE.read_text()) if STATE.exists() else {'schema_version':1,'items':{}}

def save(state):
    STATE.parent.mkdir(parents=True,exist_ok=True)
    temporary=STATE.with_suffix('.tmp');temporary.write_text(json.dumps(state,ensure_ascii=False,indent=2))
    temporary.chmod(0o600);temporary.replace(STATE)

def busy():
    return any(item.get('status') in ACTIVE for item in load()['items'].values())

def summarize():
    items=load()['items']
    return {'ready':sum(i.get('status')=='completed' for i in items.values()),
            'active':sum(i.get('status') in ACTIVE for i in items.values()),
            'failed':sum(i.get('status')=='failed' for i in items.values()),
            'cancelled':sum(i.get('status')=='cancelled' for i in items.values())}

def _tasks(ov,uri):
    result=ov.request('GET','/api/v1/tasks?'+urllib.parse.urlencode({'task_type':'admin_reindex','resource_id':uri,'limit':100}))
    return result if isinstance(result,list) else result.get('items',[])

def _read(ov,uri):
    result=ov.request('GET','/api/v1/content/read?'+urllib.parse.urlencode({'uri':uri,'raw':'true'}))
    if not isinstance(result,str):raise RuntimeError('native_readback_not_text')
    return result

def semantic_body(text):
    if text.startswith('---\n'):
        pieces=text.split('\n---\n',1)
        if len(pieces)==2:text=pieces[1]
    return text.strip()

def run_one(assets,*,url,max_seconds=600,power_reader=None,ov=None,persist=True,operator_retry=False):
    ctrl=controller_module()
    power_reader=power_reader or ctrl.read_power_status
    ov=ov or ctrl.OVHTTP(url,timeout=5)
    ov.verify_health()
    state=load();items=state['items'];selected=None;relative=None
    for name,item in items.items():
        if item.get('status') in ACTIVE:relative=name;selected=item;break
    if selected is None:
        if not power_reader().eligible:return {'status':'deferred','reason':'power_gate'}
        if max_seconds<300:return {'status':'deferred','reason':'cycle_budget'}
        for asset in assets:
            if asset.blocked_reason:continue
            if hasattr(asset,'source') and hashlib.sha256(asset.source.read_bytes()).hexdigest()!=asset.sha256:continue
            old=items.get(asset.relative,{})
            if old.get('sha256')==asset.sha256:
                if old.get('status')=='completed':continue
                if not operator_retry and (old.get('attempts',0)>=2 or old.get('retry_after',0)>time.time()):continue
            relative=asset.relative
            content_sha256=hashlib.sha256(_read(ov,asset.uri).encode()).hexdigest()
            if content_sha256!=asset.sha256:continue
            parent=asset.uri.rsplit('/',1)[0]
            entries=ov.request('GET','/api/v1/fs/ls?'+urllib.parse.urlencode({'uri':parent,'recursive':'false'}))
            if not isinstance(entries,list):raise RuntimeError('native_scope_inventory_missing')
            files=[e for e in entries if not e.get('uri','').rsplit('/',1)[-1].startswith('.')]
            allowed={a.uri:a for a in assets if a.uri.rsplit('/',1)[0]==parent and not a.blocked_reason}
            if not files or len(files)>4 or sum(e.get('size',0) for e in files)>32768 or any(e.get('isDir') or e.get('uri') not in allowed for e in files):continue
            siblings={e['uri']:hashlib.sha256(_read(ov,e['uri']).encode()).hexdigest() for e in files}
            if any(allowed[uri].sha256!=sha for uri,sha in siblings.items()):continue
            tagsets=[{f'{k}={v}' for k,v in getattr(allowed[e['uri']],'tags',{}).items()} for e in files]
            common_tags=sorted(set.intersection(*tagsets)) if tagsets else []
            selected={'uri':asset.uri,'reindex_uri':asset.uri.rsplit('/',1)[0],'sha256':asset.sha256,'status':'submit_pending',
                      'attempts':old.get('attempts',0)+1 if old.get('sha256')==asset.sha256 else 1,
                      'submitted_epoch':time.time(),'deadline_epoch':time.time()+min(600,max_seconds),
                      'content_sha256':content_sha256,
                      'sibling_hashes':siblings,
                      'tags':common_tags,
                      'source_path':str(asset.source) if hasattr(asset,'source') else None,
                      'history':old.get('history',[])+([{k:old.get(k) for k in ['task_id','status','error','submitted_epoch','finished_epoch']}]
                                if old.get('task_id') else [])}
            items[relative]=selected
            if persist:save(state)
            break
        if selected is None:return {'status':'idle'}
        try:
            # Stock 0.5 RFV file maintenance refreshes the L2 vector only.
            # Initial L0/L1 requires file summaries, so recurse only into a
            # verified leaf with <=4 managed files and <=32KiB of source.
            payload={'uri':selected['reindex_uri'],'mode':'semantic_and_vectors','force':True,'wait':False,'recursive':True}
            if selected.get('tags'):payload.update(tags=selected['tags'],tag_mode='replace')
            response=ov.request('POST','/api/v1/content/reindex',payload)
            if response.get('status')!='accepted' or not response.get('task_id'):raise RuntimeError('native_semantic_not_accepted')
            selected.update(task_id=response['task_id'],status='accepted')
            if persist:save(state)
        except Exception as exc:
            if isinstance(exc,RuntimeError) and str(exc).startswith('openviking_http_4'):
                selected.update(status='failed',retry_after=time.time()+3600,error=str(exc))
                if persist:save(state)
                return {'status':'failed','reason':'submission_rejected'}
            # A mutating POST timeout is reconciled by native task identity, never reposted.
            return {'status':'submit_pending','reason':'submission_requires_reconciliation'}
    if selected.get('status')=='submit_pending':
        matches=[t for t in _tasks(ov,selected.get('reindex_uri',selected['uri'])) if float(t.get('created_at',0))>=selected['submitted_epoch']-1]
        if not matches and time.time()-selected['submitted_epoch']>300:
            # Empty authoritative task discovery after the reconciliation window:
            # retain the evidence, back off and let other materials progress.
            selected.update(status='failed',retry_after=time.time()+3600,error='submission_task_not_found')
            if persist:save(state)
            return {'status':'failed','reason':'submission_task_not_found'}
        if len(matches)!=1:return {'status':'submit_pending','reason':'native_task_identity_ambiguous'}
        selected.update(task_id=matches[0]['task_id'],status=matches[0]['status'])
        if persist:save(state)
    task_id=selected['task_id'];cancel=selected.get('status')=='cancelling'
    deadline=selected['deadline_epoch']
    observation_deadline=time.time()+max_seconds
    def stop(_signal,_frame):
        nonlocal cancel
        cancel=True
    previous=signal.signal(signal.SIGTERM,stop)
    cancellation_deadline=None
    try:
        while True:
            task=ov.get_task(task_id);status=task['status'];selected['status']=status
            if status in TERMINAL:
                selected['finished_epoch']=time.time()
                if status=='completed':
                    parent=selected['uri'].rsplit('/',1)[0]
                    l2=_read(ov,selected['uri']);l0=_read(ov,parent+'/.abstract.md');l1=_read(ov,parent+'/.overview.md')
                    if hashlib.sha256(l2.encode()).hexdigest()!=selected['content_sha256']:raise RuntimeError('semantic_changed_canonical_copy')
                    if selected.get('source_path') and hashlib.sha256(Path(selected['source_path']).read_bytes()).hexdigest()!=selected['sha256']:raise RuntimeError('canonical_source_changed_during_semantic')
                    for uri,expected in selected.get('sibling_hashes',{}).items():
                        if hashlib.sha256(_read(ov,uri).encode()).hexdigest()!=expected:raise RuntimeError('semantic_changed_sibling_l2')
                    l0_body=semantic_body(l0);l1_body=semantic_body(l1)
                    if not l0_body or not l1_body:raise RuntimeError('native_summary_missing')
                    result=task.get('result') or {}
                    if result.get('failed_records'):raise RuntimeError('native_semantic_failed_records')
                    selected.update(l0_chars=len(l0_body),l1_chars=len(l1_body),verified=True)
                    if persist:
                        generation=APP/'recall-generation.json';tmp=generation.with_suffix('.tmp')
                        tmp.write_text(json.dumps({'updated_epoch':time.time(),'native_semantic_task_id':task_id}));tmp.chmod(0o600);tmp.replace(generation)
                else:selected['retry_after']=time.time()+3600
                if persist:save(state)
                return {'status':status,'task_id':task_id,'relative':relative,'l0_chars':selected.get('l0_chars'),'l1_chars':selected.get('l1_chars')}
            selected['status']=status
            if persist:save(state)
            if cancel or not power_reader().eligible or time.time()>=deadline:
                if cancellation_deadline is None:
                    ov.cancel_task(task_id);selected['status']='cancelling'
                    cancellation_deadline=time.time()+25
                    if persist:save(state)
                if time.time()>=cancellation_deadline:return {'status':'cancelling','task_id':task_id,'reason':'awaiting_native_terminal'}
            elif time.time()>=observation_deadline:
                return {'status':status,'task_id':task_id,'reason':'observation_window_complete'}
            time.sleep(2)
    except Exception as exc:
        # Completion validation failures stay visible and do not become ready.
        selected['error']=type(exc).__name__+':'+str(exc)[:120]
        if selected['status']=='completed':selected.update(status='failed',retry_after=time.time()+3600)
        if persist:save(state)
        raise
    finally:
        signal.signal(signal.SIGTERM,previous)
