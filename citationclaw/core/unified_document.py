"""Format-independent scholarly text. Locators describe observed source nodes only."""
from dataclasses import asdict, dataclass, field, fields
import hashlib
from citationclaw.core.document_schema import now, stable_id, safe_url

PARSER_VERSION = "unified-v1.0"


@dataclass
class UnifiedDocument:
    document_id: str
    canonical_paper_id: str
    version_id: str
    title: str = ""
    authors: list = field(default_factory=list)
    source_provider: str = "unknown"
    source_type: str = "unknown"
    source_url: str | None = None
    retrieved_at: str | None = None
    content_hash: str | None = None
    parser_version: str = PARSER_VERSION
    parse_status: str = "parse_failed"
    completeness_status: str = "unknown"
    abstract: str | None = None
    sections: list = field(default_factory=list)
    paragraphs: list = field(default_factory=list)
    tables: list = field(default_factory=list)
    references: list = field(default_factory=list)
    citation_mentions: list = field(default_factory=list)
    raw_document_path: str | None = None
    identity_status: str = "not_checked"
    identity_evidence: list = field(default_factory=list)
    observed_ids: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    parser_metadata: dict = field(default_factory=dict)

    def __post_init__(self):
        self.source_url = safe_url(self.source_url)

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, value):
        if isinstance(value, cls):
            return value
        return cls(**{f.name: value[f.name] for f in fields(cls) if f.name in value})


def new_document(data, candidate, retrieved_at=None):
    digest = hashlib.sha256(data).hexdigest()
    return UnifiedDocument(stable_id("document", candidate.canonical_paper_id, candidate.version_id, digest, PARSER_VERSION),
        candidate.canonical_paper_id, candidate.version_id, source_provider=candidate.provider,
        source_type=candidate.source_type, source_url=safe_url(candidate.url), retrieved_at=retrieved_at, content_hash=digest)


def reference(reference_id, raw, **values):
    return {"reference_id": reference_id, "raw_reference": raw, "title": None, "authors": [],
            "year": None, "doi": None, "arxiv_id": None, "reference_label": None, **values}


def add_mention(doc, unit, reference_id, marker, locator, context_text=None):
    mention = {"mention_id": stable_id("mention", doc.document_id, locator, reference_id, marker),
        "paragraph_id": unit.get("paragraph_id"), "table_id": unit.get("table_id"),
        "reference_id": reference_id, "citation_marker": marker,
        "context_text": context_text if context_text is not None else unit["text"], "source_locator": locator}
    if mention not in doc.citation_mentions:
        doc.citation_mentions.append(mention)
        unit.setdefault("citation_mentions", []).append(mention["mention_id"])
    return mention
