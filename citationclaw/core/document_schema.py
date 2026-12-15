"""Stage 1 metadata contracts. No full-text acquisition or parsing."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import re
import unicodedata
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit


def now():
    return datetime.now(timezone.utc).isoformat()


def stable_id(namespace, *values):
    text = json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return namespace + ":" + hashlib.sha256(text.encode()).hexdigest()[:24]


def normalize_title(value):
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return " ".join(re.findall(r"[^\W_]+", text))


def normalize_doi(value):
    value = unquote(str(value or "").strip())
    value = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value, flags=re.I)
    return value.casefold() if re.fullmatch(r"10\.\d{4,9}/[^\s?#]+", value, re.I) else None


def parse_arxiv_id(value):
    text = str(value or "").strip()
    if text.startswith(("http://", "https://")):
        url = urlsplit(text)
        if url.hostname not in {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}:
            return None, None
        text = re.sub(r"^/(?:abs|pdf|html)/", "", url.path)
    text = re.sub(r"^arxiv:\s*", "", text, flags=re.I)
    text = re.sub(r"\.pdf$", "", text, flags=re.I)
    match = re.fullmatch(r"(\d{4}\.\d{4,5}|[a-z][a-z.\-]+/\d{7})(?:v([1-9]\d*))?", text, re.I)
    if not match:
        return None, None
    return match[1].casefold(), int(match[2]) if match[2] else None


def normalize_openalex(value):
    match = re.fullmatch(r"(?:(?:https?://openalex\.org/(?:works/)?|openalex:))?(W\d+)", str(value or "").strip(), re.I)
    return match[1].upper() if match else None


_SECRET_KEYS = {"api_key", "apikey", "api-key", "x-api-key", "token", "access_token", "authorization", "password", "secret", "email", "mailto", "signature"}


def safe_url(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        host = parsed.hostname
        if ":" in host:
            host = "[" + host + "]"
        if parsed.port:
            host += f":{parsed.port}"
        query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
                 if k.casefold() not in _SECRET_KEYS and not k.casefold().startswith(("x-amz-", "x-goog-"))]
        return urlunsplit((parsed.scheme, host, parsed.path, urlencode(query), ""))
    except ValueError:
        return None


def sanitize_metadata(value):
    if isinstance(value, dict):
        return {str(k): ("[REDACTED]" if str(k).casefold() in _SECRET_KEYS else sanitize_metadata(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize_metadata(v) for v in value]
    if isinstance(value, str) and value.startswith(("https://", "http://")):
        return safe_url(value)
    return value


@dataclass
class PaperVersion:
    version_id: str
    canonical_paper_id: str
    version_type: str = "unknown"
    provider: str = "unknown"
    version_label: str | None = None
    external_ids: dict = field(default_factory=dict)
    version_evidence: list = field(default_factory=list)
    content_equivalence: str = "not_verified"

    def __post_init__(self):
        if self.version_type not in {"preprint", "accepted_manuscript", "published", "revised", "unknown"}:
            raise ValueError("Invalid paper version type")

    def to_dict(self):
        return asdict(self)


@dataclass
class PaperIdentity:
    canonical_paper_id: str
    title: str
    normalized_title: str
    authors: list = field(default_factory=list)
    publication_year: int | None = None
    doi: str | None = None
    openalex_id: str | None = None
    semantic_scholar_id: str | None = None
    arxiv_id: str | None = None
    external_ids: dict = field(default_factory=dict)
    versions: list = field(default_factory=list)
    identity_status: str = "unresolved"
    identity_evidence: list = field(default_factory=list)

    def to_dict(self):
        return asdict(self)


@dataclass
class SourceCandidate:
    source_id: str
    canonical_paper_id: str
    version_id: str
    provider: str
    url: str
    source_type: str = "unknown"
    access_status: str = "untested"
    license: str | None = None
    identity_status: str = "unresolved"
    discovery_method: str = "metadata"
    discovered_at: str = field(default_factory=now)
    priority: int = 50
    last_error: dict | None = None
    discovery_evidence: list = field(default_factory=list)
    requires_api_key: bool = False
    fulltext_verified: bool = False

    def __post_init__(self):
        if self.source_type not in {"html", "tei_xml", "pdf", "landing_page", "unknown"}:
            raise ValueError("Invalid source type")
        if self.access_status not in {"untested", "available", "unavailable", "restricted", "temporarily_failed"}:
            raise ValueError("Invalid access status")
        if not safe_url(self.url):
            raise ValueError("A source URL must use HTTP(S)")
        self.url = safe_url(self.url)

    def to_dict(self):
        return asdict(self)
