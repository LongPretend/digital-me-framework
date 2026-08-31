#!/usr/bin/env python3
"""Read stable queue counters from an OpenViking status JSON payload."""

from __future__ import annotations

import json
import re
import sys


def main() -> int:
    payload = json.load(sys.stdin)
    result = payload.get("result") or {}
    queue = ((result.get("components") or {}).get("queue") or {}).get("status") or ""
    pattern = re.compile(
        r"\|\s*(Embedding|Semantic|Semantic-Nodes)\s*\|"
        r"\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|"
    )
    values = {}
    for match in pattern.finditer(str(queue)):
        values[match.group(1)] = {
            "pending": int(match.group(2)),
            "processing": int(match.group(3)),
            "processed": int(match.group(4)),
            "requeued": int(match.group(5)),
            "errors": int(match.group(6)),
            "total": int(match.group(7)),
        }
    if not values:
        print(json.dumps({"ok": False, "error": "queue_status_not_found"}))
        return 1
    output = {}
    for name, prefix in (
        ("Semantic", "semantic"),
        ("Semantic-Nodes", "nodes"),
        ("Embedding", "embedding"),
    ):
        item = values.get(name, {})
        for field in ("pending", "processing", "processed", "requeued", "errors"):
            output[f"{prefix}_{field}"] = item.get(field, 0)
    output["ok"] = True
    print(json.dumps(output, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
