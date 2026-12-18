"""PDF citation context parser using PyMuPDF (fitz).

Extracts paragraphs containing citations to the target paper.
Supports both [N] and (Author, Year) citation formats.
Tags each paragraph with its section before searching.
"""
import re
from bisect import bisect_right
from difflib import SequenceMatcher
import unicodedata
from pathlib import Path
from typing import List

try:
    import pymupdf as fitz
except ImportError:
    fitz = None

SECTION_PATTERNS = [
    (r'(?:^|\n)\s*\d*\.?\s*(Abstract)', "Abstract"),
    (r'(?:^|\n)\s*\d*\.?\s*(Introduction)', "Introduction"),
    (r'(?:^|\n)\s*\d*\.?\s*(Related\s+Work)', "Related Work"),
    (r'(?:^|\n)\s*\d*\.?\s*(Background)', "Background"),
    (r'(?:^|\n)\s*\d*\.?\s*(Preliminar(?:y|ies))', "Preliminaries"),
    (r'(?:^|\n)\s*\d*\.?\s*(Method(?:ology|s)?)', "Method"),
    (r'(?:^|\n)\s*\d*\.?\s*(Approach)', "Method"),
    (r'(?:^|\n)\s*\d*\.?\s*((?:Proposed\s+)?(?:Framework|Model|System))', "Method"),
    (r'(?:^|\n)\s*\d*\.?\s*(Experiment(?:s|al)?(?:\s+(?:Setup|Results))?)', "Experiments"),
    (r'(?:^|\n)\s*\d*\.?\s*((?:Evaluation|Analysis))', "Experiments"),
    (r'(?:^|\n)\s*\d*\.?\s*(Results?\s*(?:and\s+)?(?:Discussion)?)', "Results"),
    (r'(?:^|\n)\s*\d*\.?\s*(Discussion)', "Discussion"),
    (r'(?:^|\n)\s*\d*\.?\s*(Conclusion(?:s)?)', "Conclusion"),
    (r'(?:^|\n)\s*\d*\.?\s*(Acknowledg(?:e?ment|ment)s?)', "Acknowledgements"),
    (r'(?:^|\n)\s*\d*\.?\s*(References|Bibliography|REFERENCES)', "References"),
]


def _extract_first_author_surname(authors: List[dict]) -> str:
    """Extract surname of the first author for citation matching."""
    if not authors:
        return ""
    name = authors[0].get("name", "") if isinstance(authors[0], dict) else str(authors[0])
    name = name.strip()
    if not name:
        return ""
    # Chinese name: first char is surname
    if any('\u4e00' <= c <= '\u9fff' for c in name):
        return name[0]
    # Western name: last word is surname
    if "," in name:
        return name.split(",")[0].strip()
    parts = name.split()
    return parts[-1] if parts else ""


def has_numbered_citation(text: str, number: int) -> bool:
    """Match a single citation, a list, or a range without matching digit substrings."""
    for group in re.finditer(r"\[([\d,\s;\-\u2013\u2014]+)\]|\(([\d,\s;\-\u2013\u2014]+)\)", text):
        for lo, hi in re.findall(r"(\d+)(?:\s*[-\u2013\u2014]\s*(\d+))?", group[1] or group[2]):
            if int(lo) <= number <= int(hi or lo):
                return True
    return False



_HEADER = re.compile(r"(?im)^[ \t#]*(?:\d+[. \t]*)?(?:references|bibliography)[ \t]*$")
_APPENDIX = re.compile(
    r"(?m)^[ #\t]*(?:(?i:appendix|appendices|supplementary (?:material|information))\b[^\n]{0,80}"
    r"|[A-Z]\.?(?:[ \t]+|\n)[A-Z][A-Z \-]{5,80})[ \t]*$"
)
_NUMBER = re.compile(r"(?m)^[ \t]*(?:\[(\d{1,3})\]|\((\d{1,3})\)|(\d{1,3})\.)[ \t]*(?=\n|[A-ZÀ-Ž])")
_YEAR = re.compile(r"\b(?:19|20)\d{2}[a-z]?\b")
_GROUP = re.compile(r"\[[\d,;\s–—-]+\]|\([\d,;\s–—-]+\)")
_BREAK = re.compile(r'(?<=[.!?])\s+(?=[A-Z0-9“"(])|\n\s*\n')
_ABBREV = re.compile(r"(?:\b[A-Z]|\bet al|\bFig|\bEq|\be\.g|\bi\.e|\bDr|\bvs)\.$", re.I)


