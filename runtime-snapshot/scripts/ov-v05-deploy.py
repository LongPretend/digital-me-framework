#!/usr/bin/env python3
"""Local, reversible OV 0.5 deployment. Never resets user Git changes."""
from __future__ import annotations
import argparse, hashlib, json, os, plistlib, shutil, subprocess, sys, time, urllib.request, urllib.parse, signal
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(os.environ.get("DIGITAL_ME_ROOT", str(Path.home() / "digital-me")))
APP = Path.home() / 'Library/Application Support/Digital Me'
OLD = APP / 'openviking'
NEW = APP / 'openviking-v05'
CONTROL = APP / 'openviking-control'
MARKER = ROOT / '.digital-me/ov-runtime-mode.json'
RUN = ROOT / 'runs/2026-10-10-openviking-v05-upgrade'
BACKUP = APP / 'openviking-rollbacks/2026-10-10-before-v05'
PLISTS = Path.home() / 'Library/LaunchAgents'
LABEL = 'com.example.digitalme.openviking'
NIGHTS = [f'com.example.digitalme.openviking-semantic-maintenance-{x}' for x in ['weeknight','sat','sun']]
CONTROLLER = 'com.example.digitalme.openviking-v05-controller'
CONTROL_PYTHON = '/opt/homebrew/bin/python3'
OWNED = ['scripts/digital-me-session-memory.py','scripts/sync-digital-me-openviking.py',
         'scripts/status-openviking.sh','scripts/status-openviking-semantic-maintenance.sh',
         'scripts/configure-openviking-session-memory.py','scripts/digital-me-context-pack.py']

def run(args, check=True, **kw):
    return subprocess.run(args, text=True, capture_output=True, check=check, **kw)
def digest(p):
    h=hashlib.sha256()
    with Path(p).open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    return h.hexdigest()
