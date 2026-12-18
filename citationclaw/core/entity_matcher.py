"""Local mention detection for one target profile and its citing works."""
import re
import unicodedata

_DASHES = str.maketrans({c: "-" for c in "‐‑‒–—−"})
_SPLIT = re.compile(r"[\s-]+|(?<=[a-z])(?=[A-Z])")
_SUFFIX = r"(?P<variant>\+\+|-(?:xl|xxl|large|small|base|mini|pro)|-?v\d+(?:\.\d+)*)?"
_SENTENCE = re.compile(r"(?<=[.!?])\s+|(?<=[。！？])|\n+")
_TYPE_CUES = {
    "benchmark": r"benchmarks?",
    "dataset": r"data\s*sets?|corpus|corpora",
    "model": r"models?|encoders?|decoders?",
    "method": r"methods?|algorithms?",
    "framework": r"frameworks?",
}


def _normalize(text):
    return unicodedata.normalize("NFKC", text).translate(_DASHES)


def _search_text(text):
    """Map normalized positions back to the original, even for expanded ligatures."""
    normalized = _normalize(text).casefold()
    if text.isascii():
        return normalized, range(len(text))
    chunks = []
    offsets = []
    for m in re.finditer(r".[\u0300-\u036f]*", text, re.S):
        chunk = _normalize(m[0]).casefold()
        chunks.append(chunk)
        offsets.extend([(m.start(), m.end())] * len(chunk))
    return "".join(chunks), offsets


def _context(text, start, end):
    left = 0
    for boundary in _SENTENCE.finditer(text):
        if boundary.end() <= start:
            left = boundary.end()
        elif boundary.start() >= end:
            return text[left:boundary.start()].strip()
    return text[left:].strip()


class EntityMatcher:
    """Compile once per target. A mention is a retrieval signal, not proof of use."""

    def __init__(self, profile, target_title=""):
        self.rules = {}
        self.short_cues = {}
        target_title = _normalize(target_title or "")
        for item in profile.get("contributions", []):
            name = (item.get("name") or "").strip()
            parts = [p for p in _SPLIT.split(_normalize(name)) if p]
            compact = "".join(parts)
            if not any(c.isalnum() for c in compact):
                continue
            key = compact.casefold()
            if key in self.rules:
                continue
            body = r"[\s-]*".join(re.escape(p.casefold()) for p in parts)
            pattern = re.compile(r"(?<!\w)" + body + _SUFFIX + r"(?![\w+])")
            ambiguous = compact.isascii() and compact.isalpha() and len(compact) <= 4
            # A short name needs independent evidence on both sides of the citation.
            cue = _TYPE_CUES.get(item["type"])
            if (cue and re.fullmatch(r"[A-Z]{3,4}", name)
                    and re.search(rf"(?<![\w-]){name}(?![\w-])", target_title)):
                self.short_cues[key] = re.compile(rf"\b(?:{cue})\b", re.I)
            self.rules[key] = (name, item["type"], ambiguous, pattern)

    def match(self, title="", abstract="", citation_contexts=()):
        """Return one record per entity, preserving distinct mentions in source order."""
        hits = {}
        if not self.rules:
            return []
        fields = [("title", title), ("abstract", abstract)]
        if isinstance(citation_contexts, str):
            citation_contexts = [citation_contexts]
        fields.extend(("citation_contexts", s) for s in citation_contexts or ())
        for field, text in fields:
            if not text:
                continue
            normalized, offsets = _search_text(text)
            for key, (name, kind, ambiguous, pattern) in self.rules.items():
                for m in pattern.finditer(normalized):
                    start, end = m.span()
                    if not isinstance(offsets, range):
                        start, end = offsets[start][0], offsets[end-1][1]
                    raw = text[start:end]
                    if m["variant"]:
                        mode = "possible_variant"
                    else:
                        mode = "exact" if raw == name else "normalized"
                    mention = {
                        "field": field, "match_type": mode, "matched_text": raw,
                        "context": text if field == "title" else _context(text, start, end),
                    }
                    hit = hits.setdefault(key, {
                        "name": name, "type": kind, "ambiguous": ambiguous, "mentions": [],
                    })
                    if ambiguous:
                        cue = self.short_cues.get(key)
                        standalone = (raw == name and _normalize(text[max(0, start-1):start]) != "-"
                                      and _normalize(text[end:end+1]) not in ("-", "+"))
                        if cue and standalone and cue.search(mention["context"]):
                            mention["evidence"] = "target_title_and_type_context"
                            hit["ambiguous"] = False
                    if mention not in hit["mentions"]:
                        hit["mentions"].append(mention)
        return list(hits.values())
