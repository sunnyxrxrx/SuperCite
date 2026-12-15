"""Reuse PyMuPDF and Stage 0 reference rules; no OCR or alternate PDF engine."""
from pathlib import Path
import re
from citationclaw.core.pdf_parser import PDFCitationParser, fitz, has_numbered_citation
from citationclaw.core.document_schema import stable_id, normalize_doi
from citationclaw.core.unified_document import new_document, reference, add_mention


class PDFDocumentAdapter:
    def parse(self, data, candidate, *, retrieved_at=None, **kwargs):
        doc = new_document(data, candidate, retrieved_at)
        if fitz is None or not data.startswith(b"%PDF-"):
            doc.warnings.append("pymupdf_missing_or_invalid_pdf")
            return doc
        try:
            with fitz.open(stream=data, filetype="pdf") as pdf:
                doc.title = (pdf.metadata or {}).get("title") or ""
                author = (pdf.metadata or {}).get("author")
                if author:
                    doc.authors = [{"name": author, "affiliation": None, "source": "pdf_metadata", "affiliation_status": "unknown"}]
                pages = [page.get_text() for page in pdf]
                own_arxiv = re.findall(r"\barXiv:\s*(\d{4}\.\d{4,5}(?:v\d+)?)", pages[0] if pages else "", re.I)
                if len(set(own_arxiv)) == 1:
                    doc.observed_ids["arxiv"] = own_arxiv[0]
                if not doc.title and len(pdf):
                    spans = [s for b in pdf[0].get_text("dict").get("blocks", []) for line in b.get("lines", []) for s in line.get("spans", []) if s.get("text", "").strip()]
                    sizes = sorted(s["size"] for s in spans)
                    if sizes and sizes[-1] >= 1.2*sizes[len(sizes)//2]:
                        doc.title = " ".join(s["text"].strip() for s in spans if abs(s["size"]-sizes[-1]) < .1 and s["bbox"][1] < 250)
                        if doc.title:
                            doc.warnings.append("title_from_pdf_font_hierarchy")
                parser = PDFCitationParser()
                all_text = "\n".join(pages)
                doc.parser_metadata = {"pdf_text": all_text, "page_texts": pages}
                body, refs = parser._split_references(all_text)
                doc.observed_ids["doi_candidates"] = list(dict.fromkeys(re.findall(r"10\.\d{4,9}/[^\s<>]+", "\n".join(pages[:1]))))
                for number, raw in parser._merge_ref_entries(refs):
                    rid = str(number) if number else stable_id("pdf_reference", raw)
                    doc.references.append(reference(rid, raw, reference_label=number))
                # Real block rectangles and page numbers from the PDF text layer.
                current_section, current_section_id = None, None
                for page_index, page in enumerate(pdf):
                    for block_index, block in enumerate(page.get_text("blocks")):
                        if len(block) > 6 and block[6] != 0:
                            continue
                        value = str(block[4]).strip()
                        if not value:
                            continue
                        locator = {"kind": "pdf", "page_number": page_index+1, "block_index": block_index,
                                   "bbox": list(block[:4])}
                        heading = " ".join(value.split())
                        is_heading = (len(heading) <= 120 and "\n" not in value.strip() and
                            (re.fullmatch(r"\d+(?:\.\d+)*\.?\s+[A-Za-z][A-Za-z ,:/\-]{2,100}", heading) or
                             re.fullmatch(r"Introduction|Abstract|References|Bibliography|Conclusion|Acknowledgements", heading, re.I)))
                        if is_heading:
                            current_section = heading
                            current_section_id = stable_id("section", doc.document_id, locator)
                            doc.sections.append({"section_id": current_section_id, "title": heading, "source_locator": locator})
                        doc.paragraphs.append({"paragraph_id": stable_id("paragraph", doc.document_id, locator),
                            "section_id": current_section_id, "section_title": current_section, "text": value,
                            "source_locator": locator, "citation_mentions": []})
                for paragraph in doc.paragraphs:
                    for marker in re.finditer(r"\[\d+(?:[\s,;\-\u2013\u2014]+\d+)*\]", paragraph["text"]):
                        for ref in doc.references:
                            label = re.fullmatch(r"[\[(]?(\d+)[\])]?", str(ref.get("reference_label") or ""))
                            if label and has_numbered_citation(marker[0], int(label[1])):
                                add_mention(doc, paragraph, ref["reference_id"], marker[0],
                                    {**paragraph["source_locator"], "character_start": marker.start(), "character_end": marker.end()})
                # Reading order may be lossy; no claim of complete tables/structure.
                doc.parse_status = "partial" if doc.paragraphs else "parse_failed"
                doc.completeness_status = "partial"
                doc.warnings.extend(["pdf_structure_and_tables_partial", "pdf_citations_located_with_legacy_target_rules"])
        except Exception as error:
            doc.parse_status = "parse_failed"
            doc.warnings.append(type(error).__name__)
        return doc

    def from_path(self, path, candidate, **kwargs):
        doc = self.parse(Path(path).read_bytes(), candidate, **kwargs)
        # The path is supplied by a caller with an already acquired local document.
        doc.raw_document_path = str(Path(path).resolve())
        return doc
