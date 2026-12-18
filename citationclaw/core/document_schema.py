"""Identity and URL helpers shared by the structured full-text readers."""
from __future__ import annotations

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


_SECRET_KEYS = {"api_key", "apikey", "api-key", "x-api-key", "token", "access_token", "authorization", "password", "secret", "email", "mailto", "signature"}


def safe_url(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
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


