#!/usr/bin/env python3
"""Small vectors-only material writer; preserve the existing asset policy/URIs."""
from __future__ import annotations
import argparse,collections,hashlib,importlib.util,json,os,sys,time,urllib.request,urllib.parse,urllib.error
from pathlib import Path

ROOT=Path(os.environ.get('DIGITAL_ME_ROOT','/path/to/Digital Me'))
APP=Path.home()/'Library/Application Support/Digital Me'
NEW=APP/'openviking-v05'
BACKUP=APP/'openviking-rollbacks/2026-10-10-before-v05'
STATE=NEW/'materials-state.json'
LEGACY_SOURCE=BACKUP/'workspace-files/scripts/sync-digital-me-openviking.py'
def legacy():
 spec=importlib.util.spec_from_file_location('ov05_asset_policy',LEGACY_SOURCE)
 m=importlib.util.module_from_spec(spec);sys.modules[spec.name]=m;spec.loader.exec_module(m)
 return m
def api(url,path,body=None):
 headers={'Content-Type':'application/json','X-OpenViking-Account':'default','X-OpenViking-User':'default'}
 if url.rstrip('/')=='http://127.0.0.1:1933':
  key=json.loads((NEW/'config/ov.conf').read_text()).get('server',{}).get('root_api_key')
  if key:headers['Authorization']='Bearer '+key
 req=urllib.request.Request(url+path,data=json.dumps(body,ensure_ascii=False).encode() if body is not None else None,headers=headers)
 try:
  with urllib.request.urlopen(req,timeout=90) as r:d=json.load(r)
 except urllib.error.HTTPError as e:
  if e.code==404:raise FileNotFoundError(path)
  raise RuntimeError('http_'+str(e.code)) from e
 if d.get('status') not in [None,'ok']:raise RuntimeError('api_error')
 return d.get('result',d)
def load():
 p=STATE if STATE.exists() else BACKUP/'openviking-sync/state-v3.json'
 return json.loads(p.read_text()) if p.exists() else {'schema_version':3,'items':{}}
def save(state):
 STATE.parent.mkdir(parents=True,exist_ok=True);p=STATE.with_suffix('.tmp')
 p.write_text(json.dumps(state,ensure_ascii=False,indent=2));p.chmod(0o600);p.replace(STATE)
def ensure_parent(url,uri):
 parts=uri.split('/')[3:-1]
 root=uri.split('/')[2];current='viking://'+root
 for part in parts:
  current+='/'+part
  try:api(url,'/api/v1/fs/stat?uri='+urllib.parse.quote(current,safe=''))
  except FileNotFoundError:api(url,'/api/v1/fs/mkdir',{'uri':current})
def readback_body(uri,raw):
 # OV 0.5 stores .abstract.md/.overview.md as OKF with protected `directory:`
 # frontmatter; compare only the body, as OV's body_for_preview does.
 if not isinstance(raw,str) or not uri.endswith(('/.abstract.md','/.overview.md')) or not raw.startswith('---\n'):return raw
 end=raw.find('\n---\n',4)
 return raw if end<0 else raw[end+5:].lstrip('\n')
def write(url,uri,text,tags=None):
 try:api(url,'/api/v1/content/read?uri='+urllib.parse.quote(uri,safe='')+'&raw=true');mode='replace'
 except FileNotFoundError:ensure_parent(url,uri);mode='create'
 payload={'uri':uri,'content':text,'mode':mode,'processing_mode':'vectors_only','wait':True,'timeout':60}
 if tags is not None:payload.update(tags=tags,tag_mode='replace')
 result=api(url,'/api/v1/content/write',payload)
 records=result.get('failed_records',[]) if isinstance(result,dict) else []
 if records:raise RuntimeError('native_write_failed_records')
 for attempt in range(3):
  read=api(url,'/api/v1/content/read?uri='+urllib.parse.quote(uri,safe='')+'&raw=true')
  body=readback_body(uri,read)
  if isinstance(body,str) and (body==text or (body!=read and body.strip()==text.strip())):break
  if attempt==2:raise RuntimeError('content_readback_mismatch')
  time.sleep(1)
 return result
def semantics():
 spec=importlib.util.spec_from_file_location('ov05_material_semantics',Path(__file__).parent/'ov-v05-semantic.py')
 module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
 return module