def clean(text):
    text = unicodedata.normalize("NFKC", text).replace("\u00ad", "")
    return " ".join(re.sub(r"(?<=\w)[‐‑-]\s*\n\s*(?=\w)", "", text).split())


def compact(text):
    return re.sub(r"[\W_]+", "", clean(text).casefold())


def bibliography(text):
    """Prefer a heading followed by bibliographic entries over a table column."""
    headings = list(_HEADER.finditer(text))
    if not headings:
        # Numbered lists occasionally have no heading in extracted text.
        starts = list(_NUMBER.finditer(text))
        if len(starts) >= 3 and starts[0].start() > len(text) * .35:
            return starts[0].start(), len(text)
        return len(text), len(text)

    def score(h):
        sample = _HEADER.split(text[h.end():h.end()+1800], maxsplit=1)[0]
        return (min(4, len(_YEAR.findall(sample))) + min(4, len(_NUMBER.findall(sample))),
                h.start())
    header = max(headings, key=score)
    tail = _APPENDIX.search(text, header.end())
    return header.start(), tail.start() if tail else len(text)


def number_entries(refs):
    refs = _HEADER.sub("", refs, count=1)
    markers = list(_NUMBER.finditer(refs))
    if not markers or markers[0].start() > 400:
        return
    style = markers[0].lastindex
    markers = [m for m in markers if m.lastindex == style]
    # Bare page numbers like "568. IEEE." require neighbouring list evidence.
    markers = [m for m in markers if not m[3] or any(
        n[3] and abs(int(n[3])-int(m[3])) == 1 for n in markers if n is not m)]
    for i, m in enumerate(markers):
        end = markers[i+1].start() if i+1 < len(markers) else len(refs)
        yield int(m[1] or m[2] or m[3]), clean(refs[m.start():end])


def identifier_match(entry, identifiers):
    ids = re.findall(r"(?i)\b10\.\d{4,9}/[^\s]+|(?:arxiv[:/]\s*|abs/)\d{4}\.\d{4,5}", entry)
    normalize = lambda v: re.sub(r"^.*?(?:doi\.org/|arxiv[:/]\s*|abs/)", "", v.casefold()).rstrip(".,;)")
    found = {normalize(v) for v in ids}
    wanted = {normalize(v) for v in identifiers if v}
    if found & wanted:
        return 1
    if any(a.startswith("10.") == b.startswith("10.") for a in found for b in wanted):
        return -1
    return 0


def author_entries(refs, surname, title):
    """Anchor an unnumbered entry on its title, then recover its local year."""
    flat = clean(refs)
    words = re.findall(r"[^\W_]+", clean(title))
    if not words or not surname:
        return
    pattern = r"\b" + r"[\W_]*".join(re.escape(c) for w in words for c in w) + r"\b"
    for match in re.finditer(pattern, flat, re.I):
        left = flat[max(0, match.start()-1200):match.start()]
        right = flat[match.end():match.end()+250]
        people = list(re.finditer(rf"\b{re.escape(surname)}\b", left, re.I))
        if not people:
            continue
        start = people[-1].start()
        years = _YEAR.findall(left[start:])
        year = years[-1] if years else next(iter(_YEAR.findall(re.sub(r"\d{4}\.\d{4,5}", "", right))), "")
        if year:
            yield f"{surname}, {year}", left[max(0,start-22):]+match[0]+right[:110]


