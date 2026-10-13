"""Thin compatibility routing. Legacy bytes are restored by one-click rollback."""
import json,os,subprocess,sys,urllib.request
from pathlib import Path
ROOT=Path(os.environ.get("DIGITAL_ME_ROOT", str(Path(__file__).resolve().parents[1])))
APP=Path(os.environ.get("DIGITAL_ME_OV_APP_DIR", str(Path.home()/".local/share/digital-me")))
NEW=APP/'openviking-v05'
BACKUP=Path(os.environ.get("DIGITAL_ME_OV_BACKUP_DIR", str(Path.home()/".local/state/digital-me/openviking-backups/latest")))
MARKER=ROOT/'.digital-me/ov-runtime-mode.json'
def mode():
 try:return json.loads(MARKER.read_text()).get('mode')
 except Exception:return None
def environment():
 return {**os.environ,'DIGITAL_ME_ROOT':str(ROOT),'DIGITAL_ME_SESSION_MEMORY_SOURCE':str(BACKUP/'workspace-files/scripts/digital-me-session-memory.py')}
def health():
 try:return json.load(urllib.request.urlopen('http://127.0.0.1:1933/health',timeout=3))
 except Exception:return {'healthy':False}
def native_parent_mappings(state):
 if mode()!='v05':return {}
 try:sem=json.loads((NEW/'materials-semantic-state.json').read_text())
 except (OSError,json.JSONDecodeError):return {}
 result={};items=state.get('items',{})
 for receipt in sem.get('items',{}).values():
  if receipt.get('status')!='completed' or not receipt.get('verified'):continue
  parent=receipt.get('reindex_uri');siblings=receipt.get('sibling_hashes',{})
  if not parent or len(siblings)!=1:continue
  candidates=[(relative,item) for relative,item in items.items() if item.get('status')=='active' and item.get('content_uri','').rsplit('/',1)[0]==parent]
  if len(candidates)!=1:continue
  relative,item=candidates[0]
  if item.get('sha256')!=receipt.get('sha256') or item.get('content_uri') not in siblings:continue
  result[parent]=relative;result[parent+'/']=relative
 return result
def dispatch(kind,args):
 current=mode()
 if current not in ['v05','switching']:return None
 if current=='switching':
  if not (kind=='session' and 'hook' in args):print(json.dumps({'status':'deferred','reason':'runtime_switch_in_progress'}))
  return 0
 py=os.environ.get('DIGITAL_ME_PYTHON',sys.executable);ctl=str(NEW/'bin/ov-v05-controller.py')
 if kind=='session':
  cmd=args[0] if args else 'status'
  if cmd=='hook':
   selected=['hook']
   for key in ['--agent','--event']:
    if key in args:
     i=args.index(key)
     if i+1<len(args):selected.extend([key,args[i+1]])
   out=subprocess.run([py,ctl,'--config',str(NEW/'controller.json'),*selected],env=environment(),input=sys.stdin.read(),text=True,capture_output=True,timeout=10)
   # Lifecycle capture is nonblocking; the daemon catches up from source logs.
   return 0
  if cmd in ['reconcile','import','import-history']:
   chosen='sync' if cmd=='reconcile' and '--dry-run' not in args else 'status'
  else:chosen='status'
  out=subprocess.run([py,ctl,'--config',str(NEW/'controller.json'),chosen],env=environment(),text=True,capture_output=True,timeout=20)
  print(out.stdout.strip() or json.dumps({'status':'deferred','reason':'controller_busy'}));return 0
 if kind=='materials':
  selected=[*args]
  if json.loads((NEW/'controller.json').read_text()).get('native_semantic_enabled') and not any(a in selected for a in ['status','plan','--dry-run']):selected.append('--native-semantic')
  out=subprocess.run([py,str(NEW/'bin/ov-v05-materials.py'),*selected],env=environment(),text=True,capture_output=True,timeout=770)
  print(out.stdout,end='');
  if out.returncode:print(out.stderr[:400],file=sys.stderr)
  return out.returncode
 if kind=='check':
  cfg=json.loads((NEW/'config/ov.conf').read_text());v=cfg.get('vlm',{})
  policy=json.loads((NEW/'controller.json').read_text()).get('semantic_thinking',v.get('thinking'))
  ok=health().get('version')=='0.5.0' and cfg.get('memory',{}).get('extraction_enabled') is True and v.get('model') in ['ollama/qwen3.5:4b','ollama_chat/qwen3.5:4b'] and isinstance(policy,bool) and v.get('thinking') is policy and v.get('extra_request_body',{}).get('think') is policy and v.get('api_base','').startswith('http://127.0.0.1:') and cfg.get('server',{}).get('auth_mode')=='trusted'
  print(('PASS' if ok else 'FAIL')+' openviking_v05_native_memory_and_power_gate_config');return 0 if ok else 1
 if kind in ['status','maintenance']:
  out=subprocess.run([py,ctl,'--config',str(NEW/'controller.json'),'status'],env=environment(),text=True,capture_output=True,timeout=10)
  data=json.loads(out.stdout) if out.returncode==0 and out.stdout else {'status':'unavailable'}
  print(json.dumps({'runtime':'v05','health':health(),'automatic_distillation':data,'old_nightly_drain':'disabled','rollback':str(ROOT/'Rollback OV.command')},ensure_ascii=False,indent=2));return 0
 return None
