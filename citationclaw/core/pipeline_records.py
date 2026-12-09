"""JSONL records exchanged by metadata, PDF and scholar-assessment stages."""
from __future__ import annotations

import json
from pathlib import Path


def read_records(path: Path) -> list[dict]:
    records = [
        json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    seen = set()
    for record in records:
        if not isinstance(record, dict) or not all(
            key in record for key in (
                "relation_id", "paper", "metadata", "canonical_title",
                "self_citation", "api_authors_snapshot",
            )
        ):
            raise ValueError("Invalid Phase 2 intermediate record.")
        if record["relation_id"] in seen:
            raise ValueError("Duplicate citation relation in intermediate records.")
        seen.add(record["relation_id"])
    return records


def write_records(path: Path, records: list[dict]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as stream:
        for record in records:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