def reference_candidates(refs, title, surname, year, identifiers):
    wanted = compact(title)
    title_pattern = r"\b" + r"[\W_]*".join(re.escape(c) for c in wanted) + r"\b"
    entries = list(number_entries(refs))
    hits = []
    for number, entry in entries:
        identity = identifier_match(entry, identifiers)
        if identity < 0:
            continue
        exact = re.search(title_pattern, entry, re.I)
        if identity or exact:
            hits.append((3 if identity else 2, f"[{number}]", entry))
        elif surname and re.search(rf"\b{re.escape(surname)}\b", entry, re.I) and (
                not year or str(year) in entry):
            words = set(re.findall(r"\w{4,}", clean(title).lower()))
            overlap = len(words & set(re.findall(r"\w{4,}", entry.lower())))
            if overlap >= max(2, len(words)*.55):
                hits.append((1, f"[{number}]", entry))
    if not entries:
        for key, entry in author_entries(refs, surname, title):
            identity = identifier_match(entry, identifiers)
            if identity >= 0:
                hits.append((3 if identity else 2, key, entry))
        if not hits and identifiers and surname:
            for block in re.split(r"\n\s*\n", refs):
                entry = clean(block)
                years = set(_YEAR.findall(entry))
                if (len(years) == 1 and len(entry) <= 1200 and identifier_match(entry, identifiers) == 1
                        and re.search(rf"\b{re.escape(surname)}\b", entry, re.I)):
                    hits.append((3, f"{surname}, {next(iter(years))}", entry))
    if not hits and not entries and surname and year:
        for line in re.split(r"\n\s*\n", refs):
            entry = clean(line)
            if (re.search(rf"\b{re.escape(surname)}\b", entry, re.I) and str(year) in entry
                    and identifier_match(entry, identifiers) >= 0
                    and len(entry) < 1200 and SequenceMatcher(None, compact(entry), wanted).ratio() >= .4):
                hits.append((1, f"{surname}, {year}", entry))
    if not hits:
        return []
    best = max(h[0] for h in hits)
    hits = [h for h in hits if h[0] == best]
    confirmed = best >= 2 and len(hits) == 1
    if confirmed and entries:
        number = int(hits[0][1][1:-1])
        confirmed = sum(n == number for n, _ in entries) == 1
    if not entries and confirmed:
        key = hits[0][1]
        suffix = key.rsplit(", ", 1)[1]
        starts = re.findall(rf"(?m)^(?:[\w.-]+ +|(?={re.escape(surname)}, [A-Z]\.)){re.escape(surname)}\b[^\n]{{0,160}}?\b{suffix}\b", refs)
        if len(starts) > 1:
            confirmed = False
    return [dict(section="References", text=entry, source="pdf", citation_key=key,
                 reference_match="confirmed" if confirmed else "ambiguous",
                 match_type="matched_reference" if confirmed else "ref_entry")
            for _, key, entry in hits[:3]]


def citation_matches(text, key, entry):
    if key.startswith("["):
        bracket = "(" if entry.startswith("(") else "["
        # IEEE citations may express a single range as [3]–[9].
        for match in re.finditer(r"\[(\d+)\]\s*[-–—]\s*\[(\d+)\]", text):
            if bracket == "[" and int(match[1]) < int(key[1:-1]) < int(match[2]):
                yield match
        for match in _GROUP.finditer(text):
            if match[0][0] != bracket:
                continue
            if has_numbered_citation(match[0], int(key[1:-1])):
                yield match
    else:
        name, year = key.rsplit(", ", 1)
        yield from re.finditer(rf"\b{re.escape(name)}\b(?:\s+et\s+al\.?|\s+(?:and|&)\s+\w+)?"
                               rf"\s*[,(\[]?\s*{year}\b", text, re.I)


def sentence_spans(text):
    start = 0
    for split in _BREAK.finditer(text):
        if _ABBREV.search(text[max(start,split.start()-12):split.start()]):
            continue
        yield start, split.start()
        start = split.end()
    if start < len(text):
        yield start, len(text)


