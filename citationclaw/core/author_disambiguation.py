"""Candidate signatures, S2AND input adaptation and explicit human confirmation."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import random
import re
import unicodedata

from citationclaw.core.s2_client import S2RequestError
from citationclaw.core.scholar_selection import select_publications, validate_selection

PACKAGE_VERSION = "0.51.2"
MODEL_VERSION = "production_model_v1.21"
FEATURE_FIELDS = (
    "title,abstract,year,authors,venue,externalIds,openAccessPdf,citationCount,"
    "influentialCitationCount,url,publicationTypes,embedding.specter_v2"
)


def write_json(path: Path, value) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


def fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()


def normalize_name(value: str) -> str:
    return "".join(re.findall(r"\w+", unicodedata.normalize("NFKC", value).casefold()))


def name_parts(name: str) -> tuple[str, str | None, str]:
    name = unicodedata.normalize("NFKC", name).strip()
    if "," in name:
        last, given = name.split(",", 1)
        parts = given.strip().split()
        return (parts[0] if parts else "", " ".join(parts[1:]) or None, last.strip())
    if re.fullmatch(r"[\u4e00-\u9fff]{2,}", name):
        return name[1:], None, name[0]
    parts = re.findall(r"[^\W_]+(?:['-][^\W_]+)*", name, re.UNICODE)
    if len(parts) < 2:
        return "", None, parts[0] if parts else ""
    return parts[0], " ".join(parts[1:-1]) or None, parts[-1]


def normalize_paper(raw: dict) -> dict:
    if "s2_id" in raw:
        return dict(raw)
    ext = raw.get("externalIds") or {}
    return {
        "s2_id": raw.get("paperId", ""), "title": raw.get("title", ""),
        "year": raw.get("year"), "venue": raw.get("venue", ""),
        **({"abstract": raw.get("abstract") or ""} if "abstract" in raw else {}),
        "cited_by_count": raw.get("citationCount") or 0,
        "influential_citation_count": raw.get("influentialCitationCount") or 0,
        "doi": ext.get("DOI", ""), "arxiv_id": ext.get("ArXiv", ""),
        "pdf_url": (raw.get("openAccessPdf") or {}).get("url", ""),
        "url": raw.get("url", ""), "publication_types": raw.get("publicationTypes") or [],
        "_external_ids": ext, "source": "s2", "sources": ["s2"],
        "authors": [
            {
                "name": author.get("name", ""),
                "s2_id": author.get("authorId", ""),
                "affiliations": author.get("affiliations") or [],
                "affiliation": author.get("affiliation", ""),
            }
            for author in raw.get("authors", [])
        ],
    }


def load_candidates(data, focus_author_id=None, name_variants=()) -> tuple[dict, list[dict]]:
    source = {}
    if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict) and "papers" in data[0]:
        source = {key: value for key, value in data[0].items() if key != "papers"}
        papers = data[0]["papers"]
    elif isinstance(data, dict) and "papers" in data:
        source = {key: value for key, value in data.items() if key != "papers"}
        papers = data["papers"]
    elif isinstance(data, dict) and "publications" in data:
        source = data.get("author") or {}
        papers = data["publications"]
    elif isinstance(data, list):
        papers = data
    else:
        raise ValueError("Candidate file must contain an author batch or a publication list.")
    focus_author_id = str(focus_author_id or source.get("authorId") or "")
    aliases = {normalize_name(name) for name in name_variants}
    if not focus_author_id and not aliases:
        raise ValueError("Specify a focus author ID or name variants for a plain paper list.")
    source = {**source, "focus_author_id": focus_author_id, "raw_paper_count": len(papers)}
    records = {}
    for index, raw in enumerate(papers):
        if not isinstance(raw, dict):
            raise ValueError(f"Candidate {index} is not a paper object.")
        paper = normalize_paper(raw)
        paper_id = str(paper.get("s2_id") or f"missing-paper-{index}")
        matches = []
        for position, author in enumerate(paper.get("authors", [])):
            if (
                focus_author_id and str(author.get("s2_id") or author.get("authorId") or "") == focus_author_id
            ) or (
                not focus_author_id and normalize_name(author.get("name", "")) in aliases
            ):
                matches.append((position, author))
        if not matches:
            records[f"{paper_id}:unresolved"] = {
                "signature_id": f"{paper_id}:unresolved", "paper_id": paper_id,
                "author_position": None, "raw_name": "", "affiliations": [],
                "paper": paper, "unresolved_reason": "focus_signature_not_found",
            }
        for position, author in matches:
            affils = author.get("affiliations") or []
            if author.get("affiliation"):
                affils = [*affils, author["affiliation"]]
            affils = [
                item if isinstance(item, str) else item.get("display_name", item.get("name", ""))
                for item in affils
            ]
            signature_id = f"{paper_id}:{position}"
            records[signature_id] = {
                "signature_id": signature_id, "paper_id": paper_id,
                "author_position": position, "raw_name": author.get("name", ""),
                "affiliations": list(dict.fromkeys(a for a in affils if a)),
                "paper": paper,
                "unresolved_reason": (
                    "missing_paper_id" if not paper.get("s2_id")
                    else "missing_title" if not paper.get("title") else None
                ),
            }
    return source, list(records.values())


def profile_seeds(profile: dict, records: list[dict]) -> list[str]:
    result = []
    for seed in profile.get("known_papers", []):
        seed = {"paper_id": seed} if isinstance(seed, str) else seed
        if not isinstance(seed, dict) or not isinstance(seed.get("paper_id"), str):
            raise ValueError("Known papers must be paper IDs or objects containing paper_id.")
        if seed.get("affiliations") and (
            not isinstance(seed["affiliations"], list) or not all(isinstance(x, str) for x in seed["affiliations"])
        ):
            raise ValueError("Seed affiliations must be a list of strings.")
        matches = [
            record for record in records
            if record["paper_id"] == seed.get("paper_id")
            and (seed.get("author_position") is None or record["author_position"] == seed["author_position"])
            and not record.get("unresolved_reason")
        ]
        if len(matches) != 1:
            raise ValueError(f"Known paper needs exactly one valid author signature: {seed.get('paper_id')}")
        if seed.get("affiliations"):
            # Only an explicitly identified seed receives its supplied affiliation.
            matches[0]["affiliations"] = list(seed["affiliations"])
        result.append(matches[0]["signature_id"])
    return list(dict.fromkeys(result))


def constraints_for(profile: dict, seeds: list[str], records: list[dict]) -> list[dict]:
    ids = {record["signature_id"] for record in records}
    constraints = []
    if seeds:
        for seed in seeds[1:]:
            constraints.append({"a": seeds[0], "b": seed, "relation": "require"})
    for key, relation in (("must_link", "require"), ("cannot_link", "disallow")):
        for pair in profile.get(key, []):
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError(f"{key} must contain pairs of signature IDs.")
            constraints.append({"a": pair[0], "b": pair[1], "relation": relation})
    parents = {key: key for key in ids}

    def root(key):
        while parents[key] != key:
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key

    for pair in constraints:
        if pair["a"] not in ids or pair["b"] not in ids:
            raise ValueError("Constraint signature is not in the candidate dataset.")
        if pair["relation"] == "require":
            parents[root(pair["b"])] = root(pair["a"])
    for pair in constraints:
        if pair["relation"] == "disallow" and root(pair["a"]) == root(pair["b"]):
            raise ValueError("Contradictory require/disallow constraints.")
    return constraints


def sample_records(records, limit, seeds, constraints, random_seed=42):
    if limit < 0:
        raise ValueError("limit must be >= 0; 0 means all candidates.")
    required = set(seeds) | {pair[key] for pair in constraints for key in ("a", "b")}
    mandatory = [r for r in records if r["signature_id"] in required]
    if limit and len(mandatory) > limit:
        raise ValueError("Candidate limit is smaller than the seed/constraint set.")
    other = sorted(
        (r for r in records if r["signature_id"] not in required), key=lambda r: r["signature_id"],
    )
    chosen = mandatory + (
        random.Random(random_seed).sample(other, min(len(other), limit - len(mandatory)))
        if limit else other
    )
    return sorted(chosen, key=lambda r: r["signature_id"])


def valid_embedding(paper):
    embedding = paper.get("embedding") or {}
    vector = embedding.get("vector")
    return (
        embedding.get("model") == "specter_v2" and isinstance(vector, list) and len(vector) == 768
        and all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in vector)
        and any(x != 0 for x in vector)
    )


async def enrich_features(records, client, cache_dir: Path, log, cancel_check=None):
    cache_dir.mkdir(parents=True, exist_ok=True)
    features = {}
    failed_ids = set()
    rate_limited_ids = set()
    pending = []
    for paper_id in dict.fromkeys(r["paper_id"] for r in records if not r.get("unresolved_reason")):
        path = cache_dir / (hashlib.sha256(paper_id.encode()).hexdigest() + ".json")
        try:
            cached = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            cached = None
        if isinstance(cached, dict) and cached.get("paperId") == paper_id and valid_embedding(cached):
            features[paper_id] = cached
        else:
            pending.append(paper_id)
    usable_embeddings = len(features)
    candidate_paper_count = usable_embeddings + len(pending)
    partial_minimum = min(100, (candidate_paper_count + 1) // 2)
    if usable_embeddings:
        log(f"[S2AND features] reusing {usable_embeddings} cached embeddings")
    for start in range(0, len(pending), 50):
        if cancel_check and cancel_check():
            raise InterruptedError("Disambiguation feature fetch cancelled.")
        ids = pending[start:start + 50]
        try:
            rows = await client.get_papers_batch(ids, FEATURE_FIELDS)
        except Exception as error:
            if isinstance(error, S2RequestError):
                if error.status_code == 403:
                    raise
                if error.status_code == 429:
                    if usable_embeddings < partial_minimum:
                        raise S2RequestError(429, f"{error} Only {usable_embeddings}/{candidate_paper_count} "
                                             f"papers have usable embeddings; need {partial_minimum} for partial grouping.") from error
                    rate_limited_ids.update(pending[start:])
                    log(f"[S2AND features] HTTP 429 persisted. Continuing with {usable_embeddings}/"
                        f"{candidate_paper_count} papers with usable embeddings.")
                    break
            detail = str(error) if isinstance(error, S2RequestError) else type(error).__name__
            log(f"[S2AND features] batch failed: {detail}")
            failed_ids.update(ids)
            continue
        for paper_id, row in zip(ids, rows):
            if isinstance(row, dict) and row.get("paperId") == paper_id:
                features[paper_id] = row
                usable_embeddings += valid_embedding(row)
                write_json(cache_dir / (hashlib.sha256(paper_id.encode()).hexdigest() + ".json"), row)
        log(f"[S2AND features] {start + len(ids)}/{len(pending)} checked; "
            f"{usable_embeddings} usable embeddings including cache")
    for record in records:
        feature = features.get(record["paper_id"])
        if not record.get("unresolved_reason") and not (feature and valid_embedding(feature)):
            paper_id = record["paper_id"]
            if paper_id in rate_limited_ids:
                record["unresolved_reason"] = "feature_fetch_rate_limited"
            elif paper_id in failed_ids:
                record["unresolved_reason"] = "feature_fetch_failed"
            else:
                record["unresolved_reason"] = "specter_v2_unavailable"
        if feature and feature.get("abstract") and not record["paper"].get("abstract"):
            record["paper"]["abstract"] = feature["abstract"]
    return features


def build_model_input(records, features, constraints):
    papers, signatures, embeddings, mapping = {}, {}, {}, {}
    eligible = [record for record in records if not record.get("unresolved_reason")]
    local_ids = {paper_id: i for i, paper_id in enumerate(sorted({r["paper_id"] for r in eligible}), 1)}
    for record in eligible:
        raw = features[record["paper_id"]]
        local_id = local_ids[record["paper_id"]]
        key = str(local_id)
        paper = record["paper"]
        papers[key] = {
            "paper_id": local_id, "title": raw.get("title") or paper["title"],
            "abstract": raw.get("abstract"), "year": raw.get("year", paper.get("year")),
            "venue": raw.get("venue") or paper.get("venue") or "",
            "journal_name": "", "references": None,
            "authors": [
                {"position": i, "author_name": author.get("name", "")}
                for i, author in enumerate(paper.get("authors", []))
            ],
        }
        first, middle, last = name_parts(record["raw_name"])
        signatures[record["signature_id"]] = {
            "signature_id": record["signature_id"], "paper_id": local_id, "author_id": None,
            "author_info": {
                "position": record["author_position"], "block": f"{first[:1].lower()} {last.lower()}",
                "first": first, "middle": middle, "last": last, "suffix": None,
                "email": None, "affiliations": record["affiliations"],
            },
        }
        embeddings[key] = raw["embedding"]["vector"]
        mapping[key] = record["paper_id"]
    if any(pair["a"] not in signatures or pair["b"] not in signatures for pair in constraints):
        raise ValueError("A constrained signature is unresolved; obtain its required features first.")
    return {"papers": papers, "signatures": signatures, "embeddings": embeddings,
            "paper_id_mapping": mapping, "constraints": constraints}


def summarize_clusters(clusters, records, profile, seeds):
    by_id = {record["signature_id"]: record for record in records}
    summaries = []
    institution_aliases = {normalize_name(x) for x in profile.get("affiliations", [])}
    for cluster_id, ids in clusters.items():
        members = [by_id[key] for key in ids]
        affiliations = Counter(a for member in members for a in member["affiliations"])
        coauthors = Counter(
            a.get("name", "") for member in members
            for i, a in enumerate(member["paper"].get("authors", [])) if i != member["author_position"]
        )
        titles = sorted(members, key=lambda r: -(r["paper"].get("cited_by_count") or 0))
        years = [m["paper"]["year"] for m in members if isinstance(m["paper"].get("year"), int)]
        summaries.append({
            "cluster_id": cluster_id, "signature_count": len(ids),
            "seed_signature_ids": sorted(set(ids) & set(seeds)),
            "affiliations": affiliations.most_common(10), "coauthors": coauthors.most_common(10),
            "year_range": [min(years), max(years)] if years else None,
            "top_titles": [m["paper"]["title"] for m in titles[:12]],
            "institution_matches": sum(count for name, count in affiliations.items() if normalize_name(name) in institution_aliases),
            "research_directions_for_review": profile.get("research_directions", []),
            "decision": "unresolved",
        })
    return sorted(summaries, key=lambda x: (
        -len(x["seed_signature_ids"]), -x["institution_matches"], -x["signature_count"], x["cluster_id"],
    ))


def confirm_result(result: dict, review: dict, top_n=5):
    if review.get("run_fingerprint") != result["run_fingerprint"]:
        raise ValueError("Review does not belong to this disambiguation run.")
    records = result["records"]
    by_id = {r["signature_id"]: r for r in records}
    clusters = result["clusters"]
    all_papers = {r["paper_id"] for r in records}
    accepted = set()
    accepted_clusters = review.get("accepted_cluster_ids", [])
    if set(accepted_clusters) - set(clusters):
        raise ValueError("Review contains unknown cluster IDs.")
    for key in accepted_clusters:
        accepted.update(clusters[key])
    explicit_accept = set(review.get("accepted_signature_ids", []))
    explicit_reject = set(review.get("rejected_signature_ids", []))
    accept_papers = set(review.get("accepted_paper_ids", []))
    reject_papers = set(review.get("rejected_paper_ids", []))
    if (explicit_accept | explicit_reject) - set(by_id) or (accept_papers | reject_papers) - all_papers:
        raise ValueError("Review contains unknown signature or paper IDs.")
    if explicit_accept & explicit_reject or accept_papers & reject_papers:
        raise ValueError("Review both accepts and rejects the same item.")
    accepted |= explicit_accept
    accepted |= {r["signature_id"] for r in records if r["paper_id"] in accept_papers}
    accepted -= explicit_reject
    accepted -= {r["signature_id"] for r in records if r["paper_id"] in reject_papers}
    if any(by_id[key].get("unresolved_reason") for key in accepted):
        raise ValueError("An unresolved signature cannot be accepted without correcting its input.")
    papers = {by_id[key]["paper_id"]: by_id[key]["paper"] for key in accepted}
    if not papers:
        raise ValueError("No papers explicitly accepted; report generation is not authorized.")
    source_id = result["source"].get("focus_author_id") or review.get("target_author_id")
    name = result.get("profile", {}).get("name") or review.get("target_name") or result["source"].get("name")
    selection = {
        "author": {"authorId": str(source_id or ""), "name": name, "identity_status": "human_confirmed_subset"},
        "filters": {"top_n": top_n, "source": "human_confirmed_s2and_candidates"},
        "selected_publications": select_publications(list(papers.values()), top_n),
        "disambiguation": {
            "run_fingerprint": result["run_fingerprint"], "model": result["model"],
            "confirmed_paper_count": len(papers), "accepted_cluster_ids": accepted_clusters,
        },
    }
    if result.get("feature_coverage"):
        selection["disambiguation"]["feature_coverage"] = result["feature_coverage"]
    for paper in selection["selected_publications"]:
        paper["selection_reason"] += " Author attribution explicitly confirmed in review."
    validate_selection(selection)
    decisions = [
        {
            "signature_id": r["signature_id"], "paper_id": r["paper_id"],
            "decision": "confirmed" if r["signature_id"] in accepted else (
                "rejected" if r["signature_id"] in explicit_reject or r["paper_id"] in reject_papers else "unresolved"
            ),
        }
        for r in records
    ]
    return selection, decisions
