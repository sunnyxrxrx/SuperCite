"""Find target references then source-bound contexts, independently of format."""
import re
from citationclaw.core.document_schema import normalize_doi, parse_arxiv_id, stable_id
from citationclaw.core.pdf_parser import PDFCitationParser, author_year_pattern, has_numbered_citation
from citationclaw.core.unified_document import reference, add_mention


def target_references(doc, target):
    parser = PDFCitationParser()
    doi = normalize_doi(target.get("doi"))
    known_dois = {normalize_doi(v) for v in (target.get("external_ids") or {}).get("doi", [])} | {doi}
    known_dois.discard(None)
    aid = parse_arxiv_id(target.get("arxiv_id"))[0]
    title = target.get("title") or ""
    matches = []
    for ref in doc.references:
        other_doi = normalize_doi(ref.get("doi"))
        same_arxiv = bool(aid and aid == parse_arxiv_id(ref.get("arxiv_id"))[0])
        if known_dois and other_doi and other_doi not in known_dois and not same_arxiv:
            continue
        if ((other_doi and other_doi in known_dois) or same_arxiv or
            (title and parser._title_spans(ref.get("title") or ref["raw_reference"], title))):
            matches.append(ref)
    return matches


def citation_contexts(doc, target):
    matches = target_references(doc, target)
    if doc.source_type == "pdf":
        # Preserve the Stage 0 year-suffix, numeric-range and title rules.
        full_text = doc.parser_metadata.get("pdf_text") or "\n\n".join(p["text"] for p in doc.paragraphs)
        result = PDFCitationParser().extract_from_text(full_text, target.get("title", ""), target.get("authors", []), target.get("year"), context_window=1)
        matched = next((c for c in result if c.get("match_type") == "matched_reference"), {})
        matched_ref = matches[0] if len(matches) == 1 else None
        if matched and not matched_ref:
            # The legacy parser has already identified one reference by its full
            # title; keep its real excerpt, never fabricate bibliography metadata.
            rid = stable_id("reference", doc.document_id, matched["text"])
            matched_ref = reference(rid, matched["text"], reference_label=matched.get("citation_key"))
            if not any(r["reference_id"] == rid for r in doc.references):
                doc.references.append(matched_ref)
        for index, context in enumerate(result):
            inferred_section = context.get("section")
            located = [p for p in doc.paragraphs if " ".join(context["text"].split()) in " ".join(p["text"].split())]
            context.update(source="pdf", document_id=doc.document_id, source_type="pdf", source_url=doc.source_url,
                version_id=doc.version_id, content_hash=doc.content_hash, matched_reference=matched_ref)
            if len(located) == 1:
                p = located[0]
                context.update(paragraph_id=p["paragraph_id"], source_locator=p["source_locator"], page_number=p["source_locator"]["page_number"])
                if inferred_section != "References":
                    context["section"] = p.get("section_title") or "Unknown"
            elif context.get("section") != "References":
                page = PDFCitationParser.quote_page(context["text"], doc.parser_metadata.get("page_texts", []))
                context.update(paragraph_id=f"pdf-context-{index+1}", source_locator={"kind":"pdf","page_number":page} if page else None, page_number=page)
                context.update(section="Unknown", legacy_section_hint=inferred_section)
            if context.get("section") != "References":
                key = matched.get("citation_key")
                marker = None
                numeric = re.fullmatch(r"\[(\d+)\]", key or "")
                author = re.fullmatch(r"(.+),\s*((?:19|20)\d{2}[a-z]?)", key or "")
                if numeric:
                    marker = next((m[0] for m in re.finditer(r"\[[\d,;\s\-\u2013\u2014]+\]", context["text"]) if has_numbered_citation(m[0], int(numeric[1]))), None)
                elif author:
                    found = re.search(author_year_pattern(author[1], author[2]), context["text"], re.I)
                    marker = found[0] if found else None
                if marker:
                    context["citation_marker"] = marker
                    if matched_ref:
                        context["reference_id"] = matched_ref["reference_id"]
                        # A source-derived PDF text unit may span native blocks;
                        # its locator gives only the page when that is provable.
                        pid = context["paragraph_id"]
                        unit = next((p for p in doc.paragraphs if p["paragraph_id"] == pid), None)
                        if unit is None:
                            unit = {"paragraph_id": pid, "section_id": None, "section_title": context["section"],
                                    "text": context["text"], "source_locator": context.get("source_locator"), "citation_mentions": []}
                            doc.paragraphs.append(unit)
                        add_mention(doc, unit, matched_ref["reference_id"], marker, context.get("source_locator"), context["text"])
                context["joint_citation"] = bool(re.search(r"\[\d+\s*[,;\-\u2013\u2014]", context["text"]))
                if any(len(re.findall(r"\b(?:19|20)\d{2}[a-z]?\b", m[0])) > 1 for m in re.finditer(r"\([^)]*\)", context["text"])):
                    context["joint_citation"] = True
        return result
    if len(matches) != 1:
        return []  # Ambiguous bibliography matching is not evidence.
    ref = matches[0]
    units = {p["paragraph_id"]: p for p in doc.paragraphs}
    units.update({t["table_id"]: t for t in doc.tables})
    contexts, seen = [], set()
    mentions = [m for m in doc.citation_mentions if m["reference_id"] == ref["reference_id"]]
    for mention in mentions:
        uid = mention.get("paragraph_id") or mention.get("table_id")
        unit = units.get(uid)
        if not unit:
            continue
        key = (uid, mention["context_text"])
        if key in seen:
            continue
        seen.add(key)
        same_context = [m for m in doc.citation_mentions if (m.get("paragraph_id") or m.get("table_id")) == uid and m["context_text"] == mention["context_text"]]
        contexts.append({"paragraph_id": uid if not mention.get("table_id") else uid + ":" + mention["mention_id"],
            "table_id": mention.get("table_id"), "section": unit.get("section_title") or "Unknown",
            "text": mention["context_text"], "source": doc.source_type, "match_type": "direct",
            "document_id": doc.document_id, "source_type": doc.source_type, "source_url": doc.source_url,
            "version_id": doc.version_id, "content_hash": doc.content_hash,
            "citation_marker": mention["citation_marker"], "citation_key": mention["citation_marker"],
            "matched_reference": ref, "reference_id": ref["reference_id"], "page_number": None,
            "source_locator": mention["source_locator"],
            "joint_citation": len({m["reference_id"] for m in same_context}) > 1})
    # Per-context markers can differ; do not invent one universal key.
    refs = [{"section": "References", "text": ref["raw_reference"], "source": doc.source_type,
             "match_type": "matched_reference", "citation_key": "", "reference_id": ref["reference_id"]}]
    return refs + contexts if contexts else []


