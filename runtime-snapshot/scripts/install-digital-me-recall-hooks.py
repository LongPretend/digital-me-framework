#!/usr/bin/env python3
import argparse,json,shutil,time
from pathlib import Path
P=Path.home()/'.codex/hooks.json'; MARK='digital-me-recall-audit-v1'; SCRIPT=str(Path(__file__).resolve().with_name("digital-me-recall-hook.py"))
def entry(kind): return {'hooks':[{'type':'command','command':f'python3 "{SCRIPT}" {kind}','timeout':10,'statusMessage':MARK}], '_digitalMeId':MARK}
def main():
 a=argparse.ArgumentParser(); a.add_argument('--remove',action='store_true'); x=a.parse_args(); data=json.loads(P.read_text()) if P.exists() else {'hooks':{}}; hooks=data.setdefault('hooks',{})
 for k in list(hooks): hooks[k]=[e for e in hooks[k] if e.get('_digitalMeId')!=MARK]
 if not x.remove:
  for k,v in [('UserPromptSubmit','prompt'),('Stop','stop'),('SessionEnd','end')]: hooks.setdefault(k,[]).append(entry(v))
 P.parent.mkdir(parents=True,exist_ok=True)
 if P.exists(): shutil.copy2(P,P.with_name(f'hooks.json.backup.{time.strftime("%Y%m%d%H%M%S")}'))
 P.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n'); P.chmod(0o600); print(P)
if __name__=='__main__': main()
