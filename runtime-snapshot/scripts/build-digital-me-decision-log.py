#!/usr/bin/env python3
"""Build a minimal, deterministic Digital Me Decision Log index."""

from __future__ import annotations

import argparse
import json
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path


OUTPUT = Path("context/decision-log/index.md")
DATE_PATTERN = re.compile(r"(20\d{2}-\d{2}-\d{2})")
CONFIRMED_STATUSES = {
    "confirmed": "confirmed",
    "implemented": "implemented",
    "adopted": "confirmed",
    "active": "confirmed",
    "已确认": "confirmed",
    "已实施": "implemented",
}


@dataclass(frozen=True)
class Decision:
    date: str
    project: str
    decision: str
    status: str
    source: str


def clean(value: object) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text.replace("|", "\\|")


def canonical_status(value: object) -> str | None:
    return CONFIRMED_STATUSES.get(clean(value).lower()) or CONFIRMED_STATUSES.get(clean(value))


def source_date(path: Path, text: str = "") -> str | None:
    match = DATE_PATTERN.search(path.name)
    if match:
        return match.group(1)
    match = re.search(r"^(?:日期|Date)\s*[:：]\s*(20\d{2}-\d{2}-\d{2})", text, re.MULTILINE | re.IGNORECASE)
    return match.group(1) if match else None


def title_from_markdown(path: Path, text: str) -> str:
    match = re.search(r"^#\s+(.+)$", text, re.MULTILINE)
    title = clean(match.group(1)) if match else ""
    title = re.sub(r"^(?:Proposal|Implemented|Proposal Updates?)\s*[:\-]\s*", "", title, flags=re.IGNORECASE)
    if title.lower() in {"proposed updates", "proposal", "implemented"} or not title:
        slug = DATE_PATTERN.sub("", path.stem).strip("-")
        title = clean(slug.replace("-", " "))
    return title[:180]


def project_from_markdown(text: str, fallback: str) -> str:
    match = re.search(r"^(?:项目|Project)\s*[:：]\s*([^\n]+)$", text, re.MULTILINE | re.IGNORECASE)
    return clean(match.group(1)) if match else fallback


