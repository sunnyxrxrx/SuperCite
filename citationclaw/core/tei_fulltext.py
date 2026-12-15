"""Strict TEI parsing with external entities, DTD loading and network disabled."""
import re
from lxml import etree
from citationclaw.core.document_schema import stable_id, normalize_doi, parse_arxiv_id
from citationclaw.core.unified_document import new_document, reference, add_mention

NS = {"t": "http://www.tei-c.org/ns/1.0"}
XML_ID = "{http://www.w3.org/XML/1998/namespace}id"


def text(node):
    return " ".join("".join(node.itertext()).split()) if node is not None else ""


class TEIFullTextParser:
    def parse(self, data, candidate, *, retrieved_at=None, **kwargs):
        doc = new_document(data, candidate, retrieved_at)
        if re.search(br"<!\s*(?:DOCTYPE|ENTITY)\b", data, re.I):
            doc.parse_status = "unsafe_xml"
            return doc
        try:
            root = etree.fromstring(data, etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True, recover=False, huge_tree=False))
        except etree.XMLSyntaxError:
            doc.parse_status = "malformed_xml"
            return doc
        if root.tag != "{http://www.tei-c.org/ns/1.0}TEI":
            doc.parse_status = "unsupported_xml"
            return doc
        tree = root.getroottree()
        loc = lambda n: {"kind": "tei_xml", "xml_id": n.get(XML_ID), "xpath": tree.getpath(n), "namespaces": NS, "page_number": None}
        find = lambda n, path: n.find(path, NS)
        doc.title = text(find(root, "t:teiHeader/t:fileDesc/t:titleStmt/t:title")) or text(find(root, "t:teiHeader/t:fileDesc/t:sourceDesc/t:biblStruct/t:analytic/t:title"))
        author_nodes = root.findall("t:teiHeader/t:fileDesc/t:sourceDesc/t:biblStruct/t:analytic/t:author", NS) or root.findall("t:teiHeader/t:fileDesc/t:titleStmt/t:author", NS)
        for author in author_nodes:
            name = find(author, "t:persName")
            # itertext joins adjacent name elements without spacing; reconstruct by components.
            names = [text(n) for n in name] if name is not None else [text(author)]
            affiliation = text(find(author, "t:affiliation")) or None
            doc.authors.append({"name": " ".join(names), "affiliation": affiliation,
                "affiliation_status": "observed" if affiliation else "unknown", "source": "tei_header"})
        ids = root.findall("t:teiHeader//t:idno", NS)
        doc.observed_ids = {"doi": next((normalize_doi(text(n)) for n in ids if (n.get("type") or "").casefold() == "doi"), None),
                            "arxiv": next((text(n) for n in ids if (n.get("type") or "").casefold() == "arxiv"), None)}
        doc.abstract = text(find(root, "t:teiHeader/t:profileDesc/t:abstract")) or None
        body = find(root, "t:text/t:body")
        if body is None:
            doc.parse_status = "not_fulltext"
            return doc
        from citationclaw.core.community_links import repository
        for ref in body.xpath(".//t:ref[@target] | .//t:ptr[@target]", namespaces=NS):
            repo = repository(ref.get("target"))
            if repo:
                doc.parser_metadata.setdefault("github_links", []).append(
                    {"url": "https://github.com/" + repo, "source_locator": loc(ref)})
        known = set()
        for bib in root.findall("t:text/t:back//t:listBibl/t:biblStruct", NS) + root.findall("t:text/t:back//t:listBibl/t:bibl", NS):
            rid = bib.get(XML_ID)
            if not rid:
                continue
            known.add(rid)
            title = find(bib, "t:analytic/t:title")
            if title is None:
                title = find(bib, "t:monogr/t:title")
            authors = [{"name": " ".join(text(c) for c in n)} for n in bib.findall(".//t:author/t:persName", NS)]
            date = find(bib, ".//t:date")
            year = re.search(r"\b((?:19|20)\d{2})", (date.get("when") or text(date)) if date is not None else "")
            idnos = bib.findall(".//t:idno", NS)
            doc.references.append(reference(rid, text(bib), title=text(title) or None, authors=authors,
                year=int(year[1]) if year else None,
                doi=next((normalize_doi(text(n)) for n in idnos if (n.get("type") or "").casefold() == "doi"), None),
                arxiv_id=next((parse_arxiv_id(text(n))[0] for n in idnos if (n.get("type") or "").casefold() == "arxiv"), None),
                reference_label=bib.get("n"), source_locator=loc(bib)))

        def section(node):
            div = next((p for p in node.iterancestors() if p.tag == "{http://www.tei-c.org/ns/1.0}div"), body)
            sid = stable_id("section", doc.document_id, loc(div))
            title = text(find(div, "t:head")) or None
            if not any(s["section_id"] == sid for s in doc.sections):
                doc.sections.append({"section_id": sid, "title": title, "source_locator": loc(div)})
            return sid, title

        def mentions(node, unit, context=None):
            for ref in node.findall(".//t:ref[@type='bibr']", NS):
                for target in (ref.get("target") or "").split():
                    rid = target.removeprefix("#")
                    if rid in known:
                        add_mention(doc, unit, rid, text(ref), loc(ref), context)
                    else:
                        doc.warnings.append("unresolved_bibliography_target:" + rid)

        for node in body.findall(".//t:p", NS) + body.findall(".//t:figure/t:figDesc", NS):
            if any(p.tag in {"{http://www.tei-c.org/ns/1.0}table", "{http://www.tei-c.org/ns/1.0}note"} for p in node.iterancestors()):
                continue
            sid, title = section(node)
            unit = {"paragraph_id": stable_id("paragraph", doc.document_id, loc(node)), "section_id": sid,
                    "section_title": title, "text": text(node), "source_locator": loc(node), "citation_mentions": []}
            mentions(node, unit)
            doc.paragraphs.append(unit)
        # GROBID may flatten table links. Require an unambiguous explicit
        # citation elsewhere and a matching named method in the same cell.
        numbered = {}
        titles = {r["reference_id"]: r.get("title") or "" for r in doc.references}
        for ref in body.findall(".//t:ref[@type='bibr']", NS):
            marker = text(ref)
            if re.fullmatch(r"\[\d+\]", marker):
                numbered.setdefault(marker, set()).update(
                    token.removeprefix("#") for token in (ref.get("target") or "").split())
        for node in body.findall(".//t:table", NS):
            sid, title = section(node)
            table = {"table_id": stable_id("table", doc.document_id, loc(node)), "section_id": sid,
                "section_title": title, "text": text(node), "caption": text(find(node.getparent(), "t:head")) or None,
                "source_locator": loc(node), "rows": [], "citation_mentions": []}
            for row in node.findall("t:row", NS):
                table["rows"].append({"text": text(row), "cells": [text(c) for c in row.findall("t:cell", NS)], "source_locator": loc(row)})
                mentions(row, table, text(row))
                for cell in row.findall("t:cell", NS):
                    if cell.findall(".//t:ref", NS):
                        continue
                    match = re.fullmatch(r"(.+?)\s*(?:\([^()]*\)\s*)?(\[\d+\])", text(cell))
                    if not match or len(numbered.get(match[2], ())) != 1:
                        continue
                    rid = next(iter(numbered[match[2]]))
                    method = titles.get(rid, "").split(":", 1)[0].strip()
                    if len(method) < 4 or method.casefold() != match[1].strip().casefold():
                        continue
                    locator = {**loc(cell), "row_locator": loc(row),
                               "binding_rule": "unique_body_marker_and_title_prefix"}
                    add_mention(doc, table, rid, match[2], locator, text(row))
            doc.tables.append(table)
        words = sum(len(p["text"].split()) for p in doc.paragraphs)
        doc.parse_status = "ok" if doc.title and words >= 60 and doc.references else "partial" if words else "not_fulltext"
        doc.completeness_status = "structurally_complete" if doc.parse_status == "ok" and len(doc.sections) >= 2 else "partial"
        if not doc.references:
            doc.warnings.append("bibliography_missing")
        if any(w.startswith("unresolved_bibliography") for w in doc.warnings):
            doc.parse_status, doc.completeness_status = "partial", "partial"
        return doc
