"""Separate citation-relation identity from reusable document identity."""
from __future__ import annotations

import json
import re


def _text(value) -> str:
    value = str(value if value is not None else "").strip()
    return "" if value.lower() in ("nan", "none") else value


def openalex_work_id(value) -> str:
    value = _text(value)
    match = re.fullmatch(r"(?:(?:https://openalex\.org/(?:works/)?|openalex:))?(W[0-9]+)", value, re.I)
    return match[1].upper() if match else ""


def index_work_id(metadata: dict) -> str:
    oa_id = openalex_work_id(metadata.get("openalex_id"))
    s2_id = _text(metadata.get("s2_id"))
    if oa_id and (metadata.get("citation_index", metadata.get("source")) == "openalex" or not s2_id):
        return f"openalex:{oa_id}"
    return s2_id


def relation_key(record: dict) -> str:
    if _text(record.get("Citation_Relation_ID")):
        return _text(record["Citation_Relation_ID"])
    target = _text(record.get("Target_Paper_ID")) or _text(record.get("Citing_Paper"))
    citing = (
        _text(record.get("Citing_Paper_ID")) or _text(record.get("Paper_Link"))
        or _text(record.get("Paper_Title"))
    )
    return f"{target}::{citing}"


def document_key(paper: dict, metadata: dict | None = None) -> str:
    meta = metadata or paper.get("metadata") or {}
    return str(
        index_work_id(meta) or index_work_id(paper) or paper.get("Citing_Paper_ID")
        or meta.get("doi") or paper.get("doi") or paper.get("paper_link")
        or paper.get("Paper_Link") or paper.get("paper_title")
        or paper.get("Paper_Title") or paper.get("title") or ""
    ).strip().lower()


def document_groups(records) -> dict[str, list[int]]:
    groups = {}
    for index, (paper, metadata, _) in enumerate(records):
        groups.setdefault(document_key(paper, metadata), []).append(index)
    return groups


def merge_descriptions(frame, descriptions, *, key=relation_key):
    """Join citation output by relation (a single-target legacy caller may supply a title key)."""
    lookup = {key(row): row for row in descriptions}
    frame = frame.copy()
    matched = [lookup.get(key(row), {}) for row in frame.to_dict("records")]
    frame["Citing_Description"] = [
        row.get("Citing_Description", "") for row in matched
    ]
    if any("citing_desc_source" in row for row in descriptions):
        frame["citing_desc_source"] = [row.get("citing_desc_source", "") for row in matched]
    if any("Citation_Descriptions" in row for row in descriptions):
        paragraphs = [row.get("Citation_Descriptions") or [] for row in matched]
        frame["Citation_Descriptions"] = [json.dumps(items, ensure_ascii=False) for items in paragraphs]
        frame["Citation_Paragraph_Count"] = [len(items) for items in paragraphs]
    return frame
