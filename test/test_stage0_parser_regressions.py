"""Synthetic regression cases; real cached PDFs are replayed separately by audit."""
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from citationclaw.core.pdf_parser import PDFCitationParser, has_numbered_citation
from citationclaw.skills.phase4_citation_extract import CitationExtractSkill


@pytest.mark.parametrize("title", [
    "F5-TTS: A Fairytaler that Fakes Fluent and Faithful Speech with Flow Matching",
    "Generic Acoustic Transport: A Distinctive Flow Approach",
])
def test_preprint_year_and_suffix_override_index_year(title):
    # Exact historical failure shape plus a renamed case guards against hardcoding.
    text = f"""1. Introduction

Unrelated recognition (Chen et al., 2025).

2. Method

Another source (Chen et al., 2024a).

3. Results

We compare with this baseline (Chen et al., 2024c).

References
Chen, X. Unrelated Recognition System. 2025.
Chen, Y. Another Flow Approach. 2024a.
Yushen Chen, Other Authors. {title}. arXiv preprint, 2024c.
Wang, Z. A Later Paper. 2025.
"""
    contexts = PDFCitationParser().extract_from_text(text, title, [{"name": "Yushen Chen"}], 2025, 0)
    direct = [item for item in contexts if item["match_type"] == "direct"]
    assert len(direct) == 1
    assert "2024c" in direct[0]["text"]
    refs = [item for item in contexts if item["match_type"] == "matched_reference"]
    assert len(refs) == 1 and refs[0]["citation_key"] == "Chen, 2024c"
    assert CitationExtractSkill._has_citation_key(direct[0]["text"], refs[0]["citation_key"])
    assert not CitationExtractSkill._has_citation_key("Chen et al., 2024a", refs[0]["citation_key"])


@pytest.mark.parametrize("placement", ["before", "after"])
def test_reference_year_is_adjacent_to_full_title(placement):
    title = "Distinctive Acoustics for Stable Transport"
    ref = f"Chen, A. 2022b. {title}. Venue." if placement == "before" else f"Chen, A. {title}. Venue, 2022b."
    key = PDFCitationParser()._find_author_year_key(ref, title, [{"name": "Alice Chen"}], 2025)
    import re
    assert re.search(key, "Chen et al. (2022b)", re.I)
    assert not re.search(key, "Chen et al. (2022a)", re.I)
    assert not re.search(key, "Chen et al. (2022bc)", re.I)


def test_duplicate_title_versions_remain_ambiguous():
    title = "Distinctive Acoustic Transport"
    refs = f"[1] Chen A. {title}. 2024a.\n[2] Chen A. {title}. 2024b."
    parser = PDFCitationParser()
    assert parser._find_reference_id(refs, title, []) is None
    assert parser._find_author_year_key(refs, title, [{"name": "Alice Chen"}], 2024) is None


def test_partial_title_does_not_bind_another_work():
    parser = PDFCitationParser()
    assert parser._find_reference_id("[1] Chen. Graph Coloring Theory. 2024.", "Graph Learning", [{"name": "Alice Chen"}]) is None
    assert parser._find_reference_id("[1] Chen. Deep Networks for Image Recognition in Noise. 2024.", "Deep Networks for Image Recognition with Augmentation", []) is None


@pytest.mark.parametrize("text,number,expected", [
    ("[2–5, 9; 12]", 4, True), ("[2-5, 9]", 8, False),
    ("[12, 14]", 2, False), ("(2, 5—8)", 7, True),
])
def test_numeric_ranges_and_joint_citations(text, number, expected):
    assert has_numbered_citation(text, number) is expected


def test_numbered_reference_continuations():
    refs = "References\n[1] A. Other Work. 2020.\n[2] Chen. Stable Acoustic\nTransport in Noise. 2024.\n[3] B. Last Work."
    assert PDFCitationParser()._find_reference_id(refs, "Stable Acoustic Transport in Noise", [{"name": "A Chen"}]) == "[2]"


def test_inline_merged_numbered_references_do_not_share_an_id():
    refs = "References\n[1] A. Other Work. 2020. [2] Chen. Stable Acoustic Transport. 2024. [3] B. Last Work."
    assert PDFCitationParser()._find_reference_id(refs, "Stable Acoustic Transport", []) == "[2]"


def test_page_number_requires_unique_actual_text():
    assert PDFCitationParser.quote_page("Unique fixture sentence", ["First", "Unique fixture sentence"]) == 2
    assert PDFCitationParser.quote_page("Repeated", ["Repeated", "Repeated"]) is None
    assert PDFCitationParser.quote_page("Not present", ["Other"]) is None
