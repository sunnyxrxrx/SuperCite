"""Shared local registry build utilities."""
import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "resources/registry"
CACHE = ROOT / "data/cache/registry"


def save(name, rows, **details):
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf8")) if path.exists() else {}
    manifest[name] = dict(count=len(rows), **details)
    for file, text in [
        (OUT / (name + ".jsonl"), "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)),
        (path, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"),
    ]:
        tmp = file.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf8")
        tmp.replace(file)
    print(name, len(rows))


def date_of(path):
    return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).date().isoformat()
