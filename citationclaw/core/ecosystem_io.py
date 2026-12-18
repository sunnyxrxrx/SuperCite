"""Storage for the optional ecosystem survey, independent of the old Stage 4 report."""
import json
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from .document_schema import safe_url, _SECRET_KEYS

ENV = Environment(loader=FileSystemLoader(Path(__file__).resolve().parents[1] / "templates/impact"),
                  autoescape=select_autoescape(["html"]))


def read_jsonl(path):
    p = Path(path)
    return [json.loads(line) for line in p.read_bytes().splitlines() if line.strip()] if p.exists() else []


def save_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def read_json(path):
    return json.loads(path.read_bytes()) if path.is_file() else {}


def sanitize_metadata(value):
    if isinstance(value, dict):
        return {str(k): ("[REDACTED]" if str(k).casefold() in _SECRET_KEYS else sanitize_metadata(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize_metadata(v) for v in value]
    if isinstance(value, str) and value.startswith(("https://", "http://")):
        return safe_url(value)
    return value
