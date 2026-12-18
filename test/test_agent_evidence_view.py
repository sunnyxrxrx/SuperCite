from citationclaw.agent.runtime import evidence_view


def test_evidence_view_keeps_quote_context_and_verification_compact():
    sentence = "First, we use F5-TTS [7] as the backbone."
    filler = "background sentence. " * 160
    raw = {
        "evidence_id": "E002",
        "section": "Method",
        "page": 4,
        "citation_key": "[7]",
        "reference_match": "confirmed",
        "sentence": sentence,
        "raw_sentence": sentence + "\nbroken",
        "text": filler + sentence + " " + filler,
        "expanded_text": filler + sentence + " " + filler + "tail",
        "ref_entry": "[7] " + "Author et al. F5-TTS. 2024. " * 20,
        "offset": 1234,
        "marker_offset": 1250,
        "attempts": [{"expanded": False, "status": "completed", "reason": ""}] * 5,
        "analysis_status": "completed",
        "verification": {
            "version": "cite_verify_v1", "evidence_id": "E002", "status": "verified",
            "verdict": "pass", "is_citation": True, "faithful": True,
            "issues": [], "reason": "原句明确以 F5-TTS 为骨干，结论忠实。",
        },
    }
    view = evidence_view(raw)
    assert view["sentence"] == sentence
    assert sentence in view["context"]
    assert len(view["context"]) <= 720
    assert "F5-TTS is adopted" not in view["context"]
    assert len(view["ref_entry"]) <= 221
    assert view["verification"]["status"] == "verified"
    assert view["verification"]["reason"].startswith("原句明确")
    for noisy in ("raw_sentence", "attempts", "offset", "marker_offset", "expanded_text", "text"):
        assert noisy not in view
    assert len(str(view)) < 1800
