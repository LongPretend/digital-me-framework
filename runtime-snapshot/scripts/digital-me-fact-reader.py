#!/usr/bin/env python3
"""Read one canonical fact with deterministic OV/local provenance.

OV is preferred only when its managed copy checksum matches the local file.
The reader never changes canonical files and suppresses repeated injection for
the same task key + content identity while still recording an audit receipt.
"""
from __future__ import annotations
import argparse, hashlib, importlib.util, json, os, subprocess, tempfile, sys, time
from pathlib import Path

ROOT = Path(os.environ.get("DIGITAL_ME_ROOT", str(Path(__file__).resolve().parents[1])))
STATE_DIR = Path(os.environ.get("DIGITAL_ME_OV_STATE_DIR", str(Path.home() / ".local/state/digital-me/openviking-sync")))
STATE_PATH = Path(os.environ.get("DIGITAL_ME_OV_STATE_PATH", str(STATE_DIR / "state-v3.json")))
READ_CACHE = STATE_DIR / "fact-read-cache.json"
OV_BIN = Path(os.environ.get("DIGITAL_ME_OV_BIN", str(Path.home() / ".local/share/digital-me/openviking/venv/bin/ov")))
LOCAL_CONFIG = Path(os.environ.get("OPENVIKING_LOCAL_CLI_CONFIG_FILE", str(Path.home() / ".openviking/ovcli.conf.local")))

spec = importlib.util.spec_from_file_location("sync_digital_me_openviking", ROOT / "scripts/sync-digital-me-openviking.py")
sync = importlib.util.module_from_spec(spec); assert spec and spec.loader; sys.modules[spec.name] = sync; spec.loader.exec_module(sync)
audit_spec = importlib.util.spec_from_file_location("digital_me_recall_audit", ROOT / "scripts/digital_me_recall_audit.py")
audit = importlib.util.module_from_spec(audit_spec); assert audit_spec and audit_spec.loader; sys.modules[audit_spec.name] = audit; audit_spec.loader.exec_module(audit)

def sha(path: Path) -> str:
 d=hashlib.sha256();
 with path.open("rb") as f:
  for chunk in iter(lambda:f.read(1024*1024),b""): d.update(chunk)
 return d.hexdigest()

def cache_load() -> dict:
 try:
  data=json.loads(READ_CACHE.read_text(encoding="utf-8"))
  return data if isinstance(data,dict) else {}
 except (OSError, json.JSONDecodeError): return {}

def cache_save(data: dict) -> None:
 STATE_DIR.mkdir(parents=True, exist_ok=True); os.chmod(STATE_DIR,0o700)
 tmp=READ_CACHE.with_suffix(".tmp"); tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8"); tmp.replace(READ_CACHE); os.chmod(READ_CACHE,0o600)

def cache_prune(data: dict, now: float | None = None, days: int = 14) -> dict:
 cutoff=(now if now is not None else time.time())-days*86400
 kept={}
 for key,value in data.items():
  if not isinstance(value,dict): continue
  try: updated=float(value.get("updated_at",0) or 0)
  except (TypeError,ValueError): continue
  if updated >= cutoff: kept[key]=value
 return kept

def resolved_thread_id(value: str | None) -> str:
 """Use the explicit Codex thread when available; otherwise a stable local id."""
 value=value or os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_SESSION_ID")
 if value: return value
 return "local-" + hashlib.sha256(str(ROOT.resolve()).encode("utf-8")).hexdigest()[:12]

def ov_get(uri: str) -> tuple[str,str] | None:
 if not OV_BIN.is_file() or not LOCAL_CONFIG.is_file(): return None
 env=os.environ.copy(); env["OPENVIKING_CLI_CONFIG_FILE"]=str(LOCAL_CONFIG)
 try:
  with tempfile.TemporaryDirectory(prefix="digital-me-fact-") as td:
   out=Path(td)/"fact.md"; p=subprocess.run([str(OV_BIN),"get",uri,str(out)],cwd=ROOT,env=env,text=True,capture_output=True,timeout=12,check=False)
   if p.returncode or not out.is_file(): return None
   return out.read_text(encoding="utf-8",errors="replace"),sha(out)
 except (OSError, subprocess.TimeoutExpired): return None

def main() -> int:
 p=argparse.ArgumentParser(); p.add_argument("path"); p.add_argument("--task-key",default=""); p.add_argument("--thread-id"); p.add_argument("--turn-id"); p.add_argument("--force-local",action="store_true"); p.add_argument("--verify",action="store_true"); a=p.parse_args()
 local=(ROOT / a.path).resolve() if not Path(a.path).is_absolute() else Path(a.path).resolve()
 try: local.relative_to(ROOT.resolve())
 except ValueError: print("fact path must be inside Digital Me",file=__import__('sys').stderr); return 2
 if not local.is_file(): print(f"missing canonical: {local}",file=__import__('sys').stderr); return 2
 relative=local.relative_to(ROOT.resolve()).as_posix(); local_sha=sha(local); identity=f"{relative}:{local_sha}"
 state={}
 try: state=json.loads(STATE_PATH.read_text(encoding="utf-8"))
 except (OSError,json.JSONDecodeError): pass
 item=(state.get("items") or {}).get(relative,{})
 uri=str(item.get("uri") or sync.target_uri(relative,item.get("scope","workspace")))
 ov_sha=None; source="local-canonical"; content=local.read_text(encoding="utf-8",errors="replace"); fallback=False
 # --verify intentionally reads local canonical text, but still probes OV so
 # the audit contains the remote checksum and can prove whether it matched.
 should_probe_ov=(not a.force_local or a.verify) and item.get("status") in {"active","blocked"} and item.get("sha256")==local_sha
 if should_probe_ov:
  got=ov_get(uri)
  if got:
   ov_sha=got[1]
   if got[1]!=local_sha: fallback=True
   elif not a.verify: content,source=got[0],"openviking-l2"
  else:
   fallback=True
 cache=cache_prune(cache_load()); thread_id=resolved_thread_id(a.thread_id)
 key=f"{thread_id}:{a.task_key}:{identity}" if a.task_key else ""
 duplicate=bool(key and key in cache)
 if duplicate: content=""
 if key: cache[key]={"identity":identity,"source":source,"updated_at":time.time()}; cache_save(cache)
 rid=audit.record_fact_read(thread_id=thread_id,turn_id=a.turn_id or os.environ.get("CODEX_TURN_ID"),task_key=a.task_key,content_identity=identity,canonical_path=relative,source=source,fallback=fallback,local_sha256=local_sha,ov_sha256=ov_sha,duplicate_suppressed=duplicate,semantic_refresh=bool(item.get("semantic_status") not in (None,"ready","complete")),snapshot_commit=os.environ.get("DIGITAL_ME_OV_SNAPSHOT_COMMIT"))
 print(json.dumps({"read_id":rid,"thread_id":thread_id,"source":source,"canonical_path":relative,"content_identity":identity,"local_sha256":local_sha,"ov_sha256":ov_sha,"fallback":fallback,"duplicate_suppressed":duplicate},ensure_ascii=False))
 if not duplicate: print(content,end="" if content.endswith("\n") else "\n")
 return 0
if __name__=="__main__": raise SystemExit(main())
