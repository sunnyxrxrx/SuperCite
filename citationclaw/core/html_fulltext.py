"""Conservative arXiv and structured publisher HTML parsing; no subresources."""
import re
from copy import deepcopy
from urllib.parse import urlsplit, unquote
from bs4 import BeautifulSoup
from citationclaw.core.document_schema import stable_id, normalize_doi, parse_arxiv_id
from citationclaw.core.unified_document import new_document, reference, add_mention


def text(node):
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def arxiv_heading(soup, root):
    heading = root.select_one(".ltx_title_document") or root.select_one("h1")
    if heading is None:
        return ""
    # Keep the source tree intact for citation locators and footnote content.
    clean = deepcopy(heading)
    for note in clean.select(".ltx_note, .ltx_note_outer, .ltx_thanks, [role='doc-footnote']"):
        note.extract()
    value = text(clean)
    page_title = text(soup.select_one("head title"))
    # Some conversions flatten the thanks note into the heading itself.
    if page_title and value.startswith(page_title) and re.match(r"^\s+Thanks\s*:", value[len(page_title):], re.I):
        return page_title
    return value


def html_locator(node):
    parts, current = [], node
    while current and current.name != "[document]":
        siblings = [n for n in current.previous_siblings if getattr(n, "name", None) == current.name]
        parts.append(f"{current.name}:nth-of-type({len(siblings)+1})")
        current = current.parent
    anchor = next((p.get("id") for p in [node, *node.parents] if getattr(p, "attrs", None) and p.get("id")), None)
    return {"kind": "html", "anchor": anchor, "css_path": " > ".join(reversed(parts)), "page_number": None}