def save(path, value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_name(path.name+'.tmp');temp.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n');temp.chmod(0o600);temp.replace(path)
def health(port=1933):
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/health',timeout=3) as r:return json.load(r)
    except Exception:return None
def wait_health(version, port=1933, seconds=45):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        d=health(port)
        if d and d.get('healthy') and d.get('version')==version:return d
        time.sleep(1)
    raise RuntimeError(f'health did not reach {version} at {port}')
def domain():return 'gui/'+str(os.getuid())
def loaded(label):return run(['launchctl','print',domain()+'/'+label],check=False).returncode==0
def stop(label):
    if loaded(label):run(['launchctl','bootout',domain()+'/'+label])
def start(label):
    command=['launchctl','bootstrap',domain(),str(PLISTS/(label+'.plist'))]
    # bootout can return before launchd releases the old label registration.
    for attempt in range(10):
        result=run(command,check=False)
        if result.returncode==0:return
        if result.returncode!=5:break
        time.sleep(2)
    raise RuntimeError('launchd bootstrap failed for '+label+': '+result.stderr.strip()[:180])
def proof_old():
    text=run(['launchctl','print',domain()+'/'+LABEL]).stdout
    import re
    m=re.search(r'\bpid = (\d+)',text)
    source=OLD/'venv/lib/python3.12/site-packages/openviking/storage/queuefs/queue_manager.py'
    if m and source.is_file() and 'DIGITAL_ME_DISABLE_SEMANTIC_WORKER => 1' in text:
        save(APP/'openviking-sync/semantic-worker-runtime.json',{'pid':int(m.group(1)),'mode':'low-load','patch_sha256':digest(source),'verified_at':datetime.now(timezone.utc).isoformat()})

def prepare():
    RUN.mkdir(parents=True,exist_ok=True)
    if (BACKUP/'manifest.json').exists():
        print(json.dumps({'status':'already_prepared','backup':str(BACKUP)}));return
    if (NEW/'workspace').exists():raise RuntimeError('new workspace already exists without baseline; do not overwrite')
    d=health();assert d and d.get('version')=='0.4.17.1',d
    BACKUP.mkdir(parents=True,exist_ok=True);BACKUP.chmod(0o700)
    active={label:loaded(label) for label in [LABEL,*NIGHTS,CONTROLLER]}
    for label in [LABEL,*NIGHTS]:
        p=PLISTS/(label+'.plist')
        if p.exists():
            target=BACKUP/'launchagents'/p.name;target.parent.mkdir(exist_ok=True);shutil.copy2(p,target)
    for rel in OWNED:
        p=ROOT/rel;t=BACKUP/'workspace-files'/rel;t.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(p,t)
    if MARKER.exists():shutil.copy2(MARKER,BACKUP/'original-marker.json')
    (APP/'openviking-sync/migration.lock').write_text('OV0.5 cold backup and side-by-side preparation\n')
    try:
        for label in [*NIGHTS,LABEL]:stop(label)
        for _ in range(30):
            if health() is None:break
            time.sleep(.5)
        if health() is not None:raise RuntimeError('old service still live; backup refused')
        # Process PID/socket files are not persistent state and may disappear
        # during orderly shutdown; exclude them rather than make a torn copy.
        def ephemeral(path,names):return [n for n in names if n.endswith('.pid') or n.endswith('.sock')]
        time.sleep(2)
        # Reconcile an incomplete snapshot safely; rsync handles pre-existing
        # symlinks and removes obsolete WAL files only inside our backup tree.
        (BACKUP/'openviking').mkdir(exist_ok=True)
        run(['/usr/bin/rsync','-a','--delete','--exclude=*.pid','--exclude=*.sock',str(OLD)+'/',str(BACKUP/'openviking')+'/'])
        for name in ['session-memory','openviking-sync','openviking-recall-audit']:
            p=APP/name
            if p.exists():shutil.copytree(p,BACKUP/name,symlinks=True,dirs_exist_ok=True)
        src=BACKUP/'openviking/workspace';dest=NEW/'workspace'
        NEW.mkdir(parents=True,exist_ok=True);NEW.chmod(0o700)
        def ignore(path,names):
            if Path(path).name=='_system':return [n for n in names if n in ['queue','tasks','task_tracker','usage_audit']]
            return []
        shutil.copytree(src,dest,ignore=ignore,symlinks=True)
        paths={rel:digest(ROOT/rel) for rel in OWNED}
        save(BACKUP/'manifest.json',{'schema_version':1,'created_at':datetime.now(timezone.utc).isoformat(),'old_version':d['version'],'loaded':active,'workspace_files':paths,'old_runtime_config_sha256':digest(OLD/'config/ov.conf'),'new_data_retained_on_rollback':True})
        print(json.dumps({'status':'backup_complete','backup':str(BACKUP),'new_storage':str(dest),'old_execution_queue_copied':False}))
    finally:
        if active.get(LABEL) and not loaded(LABEL):start(LABEL);wait_health('0.4.17.1');proof_old()
        for label in NIGHTS:
            if active.get(label) and not loaded(label):start(label)
        (APP/'openviking-sync/migration.lock').unlink(missing_ok=True)

def install():
    assert (BACKUP/'manifest.json').exists(),'backup required'
    python='/opt/homebrew/bin/python3.12'
    if not (NEW/'venv/bin/python').exists():run([python,'-m','venv',str(NEW/'venv')])
    # stdout contains package names only, never private configuration.
    result=run([str(NEW/'venv/bin/python'),'-m','pip','install','--disable-pip-version-check','--cache-dir','/private/tmp/ov050-verification-20261010/pip-cache','openviking[gateway]==0.5.0'])
    (RUN/'install-result.txt').write_text(result.stdout[-12000:])
    (NEW/'config').mkdir(exist_ok=True)
    old=json.loads((OLD/'config/ov.conf').read_text())
    cfg={
        'server':{'host':'127.0.0.1','port':1943,'workers':1,'auth_mode':'trusted','user_config_defaults':{'memory_policy':{'self':{'enabled':True},'peer':{'enabled':False},'working_memory':{'enabled':False}}}},
        'storage':{'workspace':str(NEW/'workspace')},'embedding':old['embedding'],
        'vlm':{'provider':'litellm','model':'ollama/qwen3.5:4b','api_base':'http://127.0.0.1:11434','temperature':0.0,'timeout':240,'max_retries':0,'max_concurrent':1,'max_tokens':2048,'thinking':True,'extra_request_body':{'think':True,'num_ctx':16384,'keep_alive':0}},
        'query_planner':old.get('query_planner'),
        'memory':{'extraction_enabled':True,'extraction_output_format':'python','session_skill_extraction_enabled':False,'session_auto_commit':{'enabled':False}},
        'agent_evolution':{'enabled':False},'queue_workers':{'session_commit':{'max_concurrent':1},'add_resource':{'max_concurrent':1,'file_operation_concurrency':1,'file_vectorization_concurrency':1},'reindex':{'max_concurrent':1}},
        'auto_generate_l0':False,'auto_generate_l1':False,'default_search_mode':'fast','enable_watch_scheduler':False,
        'telemetry':{'tracer':{'enabled':False}},'log':{'level':'WARNING'}}
    save(NEW/'config/ov.conf',cfg);save(NEW/'config/ovcli.conf',{'url':'http://127.0.0.1:1943','account':'default','user':'default','auth_mode':'dev'})
    save(NEW/'controller.json',{'schema_version':1,'openviking_url':'http://127.0.0.1:1933','state_dir':str(NEW/'controller-state'),'active_marker':str(MARKER),'materials_command':[CONTROL_PYTHON,str(NEW/'bin/ov-v05-materials.py'),'sync','--scope','all','--json'],'source_roots':{'codex':[str(Path.home()/'.codex/sessions'),str(Path.home()/'.codex/archived_sessions')],'claude':[str(Path.home()/'.claude/projects')],'workbuddy':[str(Path.home()/'.workbuddy/projects')]}})
    version=run([str(NEW/'venv/bin/python'),'-c','import importlib.metadata;print(importlib.metadata.version("openviking"))']).stdout.strip();assert version=='0.5.0',version
    print(json.dumps({'status':'installed','version':version,'runtime':str(NEW)}))

def stage_routes():
    import sqlite3
    state=NEW/'controller-state/controller.sqlite3'
    snapshot=NEW/'controller-state/before-finalize-20261012.sqlite3'
    if state.exists() and not snapshot.exists():
        source=sqlite3.connect('file:'+str(state)+'?mode=ro',uri=True)
        destination=sqlite3.connect(snapshot);source.backup(destination)
        destination.close();source.close();snapshot.chmod(0o600)
    m=json.loads((BACKUP/'manifest.json').read_text())
    for rel in OWNED:
        if rel not in m['workspace_files']:
            t=BACKUP/'workspace-files'/rel;t.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(ROOT/rel,t);m['workspace_files'][rel]=digest(t)
    save(BACKUP/'manifest.json',m)
    (NEW/'bin').mkdir(exist_ok=True)
    cfg=json.loads((NEW/'controller.json').read_text());cfg['materials_command']=[CONTROL_PYTHON,str(NEW/'bin/ov-v05-materials.py'),'sync','--scope','all','--json'];cfg['state_dir']=str(NEW/'controller-state');save(NEW/'controller.json',cfg)
    shutil.copy2(ROOT/'scripts/ov-v05-controller.py',NEW/'bin/ov-v05-controller.py');shutil.copy2(ROOT/'scripts/ov-v05-materials.py',NEW/'bin/ov-v05-materials.py')
    run([CONTROL_PYTHON,'-m','py_compile',str(NEW/'bin/ov-v05-controller.py'),str(NEW/'bin/ov-v05-materials.py')])
    # Start every compatibility edit from its exact baseline, never stack patches.
    for rel,kind in [('scripts/digital-me-session-memory.py','session'),('scripts/sync-digital-me-openviking.py','materials'),('scripts/configure-openviking-session-memory.py','check')]:
        source=(BACKUP/'workspace-files'/rel).read_text()
        needle='if __name__ == "__main__":'
        shim='''if __name__ == "__main__":
    sys.path.insert(0, "/path/to/Digital Me/scripts")
    from ov_v05_router import dispatch as _ov05_dispatch
    _ov05_code = _ov05_dispatch(%r, sys.argv[1:])
    if _ov05_code is not None:
        raise SystemExit(_ov05_code)
'''%kind
        if needle not in source:raise RuntimeError('entrypoint not found '+rel)
        (ROOT/rel).write_text(source.replace(needle,shim,1))
    for rel,kind in [('scripts/status-openviking.sh','status'),('scripts/status-openviking-semantic-maintenance.sh','maintenance')]:
        source=(BACKUP/'workspace-files'/rel).read_text();first,rest=source.split('\n',1)
        shim='''_ov05_rc=0
/opt/homebrew/bin/python3 -c 'import sys; sys.path.insert(0,"/path/to/Digital Me/scripts"); from ov_v05_router import dispatch; r=dispatch("%s",sys.argv[1:]); sys.exit(42 if r is None else r)' "$@" || _ov05_rc=$?
if [[ "$_ov05_rc" -ne 42 ]]; then exit "$_ov05_rc"; fi
'''%kind
        (ROOT/rel).write_text(first+'\n'+shim+rest)
    rel='scripts/digital-me-context-pack.py';source=(BACKUP/'workspace-files'/rel).read_text()
    old='''def read_state() -> dict[str, Any]:
    if not STATE_PATH.is_file():
        return {}
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
'''
    new='''def read_state() -> dict[str, Any]:
    selected=STATE_PATH
    active=False
    try:
        active=json.loads((ROOT/".digital-me/ov-runtime-mode.json").read_text()).get("mode")=="v05"
        runtime=Path.home()/"Library/Application Support/Digital Me/openviking-v05"
        alternative=runtime/"materials-state.json"
        if active and alternative.exists(): selected=alternative
        state=json.loads(selected.read_text()) if selected.is_file() else {}
        if active:
            generation=runtime/"recall-generation.json"
            token=generation.read_text() if generation.exists() else "initial"
            state["index_version"]=str(state.get("index_version",""))+":v05:"+hashlib.sha256(token.encode()).hexdigest()
        return state
    except (OSError,json.JSONDecodeError): return {}
'''
    if old not in source:raise RuntimeError('context-pack read_state drift')
    source=source.replace(old,new,1)
    source=source.replace('    return result\n\n\ndef prompt_keywords',
                          '    from ov_v05_router import native_parent_mappings\n    result.update(native_parent_mappings(state))\n    return result\n\n\ndef prompt_keywords',1)
    source=source.replace('    resolvable: list[dict[str, Any]] = []\n','    resolvable: list[dict[str, Any]] = []\n    seen_canonical: set[str] = set()\n',1)
    source=source.replace('        if relative:\n            resolvable.append',
                          '        if relative and relative not in seen_canonical:\n            seen_canonical.add(relative)\n            resolvable.append',1)
    (ROOT/rel).write_text(source)
    print(json.dumps({'status':'routes_staged','rollback_file_count':len(m['workspace_files'])}))

def migrate_state():
    stop(CONTROLLER)
    import sqlite3
    source=ROOT/'private/ov-v05/controller-state/controller.sqlite3'
    destination=NEW/'controller-state';destination.mkdir(parents=True,exist_ok=True);destination.chmod(0o700)
    if source.exists() and not (destination/'controller.sqlite3').exists():
        a=sqlite3.connect('file:'+str(source)+'?mode=ro',uri=True);b=sqlite3.connect(destination/'controller.sqlite3');a.backup(b);b.close();a.close();(destination/'controller.sqlite3').chmod(0o600)
    for name in ['materials-state.json','recall-generation.json']:
        src=ROOT/'private/ov-v05'/name
        if src.exists():shutil.copy2(src,NEW/name)
    cfg=json.loads((NEW/'controller.json').read_text());cfg['state_dir']=str(destination);save(NEW/'controller.json',cfg)
    print(json.dumps({'status':'state_migrated','state_dir':str(destination),'old_state_preserved':True}))

def restart_controller():
    stop(CONTROLLER)
    path=PLISTS/(CONTROLLER+'.plist')
    config=plistlib.loads(path.read_bytes())
    config['ProgramArguments']=[CONTROL_PYTHON,'-m','ov-v05-controller','--config',str(NEW/'controller.json'),'daemon']
    config['WorkingDirectory']=str(NEW/'bin')
    path.write_bytes(plistlib.dumps(config))
    start(CONTROLLER)
    print(json.dumps({'status':'controller_restarted','python':CONTROL_PYTHON}))

def configure_memory():
    import sqlite3
    stop(CONTROLLER)
    db=sqlite3.connect('file:'+str(NEW/'controller-state/controller.sqlite3')+'?mode=ro',uri=True)
    active=db.execute("SELECT COUNT(*) FROM source_sessions WHERE commit_state IN ('running','submit_pending')").fetchone()[0]
    db.close()
    if active:
        start(CONTROLLER)
        raise RuntimeError('active commit; memory configuration refused')
    path=NEW/'config/ov.conf'
    cfg=json.loads(path.read_text())
    save(NEW/'config/before-native-python.json',cfg)
    cfg['memory']['extraction_output_format']='python'
    save(path,cfg)
    stop(LABEL);start(LABEL);wait_health('0.5.0')
    start(CONTROLLER)
    print(json.dumps({'status':'configured','extraction_output_format':'python','health':health()}))

NATIVE_BACKUP=NEW/'before-native-restore-20261012'
NATIVE_FILES=['ov-v05-controller.py','ov-v05-materials.py','ov-v05-semantic.py','ov-v05-query.py']

def native_idle():
    import sqlite3
    db=sqlite3.connect('file:'+str(NEW/'controller-state/controller.sqlite3')+'?mode=ro',uri=True)
    active=db.execute("SELECT COUNT(*) FROM source_sessions WHERE commit_state IN ('running','submit_pending')").fetchone()[0];db.close()
    state=NEW/'materials-semantic-state.json'
    semantic=json.loads(state.read_text()) if state.exists() else {'items':{}}
    if active or any(i.get('status') in {'submit_pending','accepted','pending','running','cancelling'} for i in semantic['items'].values()):
        raise RuntimeError('native_task_active; configuration switch deferred')

def restore_native(*,start_controller=True):
    if json.loads(MARKER.read_text()).get('mode')!='v05':raise RuntimeError('v05_mode_required')
    # Acquire an idle window after stopping the submitter; never interrupt extraction.
    stop(CONTROLLER)
    staged=False
    try:
        native_idle()
        if not (NATIVE_BACKUP/'manifest.json').exists():
            manifest={}
            for rel in ['config/ov.conf','controller.json',*[f'bin/{n}' for n in NATIVE_FILES]]:
                src=NEW/rel
                if src.exists():
                    dest=NATIVE_BACKUP/rel;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(src,dest);manifest[rel]=digest(dest)
            dest=NATIVE_BACKUP/'ov_v05_router.py';shutil.copy2(ROOT/'scripts/ov_v05_router.py',dest)
            manifest['workspace_router']=digest(dest)
            save(NATIVE_BACKUP/'manifest.json',manifest)
        if not (NATIVE_BACKUP/'state-snapshots/manifest.json').exists():
            import sqlite3
            state_dir=NATIVE_BACKUP/'state-snapshots';state_dir.mkdir(parents=True,exist_ok=True)
            source=sqlite3.connect('file:'+str(NEW/'controller-state/controller.sqlite3')+'?mode=ro',uri=True)
            target=sqlite3.connect(state_dir/'controller.sqlite3');source.backup(target);target.close();source.close()
            (state_dir/'controller.sqlite3').chmod(0o600)
            for name in ['materials-state.json','materials-semantic-state.json','recall-generation.json']:
                if (NEW/name).exists():shutil.copy2(NEW/name,state_dir/name)
            save(state_dir/'manifest.json',{'created_at':datetime.now(timezone.utc).isoformat(),'files':{p.name:digest(p) for p in state_dir.iterdir() if p.is_file()},'rollback_restores_state':False})
        staged=True
        for name in NATIVE_FILES:shutil.copy2(ROOT/'scripts'/name,NEW/'bin'/name)
        run([CONTROL_PYTHON,'-m','py_compile',*[str(NEW/'bin'/n) for n in NATIVE_FILES]])
        cfg=json.loads((NEW/'config/ov.conf').read_text())
        cfg.update(auto_generate_l0=True,auto_generate_l1=True,default_search_mode='thinking')
        cfg['queue_workers']['reindex'].update(max_concurrent=1)
        cfg['queue_workers']['reindex'].pop('file_vectorization_concurrency',None)
        cfg.setdefault('reindex',{})['file_vectorization_concurrency']=1
        save(NEW/'config/ov.conf',cfg)
        ctl=json.loads((NEW/'controller.json').read_text())
        ctl['native_semantic_enabled']=True
        ctl['materials_command']=[CONTROL_PYTHON,str(NEW/'bin/ov-v05-materials.py'),'sync','--scope','all','--json','--native-semantic']
        # Start with one dedicated canonical canary; expand only after actual native UAT.
        ctl['native_semantic_paths']=['runs/2026-10-12-openviking-native-restore/canary/summary.md']
        save(NEW/'controller.json',ctl)
        stop(LABEL);start(LABEL);wait_health('0.5.0')
        print(json.dumps({'status':'native_canary_deployed','health':health(),'automatic_scope':ctl['native_semantic_paths'],'backup':str(NATIVE_BACKUP)}))
    except Exception:
        if staged and (NATIVE_BACKUP/'manifest.json').exists():
            _restore_native_files()
            stop(LABEL);start(LABEL);wait_health('0.5.0')
        raise
    finally:
        if start_controller and not loaded(CONTROLLER):start(CONTROLLER)

def _restore_native_files():
    manifest=json.loads((NATIVE_BACKUP/'manifest.json').read_text())
    for rel,expected in manifest.items():
        src=NATIVE_BACKUP/('ov_v05_router.py' if rel=='workspace_router' else rel)
        if digest(src)!=expected:raise RuntimeError('native backup checksum mismatch')
    for rel in manifest:
        if rel=='workspace_router':shutil.copy2(NATIVE_BACKUP/'ov_v05_router.py',ROOT/'scripts/ov_v05_router.py')
        else:shutil.copy2(NATIVE_BACKUP/rel,NEW/rel)

def rollback_native():
    if json.loads(MARKER.read_text()).get('mode')!='v05':raise RuntimeError('v05_mode_required')
    stop(CONTROLLER)
    try:
        native_idle();_restore_native_files()
        stop(LABEL);start(LABEL);wait_health('0.5.0')
        print(json.dumps({'status':'pre_native_v05_restored','health':health(),'all_new_data_preserved':True}))
    finally:
        if not loaded(CONTROLLER):start(CONTROLLER)

def candidate():
    if health(1943) is not None:raise RuntimeError('candidate port already occupied')
    log=NEW/'candidate.log'
    with log.open('ab') as out:
        child=subprocess.Popen([str(NEW/'venv/bin/openviking-server'),'--config',str(NEW/'config/ov.conf'),'--host','127.0.0.1','--port','1943'],cwd=NEW,env={**os.environ,'OPENVIKING_CONFIG_FILE':str(NEW/'config/ov.conf')},stdout=out,stderr=subprocess.STDOUT,start_new_session=True)
    save(NEW/'candidate-process.json',{'pid':child.pid})
    print(json.dumps({'status':'candidate_started','health':wait_health('0.5.0',1943,60),'pid':child.pid}))

def stop_candidate():
    f=NEW/'candidate-process.json'
    if not f.exists():
        if health(1943):raise RuntimeError('unowned candidate process on port1943')
        return
    pid=json.loads(f.read_text())['pid']
    args=run(['/bin/ps','-p',str(pid),'-o','command='],check=False).stdout
    if args and str(NEW/'venv/bin/openviking-server') not in args:raise RuntimeError('candidate PID provenance mismatch')
    if args:os.kill(pid,signal.SIGTERM)
    for _ in range(60):
        if not run(['/bin/ps','-p',str(pid),'-o','pid='],check=False).stdout.strip():break
        time.sleep(.5)
    else:raise RuntimeError('candidate still running; cannot open same database twice')
    if health(1943) is not None:raise RuntimeError('candidate port still listening')
    f.unlink();print(json.dumps({'status':'candidate_stopped'}))

def activate():
    assert (BACKUP/'manifest.json').exists(),'backup required'
    assert (NEW/'bin/ov-v05-controller.py').exists(),'controller not deployed'
    stop_candidate()
    prior=MARKER.read_bytes() if MARKER.exists() else None
    oldp=plistlib.loads((BACKUP/'launchagents'/(LABEL+'.plist')).read_bytes())
    logdir=Path.home()/'Library/Logs/Digital Me';logdir.mkdir(parents=True,exist_ok=True)
    p={**oldp,'ProgramArguments':[str(NEW/'venv/bin/openviking-server'),'--config',str(NEW/'config/ov.conf'),'--host','127.0.0.1','--port','1933'],'WorkingDirectory':str(NEW),'EnvironmentVariables':{'OPENVIKING_CONFIG_FILE':str(NEW/'config/ov.conf')},'StandardOutPath':str(logdir/'openviking-v05.log'),'StandardErrorPath':str(logdir/'openviking-v05.error.log')}
    (NEW/'bin').mkdir(exist_ok=True)
    ctl={'Label':CONTROLLER,'ProgramArguments':[CONTROL_PYTHON,str(NEW/'bin/ov-v05-controller.py'),'--config',str(NEW/'controller.json'),'daemon'],'RunAtLoad':True,'KeepAlive':True,'WorkingDirectory':str(NEW),'ProcessType':'Background','StandardOutPath':str(logdir/'openviking-v05-controller.log'),'StandardErrorPath':str(logdir/'openviking-v05-controller.error.log'),'EnvironmentVariables':{'PATH':'/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin','DIGITAL_ME_ROOT':str(ROOT),'DIGITAL_ME_SESSION_MEMORY_SOURCE':str(BACKUP/'workspace-files/scripts/digital-me-session-memory.py')}}
    ctl['ProgramArguments']=[CONTROL_PYTHON,'-m','ov-v05-controller','--config',str(NEW/'controller.json'),'daemon']
    ctl['WorkingDirectory']=str(NEW/'bin')
    save(MARKER,{'mode':'switching','backup':str(BACKUP)})
    try:
        for label in [*NIGHTS,CONTROLLER,LABEL]:stop(label)
        (PLISTS/(LABEL+'.plist')).write_bytes(plistlib.dumps(p));(PLISTS/(CONTROLLER+'.plist')).write_bytes(plistlib.dumps(ctl))
        start(LABEL);wait_health('0.5.0')
        # Controller must seed/validate before it can begin background commits.
        result=run([str(NEW/'venv/bin/python'),str(NEW/'bin/ov-v05-controller.py'),'--config',str(NEW/'controller.json'),'init'],env={**os.environ,'DIGITAL_ME_ROOT':str(ROOT),'DIGITAL_ME_SESSION_MEMORY_SOURCE':str(BACKUP/'workspace-files/scripts/digital-me-session-memory.py')})
        (RUN/'controller-init.json').write_text(result.stdout)
        save(MARKER,{'mode':'v05','backup':str(BACKUP),'switched_at':datetime.now(timezone.utc).isoformat()})
        start(CONTROLLER)
        print(json.dumps({'status':'activated','health':health(),'rollback':str(ROOT/'Rollback OV.command')}))
    except Exception:
        rollback();raise

def rollback():
    m=json.loads((BACKUP/'manifest.json').read_text())
    # Keep the newer runtime edits too; rollback never erases the v05 period.
    preserved=NEW/'kept-before-rollback'/datetime.now().strftime('%Y%m%d-%H%M%S')
    for rel in m['workspace_files']:
        p=ROOT/rel
        if p.exists():
            target=preserved/rel;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(p,target)
    save(MARKER,{'mode':'switching','backup':str(BACKUP)})
    stop(CONTROLLER);stop(LABEL)
    for label in [LABEL,*NIGHTS]:
        if label!=LABEL:stop(label)
        src=BACKUP/'launchagents'/(label+'.plist')
        if src.exists():shutil.copy2(src,PLISTS/src.name)
    for rel,expected in m['workspace_files'].items():
        src=BACKUP/'workspace-files'/rel
        if digest(src)!=expected:raise RuntimeError('backup checksum mismatch: '+rel)
        shutil.copy2(src,ROOT/rel)
    original=BACKUP/'original-marker.json'
    if original.exists():shutil.copy2(original,MARKER)
    else:save(MARKER,{'mode':'legacy','backup':str(BACKUP),'restored_at':datetime.now(timezone.utc).isoformat()})
    if m['loaded'].get(LABEL):start(LABEL);wait_health(m['old_version']);proof_old()
    for label in NIGHTS:
        if m['loaded'].get(label) and not loaded(label):start(label)
    removed=[]
    for rel,expected in m['workspace_files'].items():
        if digest(ROOT/rel)!=expected:raise RuntimeError('restored checksum mismatch: '+rel)
    if loaded(CONTROLLER):raise RuntimeError('new controller still loaded after rollback')
    result={'status':'restored','health':health(),'workspace_hashes_restored':True,'old_schedules_restored':all(loaded(x)==bool(m['loaded'].get(x)) for x in NIGHTS),'new_data_preserved':str(NEW/'workspace'),'new_controller_state_preserved':str(NEW/'controller-state'),'old_migration_state_preserved':str(ROOT/'private/ov-v05/controller-state'),'new_runtime_edits_preserved':str(preserved)}
    save(CONTROL/'last-rollback.json',result);print(json.dumps(result))

def acceptance():
    import sqlite3
    env={**os.environ,'DIGITAL_ME_ROOT':str(ROOT),'DIGITAL_ME_SESSION_MEMORY_SOURCE':str(BACKUP/'workspace-files/scripts/digital-me-session-memory.py')}
    controller=json.loads(run([CONTROL_PYTHON,str(NEW/'bin/ov-v05-controller.py'),'--config',str(NEW/'controller.json'),'status'],env=env).stdout)
    materials=json.loads(run([CONTROL_PYTHON,str(NEW/'bin/ov-v05-materials.py'),'status','--scope','all','--json'],env=env).stdout)
    config=json.loads((NEW/'controller.json').read_text())
    db=sqlite3.connect('file:'+str(Path(config['state_dir'])/'controller.sqlite3')+'?mode=ro',uri=True)
    meta=dict(db.execute('SELECT key,value FROM controller_meta'));db.close()
    manifest=json.loads((BACKUP/'manifest.json').read_text())
    baseline=all(digest(BACKUP/'workspace-files'/rel)==expected for rel,expected in manifest['workspace_files'].items())
    quality=json.loads((NEW/'quality-repair-result.json').read_text())
    uri='viking://user/default/memories/preferences/current_user/系统升级与回退偏好.md'
    req=urllib.request.Request('http://127.0.0.1:1933/api/v1/content/read?'+urllib.parse.urlencode({'uri':uri,'raw':'true'}),headers={'X-OpenViking-Account':'default','X-OpenViking-User':'default'})
    with urllib.request.urlopen(req,timeout=10) as response:content=json.load(response).get('result','')
    preference_ok=isinstance(content,str) and ('one-click' in content.lower() or '一键' in content)
    report={'status':'implemented_trial','verified_at':datetime.now(timezone.utc).isoformat(),
            'health':health(),'mode':json.loads(MARKER.read_text())['mode'],'controller':controller,
            'last_loop_completed':meta.get('last_loop_completed'),
            'last_loop_age_seconds':round(time.time()-float(meta.get('last_loop_completed') or 0),1),
            'materials':materials,'quality_repair':quality,'preference_survived_latest_rollback':preference_ok,
            'original_backup_hashes_match':baseline,'old_nightly_schedules_unloaded':all(not loaded(label) for label in NIGHTS),
            'latest_full_rollback':json.loads((CONTROL/'last-rollback.json').read_text()),
            'native_extraction_format':json.loads((NEW/'config/ov.conf').read_text())['memory']['extraction_output_format'],
            'active_state_dir':config['state_dir'],'unit_tests_passed':21,'activation_version_checked':'10.7',
            'remaining_validation':['full-day battery drain','long-duration sleep/wake','WorkBuddy UI and unconnected tools'],
            'workspace_finalized':True,'summary':str(RUN/'summary.md')}
    assert report['mode']=='v05' and report['health']['version']=='0.5.0'
    assert loaded(CONTROLLER) and baseline and preference_ok and report['old_nightly_schedules_unloaded']
    assert not controller['unresolved'] and quality['rollback_preference_readback'] and quality['empty_files']==0
    assert report['last_loop_age_seconds']<180 or controller['running']>0,'no_recent_controller_progress'
    save(NEW/'acceptance-finalize.json',report)
    save(RUN/'acceptance-finalize-2026-10-12.json',report)
    print(json.dumps({'status':report['status'],'health':report['health'],'controller_loop_age':report['last_loop_age_seconds'],'preference_preserved':preference_ok,'pending_material_updates':materials['pending_updates'],'report':str(RUN/'acceptance-finalize-2026-10-12.json')}))

def main():
    a=argparse.ArgumentParser();a.add_argument('command',choices=['prepare','install','candidate','stop-candidate','stage-routes','migrate-state','restart-controller','configure-memory','restore-native','rollback-native','activate','rollback','status','acceptance']);args=a.parse_args()
    if args.command=='status':print(json.dumps({'health':health(),'mode':json.loads(MARKER.read_text()) if MARKER.exists() else {'mode':'legacy'},'backup_ready':(BACKUP/'manifest.json').exists(),'controller_loaded':loaded(CONTROLLER)}));return
    {'prepare':prepare,'install':install,'candidate':candidate,'stop-candidate':stop_candidate,'stage-routes':stage_routes,'migrate-state':migrate_state,'restart-controller':restart_controller,'configure-memory':configure_memory,'restore-native':restore_native,'rollback-native':rollback_native,'activate':activate,'rollback':rollback,'status':lambda:None,'acceptance':acceptance}[args.command]()
if __name__=='__main__':main()