class PDFCitationParser:
    def __init__(self):
        self.documents = {}

    def document(self, path):
        path = Path(path)
        if path not in self.documents:
            with fitz.open(path) as doc:
                text = "\n\f\n".join(page.get_text().replace("\f", " ") for page in doc)
            self.documents[path] = (text, bibliography(text))
        return self.documents[path]

    def extract_citation_contexts(self, pdf_path, target_title, target_authors, target_year=None,
                                  context_window=2, identifiers=()):
        if not fitz or not pdf_path or not Path(pdf_path).exists():
            return []
        text, bounds = self.document(pdf_path)
        return self.extract_from_text(text, target_title, target_authors, target_year,
                                      context_window, identifiers, bounds)

    def _find_reference_id(self, ref_text, target_title, target_authors):
        refs = reference_candidates(ref_text, target_title, _extract_first_author_surname(target_authors), None, ())
        if refs and refs[0]["match_type"] == "matched_reference":
            key = refs[0]["citation_key"]
            if key.startswith("["):
                return key
        return None

    def extract_from_text(self, full_text, target_title, target_authors, target_year=None,
                          context_window=2, identifiers=(), bounds=None):
        if not full_text or not compact(target_title):
            return []
        left, right = bounds or bibliography(full_text)
        surname = _extract_first_author_surname(target_authors)
        refs = reference_candidates(full_text[left:right], target_title, surname, target_year, identifiers)
        if not refs:
            return []
        context_window = max(1, context_window)
        pages = [m.start() for m in re.finditer("\f", full_text)]
        results = list(refs)
        for base, text in [(0, full_text[:left]), (right, full_text[right:])]:
            if not text.strip():
                continue
            spans = list(sentence_spans(text))
            starts = [lo for lo, hi in spans]
            sections = [(m.start(), label) for pattern, label in SECTION_PATTERNS if label != "References"
                        for m in re.finditer(pattern, text, re.I)]
            sections.sort()
            seen = set()
            for ref in refs:
                key = ref["citation_key"]
                for marker in citation_matches(text, key, ref["text"]):
                    i = bisect_right(starts, marker.start()) - 1
                    if i < 0:
                        continue

                    lo, hi = spans[i]
                    before = text[starts[max(0,i-3)]:lo]
                    after = text[hi:spans[min(len(spans)-1,i+3)][1]]
                    # Tables and math often have no sentence terminators.
                    table = False
                    if hi-lo > 450 and "\n" in text[lo:hi]:
                        near = text[max(lo,marker.start()-200):min(hi,marker.end()+200)]
                        table = len(re.findall(r"\d+\.\d+", near)) >= 3 or (hi-lo > 1100 and near.count("\n") > 10)
                        if table:
                            lo = max(lo, text.rfind("\n", lo, marker.start()) + 1)
                            end = text.find("\n", marker.end(), hi)
                            hi = end if end > 0 else hi
                            if hi-lo < 25:
                                lo = max(0, text.rfind("\n", 0, max(0,lo-1))+1)
                                end = text.find("\n", hi+1)
                                if end > 0:
                                    hi = end
                            before = text[max(0,lo-380):lo]
                            after = text[hi:hi+380]
                    if (lo, ref["text"]) in seen:
                        continue
                    seen.add((lo, ref["text"]))
                    raw = text[lo:hi].rstrip()
                    sentence = clean(raw)
                    if not sentence:
                        continue
                    budget = 1200 if context_window >= 2 else 800
                    remaining = max(0, (budget - len(sentence)) // 2)
                    expanded = max(0, (2000 - len(sentence)) // 2)
                    prev = clean(text[starts[max(0,i-context_window)]:lo])
                    following = clean(text[hi:spans[min(len(spans)-1,i+context_window)][1]])
                    if table:
                        prev, following = clean(before), clean(after)
                    section = next((name for pos,name in reversed(sections) if pos <= marker.start()), "Body")
                    if base:
                        section = "Appendix"
                    eid = f"E{len(results)-len(refs)+1:03d}"
                    header = ""
                    if table:
                        titles = list(re.finditer(r"(?im)^\s*table\s+[\dIVX]+\b[^\n]*", text[max(0, lo-1800):lo]))
                        if titles:
                            header = clean(titles[-1][0])[:160]
                    results.append(dict(
                        section=section, source="pdf", match_type="direct", evidence_id=eid,
                        paragraph_id=eid, sentence=sentence, raw_sentence=raw, citation_key=key,
                        ref_entry=ref["text"], reference_match=ref["reference_match"],
                        match_method="numbered" if key.startswith("[") else "author_year",
                        page=bisect_right(pages, base+marker.start())+1 if bounds else None,
                        evidence_type="table" if table else "sentence", table_caption=header,
                        offset=base+lo, marker_offset=base+marker.start(),
                        text=clean(" ".join([header, prev[-remaining:] if remaining else "", sentence, following[:remaining]])),
                        expanded_text=clean(" ".join([header, clean(before)[-expanded:] if expanded else "",
                                                      sentence, clean(after)[:expanded]])),
                        context_expanded=False,
                    ))
        return results

    def _detect_section(self, text: str) -> str:
        """Legacy method — detect section from text content (fallback)."""
        for pattern, section_name in SECTION_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                return section_name
        return "Unknown"