class HTMLFullTextParser:
    def parse(self, data, candidate, *, encoding=None, retrieved_at=None):
        doc = new_document(data, candidate, retrieved_at)
        if not data.strip() or b"\x00" in data:
            doc.parse_status = "malformed_html"
            return doc
        soup = BeautifulSoup(data, "html.parser", from_encoding=encoding)
        page_text = text(soup)[:12000].casefold()
        root = soup.select_one("article.ltx_document, .ltx_document")
        profile = "arxiv" if root else "publisher"
        if root is None:
            root = soup.select_one('[itemprop="articleBody"], .article-body, .c-article-body, .article__body')
        # A challenge/login page cannot be rescued by a misleading title meta tag.
        if (soup.select_one('input[type="password"], .g-recaptcha, #challenge-form') or
            any(t in page_text for t in ("verify you are human", "checking your browser", "access denied"))):
            doc.parse_status = "restricted"
            return doc
        if root is None:
            doc.parse_status = "restricted" if any(t in page_text for t in ("purchase this article", "institutional login", "subscribe to read")) else "unsupported_html"
            return doc
        if profile == "publisher" and not soup.select_one('meta[name="citation_title"], meta[property="og:title"]'):
            doc.parse_status = "unsupported_html"
            return doc
        if root.name == "article" and not re.search(br"</article\s*>", data, re.I):
            doc.parse_status = "malformed_html"
            return doc
        original_locators = {id(n): html_locator(n) for n in soup.find_all(True)}
        locator_for = lambda n: original_locators[id(n)]
        for node in soup.select("script, style, nav, footer, header:not(.ltx_titlepage), .advertisement, .ads, .cookie-banner"):
            node.decompose()
        # Capture code links even in title notes and non-URL anchor text.
        from citationclaw.core.community_links import repository
        for anchor in root.select("a[href]"):
            repo = repository(anchor["href"])
            if repo and not anchor.find_parent(class_=re.compile(r"ltx_bibitem|ref-list|references")):
                doc.parser_metadata.setdefault("github_links", []).append(
                    {"url": "https://github.com/" + repo, "source_locator": locator_for(anchor)})
        meta = lambda name: [m.get("content", "").strip() for m in soup.find_all("meta", attrs={"name": name}) if m.get("content")]
        doc.title = next(iter(meta("citation_title")), "") or (
            arxiv_heading(soup, root) if profile == "arxiv" else text(soup.select_one(".ltx_title_document, h1"))
        )
        doc.authors = [{"name": value, "affiliation": None, "affiliation_status": "unknown", "source": "document_meta"} for value in meta("citation_author")]
        if not doc.authors:
            doc.authors = [{"name": text(n), "affiliation": None, "affiliation_status": "unknown", "source": "document_byline"} for n in soup.select(".ltx_authors .ltx_personname, [itemprop='author'] [itemprop='name']") if text(n)]
        doc.observed_ids = {"doi": next((normalize_doi(v) for v in meta("citation_doi") if normalize_doi(v)), None),
                            "arxiv": next(iter(meta("citation_arxiv_id")), None)}
        canonical = soup.select_one('link[rel="canonical"]')
        if not doc.observed_ids["arxiv"] and canonical:
            aid, revision = parse_arxiv_id(canonical.get("href"))
            if aid:
                doc.observed_ids["arxiv"] = aid + (f"v{revision}" if revision else "")
        doc.abstract = text(soup.select_one(".ltx_abstract, #abstract, .abstract")) or None
        refs = soup.select(".ltx_bibitem, .ref-list li[id], .references li[id], [role='doc-biblioentry']")
        seen_refs = set()
        for node in refs:
            rid = node.get("id")
            if not rid or rid in seen_refs:
                continue
            seen_refs.add(rid)
            raw = text(node)
            doi = next((normalize_doi(a.get("href")) for a in node.select("a[href]") if normalize_doi(a.get("href"))), None)
            arxiv = next((parse_arxiv_id(a.get("href"))[0] for a in node.select("a[href]") if parse_arxiv_id(a.get("href"))[0]), None)
            year = re.search(r"\b((?:19|20)\d{2})[a-z]?\b", raw)
            doc.references.append(reference(rid, raw, title=text(node.select_one(".article-title, .ref-title, [itemprop='name']")) or None,
                doi=doi, arxiv_id=arxiv, year=int(year[1]) if year else None,
                reference_label=text(node.select_one(".ltx_tag_bibitem, .label")) or None, source_locator=locator_for(node)))

        def section(node):
            ancestor = next((p for p in node.parents if p.name == "section" or "ltx_section" in (p.get("class") or [])), root)
            heading = ancestor.find(re.compile("^h[1-6]$"))
            loc = locator_for(ancestor)
            sid = stable_id("section", doc.document_id, loc)
            if not any(s["section_id"] == sid for s in doc.sections):
                doc.sections.append({"section_id": sid, "title": text(heading) or None, "source_locator": loc})
            return sid, text(heading) or None

        def mentions(node, unit):
            for a in node.select("a[href]"):
                href = a.get("href", "")
                # External links cannot alias an internal bibliography anchor.
                if not href.startswith("#"):
                    continue
                rid = unquote(href[1:])
                if rid in seen_refs:
                    add_mention(doc, unit, rid, text(a), locator_for(a))
                elif rid.startswith(("bib", "ref")):
                    doc.warnings.append("unresolved_bibliography_anchor:" + rid)

        for node in root.select("p, figcaption, .ltx_caption"):
            if any(p.name == "table" or p.get("id") in seen_refs or "ltx_bibliography" in (p.get("class") or []) or "ltx_abstract" in (p.get("class") or []) for p in node.parents):
                continue
            if node.find_parent("figcaption") or node.find_parent(class_="ltx_caption"):
                continue
            value = text(node)
            if not value:
                continue
            sid, title = section(node)
            locator = locator_for(node)
            unit = {"paragraph_id": stable_id("paragraph", doc.document_id, locator), "section_id": sid,
                    "section_title": title, "text": value, "source_locator": locator, "citation_mentions": []}
            mentions(node, unit)
            doc.paragraphs.append(unit)
        for node in root.select("table"):
            sid, title = section(node)
            locator = locator_for(node)
            tid = stable_id("table", doc.document_id, locator)
            rows = []
            table = {"table_id": tid, "section_id": sid, "section_title": title, "text": text(node),
                     "caption": text(node.select_one("caption")) or None, "rows": rows,
                     "source_locator": locator, "citation_mentions": []}
            for row in node.select("tr"):
                row_text = text(row)
                row_data = {"text": row_text, "cells": [text(c) for c in row.find_all(["td", "th"], recursive=False)], "source_locator": locator_for(row)}
                rows.append(row_data)
                before = len(doc.citation_mentions)
                mentions(row, table)
                for mention in doc.citation_mentions[before:]:
                    mention["context_text"] = row_text
                    mention["source_locator"]["row_locator"] = row_data["source_locator"]
            caption = node.select_one("caption")
            if caption:
                mentions(caption, table)
            doc.tables.append(table)
        words = sum(len(p["text"].split()) for p in doc.paragraphs)
        if not doc.title or words < 60 or len(doc.sections) < 1:
            doc.parse_status = "not_fulltext"
            doc.completeness_status = "partial"
        else:
            doc.parse_status = "ok" if doc.references else "partial"
            doc.completeness_status = "structurally_complete" if doc.references and len(doc.sections) >= 2 else "partial"
        if not doc.references:
            doc.warnings.append("bibliography_missing")
        if any(w.startswith("unresolved_bibliography") for w in doc.warnings):
            doc.parse_status, doc.completeness_status = "partial", "partial"
        return doc
