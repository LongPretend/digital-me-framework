#!/usr/bin/env python3
"""Explicit native context search on AC; ordinary find remains lightweight."""
import argparse
import importlib.util
import json
import sys
import time
import uuid
from pathlib import Path

def load_controller():
    spec=importlib.util.spec_from_file_location('ov05_query_controller',Path(__file__).parent/'ov-v05-controller.py')
    ctrl=importlib.util.module_from_spec(spec);sys.modules[spec.name]=ctrl;spec.loader.exec_module(ctrl)
    return ctrl

def main(argv=None):
    parser=argparse.ArgumentParser();parser.add_argument('query');parser.add_argument('--mode',choices=['auto','fast','thinking'],default='auto')
    parser.add_argument('--target',default='viking://resources/digital-me/v2');parser.add_argument('--context',default='');parser.add_argument('--limit',type=int,default=5)
    args=parser.parse_args(argv)
    ctrl=load_controller()
    ov=ctrl.OVHTTP('http://127.0.0.1:1933',timeout=20);ov.verify_health()
    if not args.target.startswith(('viking://resources/digital-me/','viking://user/default/')):raise ValueError('explicit_local_personal_scope_required')
    mode='fast' if args.mode=='auto' else args.mode;power=ctrl.read_power_status()
    if mode=='thinking' and not (power.ac and power.percent is not None and power.percent>=85 and power.thermal_normal):
        print(json.dumps({'status':'deferred','reason':'power_gate','requested_mode':'thinking'}));return 0
    body={'query':args.query,'target_uri':args.target,'limit':max(1,min(args.limit,8))}
    sid=None
    started=time.monotonic()
    try:
        if mode=='thinking':
            sid='dm05-query-'+uuid.uuid4().hex
            ov.request('POST','/api/v1/sessions',{'session_id':sid,'auto_commit_policy':None,'memory_policy':{'self':{'enabled':False},'peer':{'enabled':False},'working_memory':{'enabled':False}}})
            context=args.context or 'Use the local knowledge scope to resolve the user question with source evidence.'
            ov.append_batch(sid,[{'role':'user','content':context}]);body['session_id']=sid
        result=ov.request('POST','/api/v1/search/'+('search' if mode=='thinking' else 'find'),body)
    finally:
        if sid:
            ov.request('DELETE','/api/v1/sessions/'+sid)
    print(json.dumps({'status':'ok','mode':mode,'elapsed_seconds':round(time.monotonic()-started,2),'result':result},ensure_ascii=False))
    return 0

if __name__=='__main__':raise SystemExit(main())
