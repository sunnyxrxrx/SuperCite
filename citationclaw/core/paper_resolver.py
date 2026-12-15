"""Conservative work identity resolution with explicit, uncalibrated match evidence."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher
import re

from citationclaw.core.document_schema import (
    PaperIdentity, normalize_doi, normalize_openalex, normalize_title, parse_arxiv_id, stable_id,
)


@dataclass
class PaperRecord:
    record_id: str
    provider: str
    raw: dict
    title: str
    authors: list
    year: int | None
    ids: dict
    related_dois: set = field(default_factory=set)


def normalize_record(item, provider=None):
    if not isinstance(item, dict) or not isinstance(item.get("record", item), dict):
        raise ValueError("Each metadata record must be an object")
    raw = item.get("record", item)
    provider = provider or item.get("provider") or raw.get("source") or (
        "openalex" if "authorships" in raw or normalize_openalex(raw.get("id")) else
        "semantic_scholar" if "paperId" in raw or "s2_id" in raw else
        "crossref" if "DOI" in raw else "arxiv" if raw.get("arxiv_id") else "unknown")
    if provider == "s2":
        provider = "semantic_scholar"
    if provider == "crossref" and isinstance(raw.get("message"), dict):
        raw = raw["message"]
    title = raw.get("title") or raw.get("display_name") or ""
    if isinstance(title, list):
        title = title[0] if title else ""
    authors = raw.get("authors") or []
    if provider == "openalex" and "authorships" in raw:
        authors = [{"name": (a.get("author") or {}).get("display_name", ""), "openalex_id": (a.get("author") or {}).get("id")} for a in raw.get("authorships") or []]
    elif provider == "crossref":
        authors = [{"name": a.get("name") or " ".join(filter(None, [a.get("given"), a.get("family")]))} for a in raw.get("author") or []]
    authors = [a if isinstance(a, dict) else {"name": str(a)} for a in authors]
    year = raw.get("publication_year") or raw.get("year")
    if provider == "crossref":
        parts = (raw.get("published") or raw.get("issued") or {}).get("date-parts") or []
        year = parts[0][0] if parts and parts[0] else None
    if type(year) is not int:
        year = None
    ext = raw.get("externalIds") or raw.get("_external_ids") or raw.get("external_ids") or {}
    ids = {}
    def put(kind, value):
        if value:
            ids.setdefault(kind, set()).add(str(value))
    put("doi", normalize_doi(raw.get("doi") or raw.get("DOI") or ext.get("DOI") or (raw.get("ids") or {}).get("doi")))
    put("openalex", normalize_openalex(raw.get("openalex_id") or (raw.get("id") if provider == "openalex" else None)))
    put("semantic_scholar", raw.get("paperId") or raw.get("s2_id") or raw.get("semantic_scholar_id"))
    arxiv_values = [raw.get("arxiv_id"), raw.get("arxiv_version_id"), ext.get("ArXiv"), (raw.get("ids") or {}).get("arxiv"), raw.get("id") if provider == "arxiv" else None]
    for location in [*(raw.get("locations") or []), raw.get("primary_location"), raw.get("best_oa_location")]:
        if isinstance(location, dict):
            arxiv_values.extend([location.get("landing_page_url"), location.get("pdf_url")])
    for value in arxiv_values:
        base, _ = parse_arxiv_id(value)
        put("arxiv", base)
    for kind in ("CorpusId", "PMID", "PMCID", "MAG", "ACL"):
        put(kind.casefold(), ext.get(kind))
    related = set()
    for relation in ("is-preprint-of", "has-preprint"):
        for linked in (raw.get("relation") or {}).get(relation) or []:
            if linked.get("id-type") == "doi":
                doi = normalize_doi(linked.get("id"))
                if doi:
                    related.add(doi)
    record_id = item.get("record_id") or stable_id("record", provider, raw)
    return PaperRecord(record_id, provider, raw, str(title), authors, year, ids, related)


def match_records(left, right):
    """Returns decision+evidence; scores are rule labels, never probabilities."""
    shared = {kind: sorted(values & right.ids.get(kind, set())) for kind, values in left.ids.items()}
    related = bool(left.related_dois & right.ids.get("doi", set()) or right.related_dois & left.ids.get("doi", set()))
    conflict_arxiv = bool(left.ids.get("arxiv") and right.ids.get("arxiv") and not shared.get("arxiv"))
    conflict_doi = bool(left.ids.get("doi") and right.ids.get("doi") and not shared.get("doi"))
    evidence = {"left_record_id": left.record_id, "right_record_id": right.record_id, "calibrated_probability": False}
    if shared.get("doi") and conflict_arxiv:
        return {**evidence, "decision": "ambiguous", "rule": "doi_arxiv_conflict"}
    if related:
        return {**evidence, "decision": "match", "rule": "explicit_preprint_relationship", "strength": "explicit", "related_dois": sorted(left.related_dois | right.related_dois)}
    if shared.get("arxiv"):
        return {**evidence, "decision": "match", "rule": "exact_arxiv", "strength": "explicit",
                "shared_ids": shared["arxiv"], "distinct_dois": sorted(left.ids.get("doi", set()) | right.ids.get("doi", set())),
                "document_equivalence": "not_verified"}
    if conflict_doi or conflict_arxiv:
        return {**evidence, "decision": "different", "rule": "conflicting_strong_identifiers"}
    for kind in ("doi", "arxiv", "openalex", "semantic_scholar", "pmid", "pmcid", "corpusid"):
        if shared.get(kind):
            return {**evidence, "decision": "match", "rule": "exact_" + kind, "strength": "explicit", "shared_ids": shared[kind]}
    title1, title2 = normalize_title(left.title), normalize_title(right.title)
    authors1 = {normalize_title(a.get("name")) for a in left.authors if a.get("name")}
    authors2 = {normalize_title(a.get("name")) for a in right.authors if a.get("name")}
    overlap = len(authors1 & authors2) / max(len(authors1 | authors2), 1)
    similarity = SequenceMatcher(None, title1, title2).ratio()
    tokens1, tokens2 = set(title1.split()), set(title2.split())
    token_overlap = len(tokens1 & tokens2) / max(len(tokens1 | tokens2), 1)
    if (len(title1) >= 20 and min(len(authors1), len(authors2)) >= 2 and overlap >= .9
            and left.year is not None and right.year is not None and abs(left.year - right.year) <= 1
            and (title1 == title2 or similarity >= .95 and token_overlap >= .9)):
        return {**evidence, "decision": "match", "rule": "title_multi_author_year", "strength": "heuristic",
                "title_similarity": similarity, "author_set_overlap": overlap, "year_difference": abs(left.year - right.year)}
    return {**evidence, "decision": "unresolved", "rule": "insufficient_identity_evidence"}


class ResolutionBatch:
    def __init__(self, identities, records, record_to_paper):
        self.identities = identities
        self.records = records
        self.record_to_paper = record_to_paper
        self.aliases = defaultdict(set)
        for record in records:
            canonical = record_to_paper[record.record_id]
            self.aliases[record.record_id].add(canonical)
            for kind, values in record.ids.items():
                for value in values:
                    self.aliases[f"{kind}:{value}"].add(canonical)
                    self.aliases[value].add(canonical)
                    if kind == "openalex":
                        self.aliases[f"https://openalex.org/{value}"].add(canonical)
            self.aliases[canonical].add(canonical)

    def lookup(self, value):
        value = str(value or "")
        keys = [value]
        doi = normalize_doi(value)
        arxiv, _ = parse_arxiv_id(value)
        if doi:
            keys.append("doi:" + doi)
        if arxiv:
            keys.append("arxiv:" + arxiv)
        found = set().union(*(self.aliases.get(k, set()) for k in keys))
        if len(found) != 1:
            return None
        canonical = next(iter(found))
        status = next(p.identity_status for p in self.identities if p.canonical_paper_id == canonical)
        return canonical if status not in {"ambiguous", "unresolved"} else None


class PaperResolver:
    def resolve(self, items):
        unique = {}
        for item in items:
            record = normalize_record(item)
            if record.record_id in unique and unique[record.record_id] != record:
                raise ValueError("Conflicting metadata uses the same record_id")
            unique[record.record_id] = record
        records = sorted(unique.values(), key=lambda r: r.record_id)
        parent = list(range(len(records)))
        evidence, ambiguities = [], defaultdict(list)
        for index, record in enumerate(records):
            if len(record.ids.get("arxiv", set())) > 1:
                ambiguities[index].append({"rule": "conflicting_arxiv_ids_in_record", "record_id": record.record_id,
                                           "decision": "ambiguous", "arxiv_ids": sorted(record.ids["arxiv"])})
        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i
        def members(i):
            return [k for k in range(len(records)) if find(k) == find(i)]
        def merge(i, j, proof):
            # A bridge must not transitively smuggle conflicting DOI/arXiv IDs.
            for a in members(i):
                for b in members(j):
                    decision = match_records(records[a], records[b])
                    # A recorded explicit preprint relation may explain different
                    # DOIs across the two components, including duplicate records.
                    related = any(match_records(records[x], records[y])["rule"] == "explicit_preprint_relationship"
                                  for x in members(i) for y in members(j))
                    if decision["rule"] in {"conflicting_strong_identifiers", "doi_arxiv_conflict"} and not related:
                        ambiguities[i].append(decision)
                        ambiguities[j].append(decision)
                        return
            parent[find(j)] = find(i)
            evidence.append(proof)
        # First union explicit identity mappings. Heuristic attachments are separate.
        for i, left in enumerate(records):
            for j in range(i + 1, len(records)):
                proof = match_records(left, records[j])
                if proof["decision"] == "ambiguous":
                    ambiguities[i].append(proof); ambiguities[j].append(proof)
                elif proof["decision"] == "match" and proof["strength"] == "explicit":
                    merge(i, j, proof)
        # Compute all weak alternatives before merging, so candidate order cannot
        # hide a second plausible work behind the first accepted title match.
        weak = defaultdict(dict)
        for i, left in enumerate(records):
            for j in range(i + 1, len(records)):
                if find(i) == find(j):
                    continue
                proof = match_records(left, records[j])
                if proof["decision"] == "match" and proof["strength"] == "heuristic":
                    weak[i][find(j)] = (j, proof)
                    weak[j][find(i)] = (i, proof)
        for i, alternatives in weak.items():
            if len(alternatives) > 1:
                ambiguities[i].extend(proof for _, proof in alternatives.values())
        for i, alternatives in weak.items():
            if len(alternatives) == 1 and not ambiguities[i]:
                j, proof = next(iter(alternatives.values()))
                if not ambiguities[j]:
                    merge(i, j, proof)
        groups = defaultdict(list)
        for i in range(len(records)):
            groups[find(i)].append(i)
        identities, mapping = [], {}
        for indices in groups.values():
            group = [records[i] for i in indices]
            ids = defaultdict(set)
            for record in group:
                for kind, values in record.ids.items():
                    ids[kind].update(values)
            canonical = next((f"{kind}:{sorted(ids[kind])[0]}" for kind in ("doi", "arxiv", "openalex", "semantic_scholar") if ids[kind]), stable_id("unresolved", [r.record_id for r in group]))
            # Conflicting records must remain addressable, not share the DOI key.
            ambiguous = [proof for i in indices for proof in ambiguities[i]]
            if ambiguous:
                canonical = stable_id("ambiguous", [r.record_id for r in group])
            proofs = [proof for proof in evidence if proof["left_record_id"] in {r.record_id for r in group} and proof["right_record_id"] in {r.record_id for r in group}]
            status = "ambiguous" if ambiguous else "matched_heuristic" if any(p.get("strength") == "heuristic" for p in proofs) else "resolved" if any(ids.values()) else "unresolved"
            if status == "matched_heuristic" and canonical.startswith("unresolved:"):
                canonical = stable_id("work", [r.record_id for r in group])
            representative = sorted(group, key=lambda r: (-len(r.authors), r.record_id))[0]
            def first(kind):
                return sorted(ids[kind])[0] if ids[kind] else None
            identity = PaperIdentity(canonical, representative.title, normalize_title(representative.title), representative.authors,
                representative.year, first("doi"), first("openalex"), first("semantic_scholar"), first("arxiv"),
                {kind: sorted(values) for kind, values in ids.items() if values}, identity_status=status,
                identity_evidence=[{"rule": "source_record_identifiers", "record_id": r.record_id, "provider": r.provider,
                    "identifiers": {k: sorted(v) for k, v in r.ids.items()}, "related_dois": sorted(r.related_dois)} for r in group] + proofs + ambiguous)
            identities.append(identity)
            for record in group:
                mapping[record.record_id] = canonical
        return ResolutionBatch(sorted(identities, key=lambda p: p.canonical_paper_id), records, mapping)


def deduplicate_relations(edges, resolution):
    """Resolve each endpoint; retain source edges and independent target relations."""
    relations = {}
    for index, edge in enumerate(edges):
        target = edge.get("target_paper_id") or edge.get("Target_Paper_ID")
        citing = edge.get("citing_paper_id") or edge.get("Citing_Paper_ID")
        if not target or not citing:
            raise ValueError("A citation edge requires both target_paper_id and citing_paper_id")
        canonical_target, canonical_citing = resolution.lookup(target), resolution.lookup(citing)
        provider = edge.get("provider") or edge.get("Citation_Source") or "unknown"
        # Unknown endpoints are scoped to their source. Never invent a common work.
        target_key = canonical_target or f"unresolved:{provider}:{target}"
        citing_key = canonical_citing or f"unresolved:{provider}:{citing}"
        key = (target_key, citing_key)
        statuses = {p.canonical_paper_id: p.identity_status for p in resolution.identities}
        relation = relations.setdefault(key, {"relation_id": target_key + "::" + citing_key,
            "target_paper_id": target_key, "citing_paper_id": citing_key,
            "identity_status": ("matched_heuristic" if "matched_heuristic" in {statuses.get(canonical_target), statuses.get(canonical_citing)} else "resolved") if canonical_target and canonical_citing else "unresolved",
            "database_sources": [], "original_edges": []})
        if provider not in relation["database_sources"]:
            relation["database_sources"].append(provider)
        relation["original_edges"].append({"input_index": index, **edge})
    return list(relations.values())
