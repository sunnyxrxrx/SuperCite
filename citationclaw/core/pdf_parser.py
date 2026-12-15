"""PDF citation context parser using PyMuPDF (fitz).

Extracts paragraphs containing citations to the target paper.
Supports both [N] and (Author, Year) citation formats.
Tags each paragraph with its section before searching.
"""
import re
import unicodedata
from pathlib import Path
from typing import Optional, List, Tuple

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
    parts = name.split()
    return parts[-1] if parts else ""


def has_numbered_citation(text: str, number: int) -> bool:
    """Match a single citation, a list, or a range without matching digit substrings."""
    for group in re.finditer(r"\[([\d,\s;\-\u2013\u2014]+)\]|\(([\d,\s;\-\u2013\u2014]+)\)", text):
        for lo, hi in re.findall(r"(\d+)(?:\s*[-\u2013\u2014]\s*(\d+))?", group[1] or group[2]):
            if int(lo) <= number <= int(hi or lo):
                return True
    return False


def author_year_pattern(surname, year):
    return (rf"\b{re.escape(surname.casefold())}\b"
            rf"(?:\s+et\s+al\.?|\s+(?:and|&)\s+\w+)?"
            rf"\s*[,([]?\s*{re.escape(str(year))}(?![a-z0-9])")


class PDFCitationParser:
    """Parse PDF and find paragraphs citing the target paper.

    Improvements over v1:
    - Supports both [N] and (Author, Year) citation formats
    - Section tagging upfront (not after-the-fact detection)
    - Context window: includes surrounding paragraphs for fuller context
    - Better paragraph splitting (handles PyMuPDF line break artifacts)
    """

    def extract_citation_contexts(
        self,
        pdf_path: Path,
        target_title: str,
        target_authors: List[dict],
        target_year: Optional[int] = None,
        context_window: int = 1,
    ) -> List[dict]:
        """Parse PDF and find paragraphs citing the target paper.

        Args:
            pdf_path: Path to PDF file
            target_title: Title of the target (cited) paper
            target_authors: Authors of the target paper [{name, affiliation}]
            target_year: Publication year of the target paper
            context_window: Number of surrounding paragraphs to include (default 1)

        Returns: [{section, text, source, match_type}]
        """
        if fitz is None:
            return []
        if not pdf_path or not pdf_path.exists():
            return []

        # Suppress MuPDF C-level stderr noise (zlib errors from corrupted PDFs)
        import os, sys
        stderr_fd = sys.stderr.fileno()
        old_stderr = os.dup(stderr_fd)
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, stderr_fd)
        try:
            doc = fitz.open(str(pdf_path))
            pages = [page.get_text() for page in doc]
            full_text = "\n".join(pages)
            doc.close()
        finally:
            os.dup2(old_stderr, stderr_fd)
            os.close(old_stderr)
            os.close(devnull)

        contexts = self.extract_from_text(
            full_text, target_title, target_authors, target_year, context_window
        )
        for context in contexts:
            context["page_number"] = self.quote_page(context["text"], pages)
        return contexts

    @staticmethod
    def quote_page(quote, pages):
        def normalize(value):
            value = unicodedata.normalize("NFKC", value)
            value = re.sub(r"(?<=\w)[-\u2010\u2011]\s*(?=\w)", "", value)
            return " ".join(value.split()).casefold()
        key = normalize(quote or "")
        matches = [i + 1 for i, text in enumerate(pages) if key and key in normalize(text)]
        return matches[0] if len(matches) == 1 else None

    def extract_from_text(
        self,
        full_text: str,
        target_title: str,
        target_authors: List[dict],
        target_year: Optional[int] = None,
        context_window: int = 1,
    ) -> List[dict]:
        """Extract citation contexts from pre-parsed text (MinerU or PyMuPDF).

        This is the core method — can be called with text from any source.
        """
        if not full_text or not target_title:
            return []

        first_surname = _extract_first_author_surname(target_authors)

        # Step 1: Split body from references
        body_text, ref_text = self._split_references(full_text)
        references = self._reference_contexts(ref_text, target_title, first_surname)

        # Step 2: Find reference ID [N] in references section
        ref_id = self._find_reference_id(ref_text, target_title, target_authors)

        # Step 2b: Find (Author, Year[a/b]) citation key for author-year format papers
        author_year_key = self._find_author_year_key(
            ref_text, target_title, target_authors, target_year
        )

        # Step 3: Build section-tagged paragraphs from body
        tagged_paras = self._tag_paragraphs_with_sections(body_text)

        # Step 4: Find all paragraphs containing citations to target
        hit_indices = self._find_citing_paragraphs(
            tagged_paras, ref_id, target_title, first_surname, target_year,
            author_year_key=author_year_key, allow_year_fallback=not bool(ref_text),
        )

        if not hit_indices:
            # Step 4b: Fallback — collect candidate paragraphs for LLM-based extraction
            # When rule-based matching fails (e.g., author-year format without known year,
            # unusual citation style, or title with special characters), provide the LLM
            # with the reference entry + any paragraphs mentioning author surnames
            return self._build_llm_fallback(
                tagged_paras, references, target_title, target_authors, first_surname
            )

        # Step 5: Expand context window and deduplicate
        expanded = set()
        for idx in hit_indices:
            for offset in range(-context_window, context_window + 1):
                neighbor = idx + offset
                if 0 <= neighbor < len(tagged_paras):
                    expanded.add(neighbor)

        # Build results in order
        results = []
        for idx in sorted(expanded):
            section, text = tagged_paras[idx]
            match_type = "direct" if idx in hit_indices else "context"
            results.append({
                "section": section,
                "text": text.strip(),
                "source": "pdf",
                "match_type": match_type,
            })

        return references + results

    def _split_references(self, text: str) -> Tuple[str, str]:
        """Split full text into body and references section."""
        match = re.search(
            r'(?:^|\n)\s*(?:\d+[\.\s]*)?(?:References|Bibliography|REFERENCES)\s*\n',
            text, re.MULTILINE
        )
        if match:
            return text[:match.start()], text[match.start():]
        return text, ""

    @staticmethod
    def _merge_ref_entries(ref_text: str) -> List[Tuple[Optional[str], str]]:
        """Merge multi-line reference entries into single strings.

        Returns: [(ref_id_or_None, full_entry_text), ...]
        e.g., [("[1]", "Smith J. et al. Title of paper..."), ("[2]", "...")]
        or [("1", "Smith J. et al. ..."), ...] for "1." format
        """
        if not ref_text:
            return []

        # Some text layers merge numbered references into one physical line.
        ref_text = re.sub(r"(?<=[.;])\s+(?=\[\d+\]\s+[A-Z])", "\n", ref_text)
        lines = ref_text.split('\n')
        entries: List[Tuple[Optional[str], str]] = []
        current_id: Optional[str] = None
        current_lines: List[str] = []

        # Skip "References" / "Bibliography" header line
        header_pat = re.compile(r'^\s*(?:\d+[\.\s]*)?(?:References|Bibliography|REFERENCES)\s*$', re.IGNORECASE)
        lines = [l for l in lines if not header_pat.match(l.strip())]

        # Detect reference entry boundary patterns
        # Pattern 1: [N] — e.g., "[1] Smith, J. ..."
        # Pattern 2: N. — e.g., "1. Smith, J. ..."
        # Pattern 3: (N) — e.g., "(1) Smith, J. ..."
        bracket_pat = re.compile(r'^\s*\[(\d+)\]')
        dot_pat = re.compile(r'^\s*(\d+)\.\s+[A-Z]')
        paren_pat = re.compile(r'^\s*\((\d+)\)')

        def _flush():
            if current_lines:
                text = ' '.join(l.strip() for l in current_lines if l.strip())
                if text:
                    entries.append((current_id, text))

        # First pass: try to detect numbered format
        has_numbered = False
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            if bracket_pat.match(stripped) or dot_pat.match(stripped) or paren_pat.match(stripped):
                has_numbered = True
                break

        if has_numbered:
            # Parse numbered entries (may span multiple lines)
            for line in lines:
                stripped = line.strip()
                if not stripped:
                    continue

                new_id = None
                m = bracket_pat.match(stripped)
                if m:
                    new_id = f"[{m.group(1)}]"
                else:
                    m = dot_pat.match(stripped)
                    if m:
                        new_id = m.group(1)
                    else:
                        m = paren_pat.match(stripped)
                        if m:
                            new_id = m.group(1)

                if new_id is not None:
                    _flush()
                    current_id = new_id
                    current_lines = [stripped]
                else:
                    current_lines.append(stripped)

            _flush()
        else:
            # Fallback: blank-line separated entries (author-year format)
            for line in lines:
                stripped = line.strip()
                if not stripped:
                    if current_lines:
                        text = ' '.join(current_lines)
                        entries.append((None, text))
                        current_lines = []
                else:
                    current_lines.append(stripped)
            if current_lines:
                entries.append((None, ' '.join(current_lines)))

        return entries

    @staticmethod
    def _title_spans(text, title):
        # Map normalized alphanumerics back to actual text spans. This tolerates
        # punctuation, ligatures and line-broken hyphens without a partial-title guess.
        chars, offsets = [], []
        for index, char in enumerate(text):
            for normalized in unicodedata.normalize("NFKC", char).casefold():
                if normalized.isalnum():
                    chars.append(normalized)
                    offsets.append(index)
        needle = "".join(c for c in unicodedata.normalize("NFKC", title).casefold() if c.isalnum())
        if not needle:
            return []
        spans = [(offsets[m.start()], offsets[m.end() - 1] + 1)
                 for m in re.finditer(re.escape(needle), "".join(chars))]
        return [(start, end) for start, end in spans
                if (start == 0 or not text[start - 1].isalnum())
                and (end == len(text) or not text[end].isalnum())]

    def _matching_references(self, ref_text, title):
        return [(key, text, start, end) for key, text in self._merge_ref_entries(ref_text)
                for start, end in self._title_spans(text, title)]

    @staticmethod
    def _reference_year(text, start, end):
        # Prefer an author-date immediately before the title; otherwise read the
        # year printed after this title, never the first year in a merged block.
        before = re.search(r"\b((?:19|20)\d{2}[a-z]?)\s*[.,:(]*\s*$", text[:start], re.I)
        after = re.search(r"\b(?:19|20)\d{2}[a-z]?\b", text[end:end + 180], re.I)
        return before[1].lower() if before else (after[0].lower() if after else None)

    def _find_reference_id(self, ref_text, target_title, target_authors):
        matches = self._matching_references(ref_text, target_title)
        ids = {key.strip("[]") for key, *_ in matches if key}
        # Duplicate title entries or duplicate numbering are ambiguous.
        if len(matches) == 1 and len(ids) == 1:
            number = next(iter(ids))
            if sum(bool(key) and key.strip("[]") == number for key, _ in self._merge_ref_entries(ref_text)) == 1:
                return f"[{number}]"
        return None

    def _tag_paragraphs_with_sections(self, body_text: str) -> List[Tuple[str, str]]:
        """Split body text into paragraphs, each tagged with its section name.

        Returns: [(section_name, paragraph_text), ...]
        """
        # Section header keywords for quick detection
        SECTION_KEYWORDS = [
            ("abstract", "Abstract"),
            ("introduction", "Introduction"),
            ("related work", "Related Work"),
            ("background", "Background"),
            ("preliminar", "Preliminaries"),
            ("methodology", "Method"), ("methods", "Method"), ("method", "Method"),
            ("approach", "Method"),
            ("framework", "Method"), ("model", "Method"),
            ("experiment", "Experiments"), ("evaluation", "Experiments"),
            ("result", "Results"),
            ("discussion", "Discussion"),
            ("conclusion", "Conclusion"),
            ("acknowledg", "Acknowledgements"),
            ("references", "References"), ("bibliography", "References"),
        ]

        def _detect_section_header(text: str) -> Optional[str]:
            """Check if text is a section header. Returns section name or None."""
            # Strip Markdown heading prefix (# ## ###) and numbering (1. 2.1 etc.)
            clean = re.sub(r'^#{1,4}\s*', '', text).strip()
            clean = re.sub(r'^\s*\d+[\.\d]*\.?\s*', '', clean).strip().lower()
            if len(clean) > 40:  # Too long to be a header
                return None
            for keyword, section in SECTION_KEYWORDS:
                if clean.startswith(keyword):
                    return section
            return None

        # Merge lines into paragraphs
        lines = body_text.split('\n')
        merged_lines = []
        current = []

        for line in lines:
            stripped = line.strip()
            if not stripped:
                if current:
                    merged_lines.append(' '.join(current))
                    current = []
                continue
            # Check if this line is a section header → always start new paragraph
            # Also detect Markdown headers (# Section) from MinerU output
            if _detect_section_header(stripped) or re.match(r'^#{1,4}\s+\w', stripped):
                if current:
                    merged_lines.append(' '.join(current))
                merged_lines.append(stripped)
                current = []
                continue
            current.append(stripped)

        if current:
            merged_lines.append(' '.join(current))

        # Tag each paragraph with its current section
        tagged = []
        current_section = "Body"
        for para in merged_lines:
            # Check if this paragraph is/starts with a section header
            header = _detect_section_header(para)
            if header:
                current_section = header
                if len(para) < 50:
                    continue  # Pure header line, skip it
                # If header is embedded (e.g., "1. Introduction The transformer..."),
                # strip the header prefix from the paragraph text
                stripped = re.sub(r'^\s*\d*\.?\s*\w[\w\s]*?(?=\s[A-Z])', '', para, count=1).strip()
                if stripped and len(stripped) > 20:
                    para = stripped
            tagged.append((current_section, para))

        # Post-pass: infer section for "Body" paragraphs from content clues
        # This handles PDFs where section headers weren't detected properly
        for i, (section, text) in enumerate(tagged):
            if section != "Body":
                continue
            text_lower = text.lower()[:200]
            if any(k in text_lower for k in ["we propose", "our approach", "our method", "our framework",
                                               "we design", "we introduce our", "architecture"]):
                tagged[i] = ("Method", text)
            elif any(k in text_lower for k in ["we evaluate", "experiment", "we compare", "benchmark",
                                                 "evaluation", "ablation", "we test", "table "]):
                tagged[i] = ("Experiments", text)
            elif any(k in text_lower for k in ["related work", "prior work", "previous work",
                                                 "existing method", "literature"]):
                tagged[i] = ("Related Work", text)
            elif any(k in text_lower for k in ["in this paper", "we present", "this work",
                                                 "the main contribution", "motivation"]):
                tagged[i] = ("Introduction", text)
            elif any(k in text_lower for k in ["in conclusion", "we conclude", "in summary",
                                                 "future work"]):
                tagged[i] = ("Conclusion", text)

        return tagged

    def _find_author_year_key(self, ref_text, target_title, target_authors, target_year):
        surname = _extract_first_author_surname(target_authors)
        if not surname:
            return None
        matches = self._matching_references(ref_text, target_title)
        if len(matches) != 1:
            return None
        _, text, start, end = matches[0]
        # Surname and full title must be in the same candidate. This is still a
        # citation locator, not a cross-platform work identity resolver.
        if not re.search(rf"\b{re.escape(surname)}\b", text[:end], re.I):
            return None
        year = self._reference_year(text, start, end)
        if not year:
            return None
        return author_year_pattern(surname, year)

    def _find_citing_paragraphs(
        self,
        tagged_paras: List[Tuple[str, str]],
        ref_id: Optional[str],
        target_title: str,
        first_surname: str,
        target_year: Optional[int],
        author_year_key: Optional[str] = None,
        allow_year_fallback: bool = True,
    ) -> List[int]:
        """Find paragraph indices that contain citations to the target paper.

        Matching strategies (in priority order):
        1. Reference ID [N] match (most precise)
        2. Exact (Author, Year[a/b]) match using key from references section
        3. (Author, Year) pattern match (with same-surname safeguards)
        4. Direct title mention (partial, ≥3 consecutive words)
        """
        hits = []
        title_words = [w for w in target_title.lower().split() if len(w) > 2]

        for idx, (section, text) in enumerate(tagged_paras):
            if section == "References":
                continue  # Skip references section

            text_lower = text.lower()
            matched = False

            # Strategy 1: [N] reference ID (most precise)
            if ref_id and has_numbered_citation(text, int(ref_id.strip("[]"))):
                matched = True

            # Strategy 2: Exact (Author, Year[a/b]) match from references section
            # This handles disambiguation: Wang 2022a vs Wang 2022b
            if not matched and author_year_key:
                # author_year_key is like "wang.*2022a"
                if re.search(author_year_key, text_lower):
                    matched = True

            # Strategy 3: (Author, Year) pattern match with safeguards
            if not matched and first_surname and target_year and not author_year_key and allow_year_fallback:
                surname_lower = first_surname.lower()
                year_str = str(target_year)

                # Build precise patterns that require surname + year in citation context
                # Handle: (Wang et al., 2023), Wang et al. (2023), (Wang, 2023)
                # Also handle year-suffixed: (Wang et al., 2023a)
                patterns = [
                    # Inside parentheses: (Wang et al., 2023[a])
                    rf'\({surname_lower}\s+et\s+al\.?\s*,?\s*{year_str}[a-z]?\)',
                    rf'\({surname_lower}\s*,?\s*{year_str}[a-z]?\)',
                    # Outside parentheses: Wang et al. (2023[a])
                    rf'{surname_lower}\s+et\s+al\.?\s*\({year_str}[a-z]?\)',
                    rf'{surname_lower}\s*\({year_str}[a-z]?\)',
                    # With co-author: (Wang and Li, 2023)
                    rf'\({surname_lower}\s+(?:and|&)\s+\w+\s*,?\s*{year_str}[a-z]?\)',
                    rf'{surname_lower}\s+(?:and|&)\s+\w+\s*\({year_str}[a-z]?\)',
                ]

                for pat in patterns:
                    match = re.search(pat, text_lower)
                    if match:
                        # SAME-SURNAME SAFEGUARD: if the match includes a year suffix
                        # (e.g., 2022a), verify it matches OUR target paper's suffix
                        matched_text = match.group(0)
                        # Extract matched year+suffix
                        yr_match = re.search(rf'({year_str}[a-z]?)', matched_text)
                        if yr_match and author_year_key:
                            # We have a known key — verify suffix matches
                            matched_yr = yr_match.group(1)
                            # author_year_key contains the exact year like "2022a"
                            if matched_yr != year_str:
                                # Has a suffix — must match our key
                                key_yr = re.search(rf'({year_str}[a-z]?)', author_year_key)
                                if key_yr and key_yr.group(1) != matched_yr:
                                    continue  # Different paper by same author!
                        matched = True
                        break

            # A short prefix/three shared words cannot establish a title match.
            if not matched and self._title_spans(text, target_title):
                matched = True

            if matched:
                hits.append(idx)

        return hits

    def _reference_contexts(self, ref_text, target_title, first_surname):
        matches = self._matching_references(ref_text, target_title)
        if len(matches) == 1:
            number, text, start, end = matches[0]
            year = self._reference_year(text, start, end)
            key = self._find_reference_id(ref_text, target_title, [])
            if not key and year and first_surname and re.search(rf"\b{re.escape(first_surname)}\b", text[:end], re.I):
                key = f"{first_surname}, {year}"
            if key:
                # A real slice of the bibliography, not a reconstructed reference.
                excerpt = text[max(0, start - 600):min(len(text), end + 250)]
                return [{"section": "References", "text": excerpt, "source": "pdf",
                         "match_type": "matched_reference", "citation_key": key}]
        # Ambiguous or unmatched entries are candidates only, never confirmed keys.
        entries = self._merge_ref_entries(ref_text)
        words = {w.casefold() for w in target_title.split() if len(w) > 3}
        ranked = sorted(entries, key=lambda entry: -sum(w in entry[1].casefold() for w in words))
        return [{"section": "References", "text": text[:2400], "source": "pdf", "match_type": "ref_entry"}
                for _, text in ranked[:6] if any(w in text.casefold() for w in words)]

    def _build_llm_fallback(
        self,
        tagged_paras: List[Tuple[str, str]],
        references: List[dict],
        target_title: str,
        target_authors: List[dict],
        first_surname: str,
    ) -> List[dict]:
        """When rule-based matching fails, provide candidate text for LLM extraction.

        Provides the reference entry (for key identification) + body candidate paragraphs.
        The LLM uses the reference entry to identify the citation key, then finds
        that key in the body paragraphs.
        """
        results = []
        citation_key = next((entry["citation_key"] for entry in references
                             if entry["match_type"] == "matched_reference"), "")

        # Build search keys from citation_key, surnames, and title
        search_keys = set()
        citation_number = None

        # Citation key parts (e.g., "[62]" or "Fan")
        if citation_key:
            # For [N], search for the number in brackets
            m = re.match(r'\[(\d+)\]', citation_key)
            if m:
                citation_number = int(m.group(1))
            else:
                # For author-year, search for surname
                if first_surname:
                    search_keys.add(first_surname.lower())

        # Author surnames
        if first_surname:
            search_keys.add(first_surname.lower())
        for a in target_authors:
            name = a.get("name", "") if isinstance(a, dict) else str(a)
            parts = name.strip().split()
            if parts:
                if any('\u4e00' <= c <= '\u9fff' for c in name):
                    search_keys.add(name.strip()[0])
                else:
                    search_keys.add(parts[-1].lower())

        # Distinctive title keywords (e.g., "Interleave-VLA")
        title_keys = set()
        stop_words = {'with', 'from', 'that', 'this', 'their', 'these', 'about',
                       'through', 'based', 'using', 'towards', 'model', 'models',
                       'learning', 'method', 'approach', 'paper', 'novel'}
        for w in target_title.split():
            w_clean = w.strip(':,.()[]')
            if len(w_clean) > 4 and w_clean.lower() not in stop_words:
                title_keys.add(w_clean.lower())
                if '-' in w_clean:
                    for part in w_clean.split('-'):
                        if len(part) > 3:
                            title_keys.add(part.lower())

        # Search body paragraphs
        for section, text in tagged_paras:
            if section == "References":
                continue
            text_lower = text.lower()

            # Match by citation key (most precise)
            has_key = (
                citation_number is not None and has_numbered_citation(text, citation_number)
            ) or any(k in text_lower if len(k) > 2 else k in text for k in search_keys)
            # Match by distinctive title words (at least 1)
            title_hits = sum(1 for w in title_keys if w in text_lower)

            if has_key or title_hits >= 1:
                results.append({
                    "section": section,
                    "text": text.strip(),
                    "source": "pdf",
                    "match_type": "llm_candidate",
                })

        return references + results[:12] if results else []

    def _detect_section(self, text: str) -> str:
        """Legacy method — detect section from text content (fallback)."""
        for pattern, section_name in SECTION_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                return section_name
        return "Unknown"
