# Proposal Gate

`proposal_gate.py` 只负责本地 candidate / pending 记录和 dedup，不直接更新 Persona、Master Context、runtime skill 或外部系统。

```bash
python3 scripts/proposal_gate.py \
  --root "$HOME/Documents/Digital Employee" \
  create \
  --title "Example stable workflow" \
  --summary "记录需要人工确认的稳定工作模式。" \
  --source "user-confirmed"

python3 scripts/proposal_gate.py \
  --root "$HOME/Documents/Digital Employee" list
```