def proposal_decisions(root: Path) -> list[Decision]:
    decisions: list[Decision] = []
    directory = root / "proposals/implemented"
    if not directory.is_dir():
        return decisions
    for path in sorted(directory.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        date = source_date(path, text)
        title = title_from_markdown(path, text)
        if not date or not title:
            continue
        decisions.append(
            Decision(
                date=date,
                project=project_from_markdown(text, "Digital Me"),
                decision=title,
                status="implemented",
                source=str(path.relative_to(root)),
            )
        )
    return decisions


def decision_from_mapping(
    mapping: dict[str, object], source: str, fallback_project: str
) -> Decision | None:
    status = canonical_status(mapping.get("status"))
    date = clean(mapping.get("date"))
    decision = clean(mapping.get("decision"))
    project = clean(mapping.get("project")) or fallback_project
    if status is None or not DATE_PATTERN.fullmatch(date) or not decision:
        return None
    return Decision(date, project, decision[:180], status, source)


def receipt_decisions(root: Path) -> list[Decision]:
    decisions: list[Decision] = []
    runs = root / "runs"
    if not runs.is_dir():
        return decisions
    for path in sorted(runs.rglob("*receipt*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        items = data.get("decisions", []) if isinstance(data, dict) else data
        if isinstance(data, dict) and not items:
            items = [data]
        if not isinstance(items, list):
            continue
        for index, item in enumerate(items, 1):
            if not isinstance(item, dict):
                continue
            source = f"{path.relative_to(root)}#item-{index}"
            decision = decision_from_mapping(item, source, path.parent.name)
            if decision:
                decisions.append(decision)
    for path in sorted(runs.rglob("*receipt*.md")):
        text = path.read_text(encoding="utf-8")
        fields: dict[str, object] = {}
        for key, aliases in {
            "date": ("Date", "日期"),
            "project": ("Project", "项目"),
            "decision": ("Decision", "决策"),
            "status": ("Status", "状态"),
        }.items():
            alias_pattern = "|".join(re.escape(alias) for alias in aliases)
            match = re.search(rf"^(?:{alias_pattern})\s*[:：]\s*(.+)$", text, re.MULTILINE | re.IGNORECASE)
            if match:
                fields[key] = match.group(1)
        decision = decision_from_mapping(
            fields, str(path.relative_to(root)), path.parent.name
        )
        if decision:
            decisions.append(decision)
    return decisions


def table_cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def project_index_decisions(root: Path) -> list[Decision]:
    decisions: list[Decision] = []
    directory = root / "context/projects"
    if not directory.is_dir():
        return decisions
    for path in sorted(directory.rglob("*.md")):
        lines = path.read_text(encoding="utf-8").splitlines()
        for index in range(len(lines) - 2):
            headers = [cell.lower() for cell in table_cells(lines[index])]
            required = {"date", "project", "decision", "status"}
            if not required.issubset(set(headers)):
                continue
            separator = table_cells(lines[index + 1])
            if len(separator) != len(headers) or not all(re.fullmatch(r":?-{3,}:?", cell) for cell in separator):
                continue
            row_number = index + 2
            while row_number < len(lines) and lines[row_number].lstrip().startswith("|"):
                cells = table_cells(lines[row_number])
                if len(cells) == len(headers):
                    mapping = dict(zip(headers, cells))
                    source = f"{path.relative_to(root)}#row-{row_number + 1}"
                    decision = decision_from_mapping(mapping, source, path.stem)
                    if decision:
                        decisions.append(decision)
                row_number += 1
    return decisions


def deduplicate(decisions: list[Decision]) -> list[Decision]:
    selected: dict[tuple[str, str], Decision] = {}
    for decision in decisions:
        key = (decision.project.casefold(), decision.decision.casefold())
        current = selected.get(key)
        if current is None or (decision.date, decision.source) > (current.date, current.source):
            selected[key] = decision
    return sorted(
        selected.values(),
        key=lambda item: (item.date, item.project.casefold(), item.decision.casefold(), item.source),
    )


def render(decisions: list[Decision]) -> str:
    lines = [
        "# Digital Me Decision Log",
        "",
        "本索引由 `scripts/build-digital-me-decision-log.py` 确定性生成，只保存最小决策元数据；完整内容与证据请沿 `Source` 回读。",
        "",
        "| Date | Project | Decision | Status | Source |",
        "| --- | --- | --- | --- | --- |",
    ]
    lines.extend(
        f"| {item.date} | {item.project} | {item.decision} | {item.status} | `{item.source}` |"
        for item in decisions
    )
    return "\n".join(lines) + "\n"


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        handle.write(content)
        temporary = Path(handle.name)
    temporary.replace(path)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the minimal Digital Me Decision Log")
    parser.add_argument(
        "root", nargs="?", type=Path, default=Path(__file__).resolve().parents[1]
    )
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    root = args.root.expanduser().resolve()
    if not root.is_dir():
        print(f"FAIL root_directory_missing path={root}")
        return 1
    decisions = deduplicate(
        proposal_decisions(root)
        + receipt_decisions(root)
        + project_index_decisions(root)
    )
    content = render(decisions)
    output = root / OUTPUT
    existing = output.read_text(encoding="utf-8") if output.is_file() else ""
    if args.check:
        if existing != content:
            print(f"FAIL decision_log_missing_or_stale file={output}")
            return 1
        print(f"PASS decision_log_current entries={len(decisions)} file={output}")
        return 0
    if existing != content:
        atomic_write(output, content)
        mode = "created" if not existing else "updated"
    else:
        mode = "unchanged"
    print(f"OK mode={mode} entries={len(decisions)} file={output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
