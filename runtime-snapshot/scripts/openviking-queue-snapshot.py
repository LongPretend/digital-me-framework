#!/usr/bin/env python3
"""Parse OpenViking status JSON into stable queue counters."""

from __future__ import annotations

import json
import re
import sys


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"invalid_status_json:{exc}"}))
        return 1

    result = payload.get("result") or {}
    components = result.get("components") or {}
    queue = components.get("queue") or {}
    text = str(queue.get("status") or "")
    pattern = re.compile(
        r"\|\s*(Embedding|Semantic|Semantic-Nodes|ExternalParse|AddResource|SessionCommit)\s*\|"
        r"\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|"
    )
    values: dict[str, dict[str, int]] = {}
    for match in pattern.finditer(text):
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

    semantic = values.get("Semantic", {})
    nodes = values.get("Semantic-Nodes", {})
    embedding = values.get("Embedding", {})
    all_pending = sum(item.get("pending", 0) for item in values.values())
    all_processing = sum(item.get("processing", 0) for item in values.values())
    all_errors = sum(item.get("errors", 0) for item in values.values())
    output = {
        "ok": True,
        "queue_names": sorted(values),
        "queue_pending": all_pending,
        "queue_processing": all_processing,
        "queue_errors": all_errors,
        "semantic_pending": semantic.get("pending", 0),
        "semantic_processing": semantic.get("processing", 0),
        "semantic_processed": semantic.get("processed", 0),
        "semantic_errors": semantic.get("errors", 0),
        "node_pending": nodes.get("pending", 0),
        "node_processing": nodes.get("processing", 0),
        "node_processed": nodes.get("processed", 0),
        "node_errors": nodes.get("errors", 0),
        "embedding_pending": embedding.get("pending", 0),
        "embedding_processing": embedding.get("processing", 0),
        "embedding_processed": embedding.get("processed", 0),
        "embedding_errors": embedding.get("errors", 0),
        "embedding_requeued": embedding.get("requeued", 0),
    }
    print(json.dumps(output, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