def main():
 p=argparse.ArgumentParser();p.add_argument('command',choices=['plan','status','sync','reconcile']);p.add_argument('--scope',default='workspace',choices=['all','workspace','private']);p.add_argument('--paths',nargs='*',default=[]);p.add_argument('--json',action='store_true');p.add_argument('--url',default='http://127.0.0.1:1933');p.add_argument('--max-items',type=int,default=10);p.add_argument('--dry-run',action='store_true');p.add_argument('--operator',action='store_true');p.add_argument('--native-semantic',action='store_true');p.add_argument('--max-seconds',type=int,default=720);args,_=p.parse_known_args()
 m=legacy();assets=m.select_assets(m.discover_assets(m.load_policy()),args.scope,args.paths);state=load();items=state.setdefault('items',{})
 changes=[a for a in assets if not a.blocked_reason and (items.get(a.relative,{}).get('sha256')!=a.sha256 or items.get(a.relative,{}).get('status')!='active')]
 blocked=[a for a in assets if a.blocked_reason]
 if args.command=='status':
  counts=collections.Counter(v.get('status','missing') for v in items.values())
  payload={'runtime':'v05','eligible':len(assets),'active':sum(items.get(a.relative,{}).get('status')=='active' for a in assets),'failed':sum(items.get(a.relative,{}).get('status')=='failed' for a in assets),'pending_updates':len(changes),'blocked_now':len(blocked),'state_counts':dict(counts),'last_success':state.get('last_success'),'freshness_hours':max(0,(time.time()-float(state['last_success_epoch']))/3600) if state.get('last_success_epoch') else None,'state_path':str(STATE)}
  payload['native_semantics']=semantics().summarize()
  print(json.dumps(payload,ensure_ascii=False));return
 if args.command=='plan' or args.dry_run:
  print(json.dumps({'runtime':'v05','planned':[a.relative for a in changes],'blocked':[a.relative for a in blocked],'processing_mode':'vectors_only'},ensure_ascii=False));return
 import importlib.util as imp
 spec=imp.spec_from_file_location('ov05_controller_for_power',Path(__file__).parent/'ov-v05-controller.py');ctrl=imp.module_from_spec(spec);sys.modules[spec.name]=ctrl;spec.loader.exec_module(ctrl)
 sem=semantics() if args.native_semantic else None
 native_paths=[]
 if sem:
  configuration=json.loads((NEW/'controller.json').read_text())
  if json.loads((ROOT/'.digital-me/ov-runtime-mode.json').read_text()).get('mode')!='v05':
   print(json.dumps({'status':'deferred','reason':'runtime_mode'}));return
  native_paths=configuration.get('native_semantic_paths',[])
  changes.sort(key=lambda a:(a.relative not in native_paths,a.relative))
 if sem and sem.busy():
  result=sem.run_one([],url=args.url,max_seconds=max(1,min(args.max_seconds,720)))
  print(json.dumps({'counts':{},'errors':[],'native_semantic':result,'pending_updates':len(changes)}));return
 power=ctrl.read_power_status()
 if not power.ac or power.percent is None or power.percent<85 or not power.thermal_normal or (not args.operator and not power.eligible):
  print(json.dumps({'counts':{'deferred':len(changes)},'errors':[],'reason':'power_gate','processing_mode':'vectors_only'}));return
 if api(args.url,'/health').get('version')!='0.5.0':raise RuntimeError('wrong_server_version')
 counts=collections.Counter(unchanged=len(assets)-len(changes)-len(blocked),blocked=len(blocked));errors=[];start=time.monotonic()
 for a in changes[:max(1,min(args.max_items,10))]:
  if time.monotonic()-start>min(120,args.max_seconds):break
  if not ctrl.read_power_status().ac:break
  try:
   content=a.source.read_bytes().decode('utf-8')
   if hashlib.sha256(content.encode()).hexdigest()!=a.sha256:
    counts['source_changed']+=1;continue
   write(args.url,a.uri,content,[f'{k}={v}' for k,v in a.tags.items()])
   # Lightweight deterministic routing metadata, no model-generated summary.
   parent=a.uri.rsplit('/',1)[0]
   if not sem:write(args.url,parent+'/.abstract.md',m.abstract_text(a))
   items[a.relative]=m.active_item(a);counts['update']+=1
  except Exception as e:
   items[a.relative]=m.failed_item(a,type(e).__name__+':'+str(e)[:100]);counts['failed']+=1;errors.append(a.relative+':'+type(e).__name__);break
 state['last_attempt']=m.now_iso()
 if not errors:
  state['last_success']=m.now_iso();state['last_success_epoch']=time.time()
 state['index_version']=hashlib.sha256(json.dumps({k:v.get('sha256') for k,v in items.items()},sort_keys=True).encode()).hexdigest()
 save(state)
 native=None
 if sem and not errors:
  ready=[a for a in assets if items.get(a.relative,{}).get('status')=='active' and items.get(a.relative,{}).get('sha256')==a.sha256 and (not native_paths or a.relative in native_paths)]
  native=sem.run_one(ready,url=args.url,max_seconds=max(1,min(600,args.max_seconds-int(time.monotonic()-start))))
 print(json.dumps({'counts':dict(counts),'errors':errors,'pending_updates':max(0,len(changes)-counts['update']),'state':str(STATE),'processing_mode':'vectors_only_then_native_semantic' if sem else 'vectors_only','native_semantic':native},ensure_ascii=False))
 if errors:raise SystemExit(1)
if __name__=='__main__':
 import fcntl
 if any(c in sys.argv[1:] for c in ['sync','reconcile']) and '--dry-run' not in sys.argv:
  NEW.mkdir(parents=True,exist_ok=True)
  with (NEW/'materials.lock').open('a') as lock:
   try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
   except BlockingIOError:
    print(json.dumps({'status':'deferred','reason':'materials_writer_busy'}));raise SystemExit(0)
   main()
 else:main()
