#!/usr/bin/env python3
"""Read-only, artifact-based display; queue counters are never summary counts."""
import argparse
import json
import os
import sys
from pathlib import Path


def verified(item):
    a = item.get('acceptance') or {}
    return (item.get('status') == 'processed'
            and a.get('semantic_artifact_verified') is True
            and a.get('semantic_generated') == 1
            and bool(a.get('semantic_sha256')))


def batch_lines(batch):
    items = batch.get('results') or []
    success = sum(verified(x) for x in items)
    failed = sum(x.get('status') == 'failed' for x in items)
    unverified = sum(x.get('status') == 'processed' and not verified(x) for x in items)
    if batch.get('dry_run'):
        return '语义刷新：dry-run，未执行真实摘要生成'
    if not items:
        return f"语义刷新：本轮无已验收摘要；执行状态={batch.get('reason', 'unknown')}"
    return (f'语义刷新（本轮候选）：成功 {success}，失败 {failed}，未验收 {unverified}\n'
            f'摘要回读：通过 {success} 项（生成数及摘要哈希验证）')


def current_report(ledger, runs):
    lines = []
    try:
        items = json.loads(ledger.read_text())['candidates']
        pending = sum(x.get('status') in ('pending', 'approved') for x in items)
        auto_pending = sum(x.get('status') == 'pending' and x.get('risk') == 'auto' for x in items)
        approval_pending = sum(x.get('status') == 'pending' and x.get('risk') == 'confirmation_required' for x in items)
        approved_pending = sum(x.get('status') == 'approved' for x in items)
        failed = sum(x.get('status') == 'failed' for x in items)
        lines.append(f'当前候选：待处理 {pending}；历史失败记录 {failed}（不代表本轮失败）')
        lines.append(f'候选分层：自动待处理 {auto_pending}，待批准 {approval_pending}，已批准待处理 {approved_pending}')
        lines.append(f'当前候选版本已验收摘要：{sum(verified(x) for x in items)}')
    except (OSError, ValueError, KeyError, TypeError):
        lines.append('当前候选：不可用，不能推断为 0')
    for folder in sorted(runs.glob('*openviking-semantic-maintenance*'), reverse=True):
        try:
            body = (folder / 'summary.md').read_text()
        except OSError:
            continue
        if '模式：scheduled-drain' not in body:
            continue
        lines.insert(0, f'最近夜间运行：{folder.name}')
        try:
            data = body.split('- Semantic refresh candidate result：', 1)[1].lstrip()
            batch, _ = json.JSONDecoder().raw_decode(data)
            lines.insert(1, batch_lines(batch))
        except (ValueError, IndexError, TypeError):
            lines.insert(1, '语义刷新：该次记录缺少可读验收结果，状态未知')
        break
    else:
        lines.insert(0, '最近夜间运行：无记录')
    return '\n'.join(lines)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--batch', action='store_true')
    p.add_argument('--ledger', type=Path, default=Path(os.environ.get("DIGITAL_ME_OV_CANDIDATE_LEDGER", str(Path.home() / ".local/state/digital-me/openviking-sync/semantic-refresh-candidates.json"))))
    p.add_argument('--runs', type=Path, default=Path(os.environ.get("DIGITAL_ME_RUNS_DIR", str(Path(__file__).resolve().parents[1] / "runs"))))
    args = p.parse_args()
    print(batch_lines(json.load(sys.stdin)) if args.batch else current_report(args.ledger, args.runs))


if __name__ == '__main__':
    main()