def bind_verified_items(items, contexts, doc):
    """A model cannot manufacture a locator, marker, quote or document identity."""
    by_id = {c.get("paragraph_id"): c for c in contexts if c.get("section") != "References"}
    result = []
    for item in items or []:
        ctx = by_id.get(item.get("paragraph_id"))
        quote = item.get("original_quote") or item.get("sentence")
        if not ctx or not isinstance(quote, str) or quote not in ctx["text"]:
            continue
        if ctx.get('evidence_eligible') is False:
            continue
        if doc.source_type == "pdf" and ctx.get("match_type") != "direct":
            continue
        marker = ctx.get("citation_marker")
        if marker and marker not in quote:
            continue
        item = {**item, **{k: ctx.get(k) for k in ("document_id", "source_type", "source_url", "version_id", "content_hash", "source_locator", "table_id", "matched_reference", "citation_marker", "page_number")},
                "original_quote": quote}
        if doc.identity_status != "matched":
            item.update(verification_status="uncertain", include_in_positive_findings=False, exclusion_reason="document_identity_not_confirmed")
        if ctx.get("joint_citation") and item.get("attributable_to_target") is not True:
            item.update(verification_status="uncertain", include_in_positive_findings=False, exclusion_reason="joint_citation_attribution_unconfirmed")
        if ctx.get("table_id") or quote.count("|") >= 2 or quote.count("\t") >= 3:
            # A table-only quote remains useful evidence, but cannot by itself
            # establish a positive assessment or adoption of a core method.
            item.update(include_in_positive_findings=False, exclusion_reason="table_only_requires_supporting_prose", evidence_scope="table")
        result.append(item)
    return result
