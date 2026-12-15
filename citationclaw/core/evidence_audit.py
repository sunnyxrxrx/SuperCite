"""Small audit helpers. No retrieval, model calls or cross-platform identity changes."""
import re
from urllib.parse import urlsplit, urlunsplit

EVIDENCE_FIELDS = (
    "target_paper_id", "citing_paper_id", "relation_id", "source_url",
    "document_version", "document_hash", "section", "paragraph_id", "page_number",
    "original_quote", "verification_status", "purpose", "sentiment",
    "include_in_positive_findings", "exclusion_reason",
    "document_id", "source_type", "version_id", "content_hash", "table_id",
    "citation_marker", "matched_reference", "source_locator", "attributable_to_target", "evidence_scope",
)


def public_url(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        url = urlsplit(value.strip())
        if url.scheme not in ("http", "https") or not url.hostname:
            return None
        host = url.hostname + (f":{url.port}" if url.port else "")
        return urlunsplit((url.scheme, host, url.path, "", ""))
    except ValueError:
        return None


def error_record(error, *secrets):
    message = str(error)
    for secret in secrets:
        if secret:
            message = message.replace(str(secret), "[REDACTED]")
    message = re.sub(r"https?://[^\s'\"<>]+", lambda m: public_url(m[0]) or "[URL]", message)
    message = re.sub(r"(?i)(bearer\s+)[\w.\-]+", r"\1[REDACTED]", message)
    message = re.sub(r"(?i)((?:api[_-]?key|token|password|secret)\s*[=:]\s*)[^\s,;]+", r"\1[REDACTED]", message)
    return {"type": type(error).__name__, "message": message[:2000],
            "http_status": getattr(error, "status_code", None) or getattr(getattr(error, "response", None), "status_code", None)}


def evidence_policy(item):
    """Observed neutral use is distinct from praise; comparison alone is not praise."""
    result = dict(item)
    status = result.get("verification_status") or "unknown"
    purpose, sentiment = result.get("purpose"), result.get("sentiment")
    if status != "verified":
        include, reason = False, "verification_incomplete"
    elif sentiment == "负面":
        include, reason = False, "negative_or_limitation"
    elif purpose in ("背景综述", "简要提及"):
        include, reason = False, "background_only"
    elif purpose == "实验比较":
        include, reason = False, "comparison_is_not_endorsement"
    elif purpose == "局限讨论":
        include, reason = False, "limitation_discussion"
    elif purpose in ("方法采用", "方法扩展", "资源复用", "评测协议") and sentiment in ("正面", "中性"):
        include, reason = True, None
    elif sentiment == "正面" and purpose == "论据支撑":
        include, reason = True, None
    else:
        include, reason = False, "insufficient_positive_or_use_evidence"
    if result.get("include_in_positive_findings") is False and result.get("exclusion_reason"):
        include, reason = False, result["exclusion_reason"]
    result.update(verification_status=status, include_in_positive_findings=include, exclusion_reason=reason)
    return result


def enrich_evidence(item, provenance=None, *, verified=False):
    result = dict(item)
    for key, value in (provenance or {}).items():
        if result.get(key) is None:
            result[key] = value
    if verified:
        result["verification_status"] = "verified"
    result.setdefault("original_quote", result.get("sentence") or result.get("description"))
    for field in EVIDENCE_FIELDS:
        result.setdefault(field, None)
    if type(result.get("page_number")) is not int or result["page_number"] < 1:
        result["page_number"] = None
    if result.get("document_id"):
        from citationclaw.core.document_schema import safe_url
        result["source_url"] = safe_url(result.get("source_url"))
    else:
        result["source_url"] = public_url(result.get("source_url"))
    return evidence_policy(result)
