"""论文规范化、版本去重、候选池构造、多维评分与代表作选择。

关键立场
--------
* 引用量、年均引用、领域归一化引用高度相关，因此"学术影响力"维度只使用一个复合指标，
  不把三者相加，避免相关性导致的重复计分。
* 任何需要正文证据的维度（原创性、研究贡献）在缺少全文/引文证据时标记 ``na``，
  不按"默认中等"给分；总分按可用维度权重重新归一化，并显式记录覆盖率。
* 代表作选择使用 MMR + 领域多样性约束，既保留高影响力论文，也避免同一主题重复。
"""
from __future__ import annotations

import csv
import json
import math
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

CURRENT_YEAR = datetime.now(timezone.utc).year

DIMENSIONS = [
    ("academic_impact", "学术影响力", 25),
    ("originality", "原创性与创新性", 20),
    ("subsequent_impact", "后续研究影响", 20),
    ("recognition", "学术认可度", 15),
    ("contribution", "研究贡献", 10),
    ("sustained_impact", "持续影响力", 10),
]
WEIGHTS = {key: weight for key, _, weight in DIMENSIONS}
DIMENSION_LABELS = {key: label for key, label, _ in DIMENSIONS}

STOPWORDS = {
    "a", "an", "the", "of", "in", "on", "for", "and", "or", "to", "with", "by", "is", "are",
    "from", "at", "as", "its", "via", "using", "towards", "toward", "into", "we", "our", "this",
    "that", "these", "those", "be", "can", "based", "new", "approach",
}

FLAGSHIP_VENUES = {
    "acl", "emnlp", "naacl", "eacl", "coling", "neurips", "nips", "icml", "iclr", "aaai", "ijcai",
    "cvpr", "iccv", "eccv", "interspeech", "icassp", "asru", "sigdial", "icmi", "wsdm", "kdd",
    "sigir", "www", "mm",
}
STRONG_JOURNALS = {
    "tpami", "taslp", "jstsp", "tacl", "tnnls", "tkde", "tmm", "proc. ieee", "ieee transactions",
    "computational linguistics", "journal of machine learning research", "jmlr", "nature",
    "science", "pnas",
}
GOOD_VENUES = {
    "speech communication", "computer speech & language", "neurocomputing", "pattern recognition",
    "information sciences", "expert systems with applications", "applied sciences", "sensors",
}


def normalize_title(title: str) -> str:
    text = unicodedata.normalize("NFKC", title or "").casefold()
    text = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", " ", text)
    return " ".join(text.split())


def title_tokens(title: str) -> set[str]:
    return {word for word in normalize_title(title).split() if word not in STOPWORDS}


def title_similarity(a: str, b: str) -> float:
    tokens_a, tokens_b = title_tokens(a), title_tokens(b)
    if not tokens_a or not tokens_b:
        return 0.0
    return len(tokens_a & tokens_b) / len(tokens_a | tokens_b)


def extract_arxiv_id(*values: str) -> str:
    for value in values:
        if not value:
            continue
        match = re.search(r"arxiv[:.]?\s*(?:abs/|pdf/)?(\d{4}\.\d{4,5})(v\d+)?", value, flags=re.I)
        if match:
            return match.group(1)
    return ""


def canonical_venue(venue: str) -> str:
    text = normalize_title(venue)
    if not text:
        return "unknown"
    aliases = {
        "proceedings of the conference association for computational linguistics meeting": "ACL",
        "proceedings of the 2023 conference on empirical methods in natural language processing": "EMNLP",
        "interspeech": "Interspeech",
        "icassp": "ICASSP",
        "arxiv": "arXiv",
        "arxiv org": "arXiv",
        "cornell university": "arXiv",
    }
    for key, value in aliases.items():
        if key in text:
            return value
    for token, label in (
        ("association for computational linguistics", "ACL"),
        ("empirical methods in natural language processing", "EMNLP"),
        ("north american chapter", "NAACL"),
        ("international conference on acoustics", "ICASSP"),
        ("interspeech", "Interspeech"),
        ("speech communication", "Speech Communication"),
        ("transactions on audio speech and language processing", "TASLP"),
        ("transactions on pattern analysis", "TPAMI"),
        ("selected topics in signal processing", "JSTSP"),
        ("neural information processing systems", "NeurIPS"),
        ("international conference on machine learning", "ICML"),
        ("learning representations", "ICLR"),
        ("aaai", "AAAI"),
        ("ijcai", "IJCAI"),
        ("arxiv", "arXiv"),
    ):
        if token in text:
            return label
    return venue.strip()[:80]


def venue_tier(venue: str, venue_type: str = "", doi: str = "") -> tuple[str, int]:
    text = normalize_title(venue)
    canonical = canonical_venue(venue)
    canonical_key = canonical.casefold()
    if canonical == "arXiv" or "arxiv" in text or "corr" in text:
        return "preprint", 30
    if not venue:
        # OpenAlex 偶有 venue 缺失，用 DOI 出版社前缀兜底（只用于层级判断，不改写 venue 字段）
        doi = (doi or "").lower()
        if doi.startswith("10.18653"):
            return "flagship", 100
        if doi.startswith("10.21437"):
            return "flagship", 100
        if doi.startswith(("10.1109/icassp", "10.1109/asru", "10.1109/slt")):
            return "flagship", 95
        if doi.startswith("10.48550"):
            return "preprint", 30
        if doi.startswith("10.1109"):
            return "conference", 55
        return "other", 35
    if "findings" in text:  # Findings 类论文集低于主会
        return "strong", 80
    if "language resources and evaluation" in text:
        return "strong", 78
    if canonical_key in FLAGSHIP_VENUES or any(
        re.search(rf"\b{re.escape(name)}\b", text) for name in FLAGSHIP_VENUES
    ):
        return "flagship", 100
    for name in STRONG_JOURNALS:
        if name in text:
            return "strong_journal", 85
    for name in GOOD_VENUES:
        if name in text:
            return "good_journal", 60
    if venue_type == "journal":
        return "journal", 55
    if venue_type == "conference":
        return "conference", 50
    return "other", 35


DOMAIN_RULES = [
    ("speech_synthesis", "语音合成", ("speech synthesis", "text-to-speech", "tts", "vocoder", "flow matching",
                                      "speech generation", "voice conversion")),
    ("speech_recognition", "语音识别", ("speech recognition", "asr", "acoustic model", "keyword spotting",
                                        "speech enhancement", "noise robust")),
    ("speaker", "说话人与声纹", ("speaker verification", "speaker recognition", "speaker embedding", "diarization")),
    ("dialogue", "对话与口语理解", ("dialogue", "spoken language understanding", "slot filling", "pomdp",
                                    "conversational", "gui")),
    ("nlp_semantic", "自然语言与语义解析", ("text-to-sql", "semantic parsing", "text simplification", "nl2sql",
                                            "question answering", "reading comprehension", "language generation")),
    ("llm_eval", "大模型与评测基准", ("benchmark", "evaluation", "llm as", "survey", "review", "evaluating")),
    ("multimodal", "多模态与音频理解", ("multimodal", "multi-modal", "audio", "music", "speech language model",
                                       "omni")),
    ("domain_llm", "领域大模型", ("chemistry", "scientific", "domain-specific")),
]


def domain_label(paper: "Paper") -> str:
    """把 OpenAlex 主题映射成可读的研究方向标签（用于多样性约束与覆盖统计）。

    OpenAlex 的 subfield 粒度过粗（多数语音/NLP 论文都归入 Artificial Intelligence），
    因此这里用"主题名 + 标题 + venue"的关键词规则给出更细的方向标签；匹配不到时退回 OpenAlex 主题名。
    """

    haystack = " ".join([
        (paper.topic or {}).get("name") or "",
        paper.title or "",
        paper.venue or "",
        " ".join((t.get("name") or "") for t in (paper.topics or [])[:3]),
    ]).casefold()
    for key, label, keywords in DOMAIN_RULES:
        if any(keyword in haystack for keyword in keywords):
            return label
    return (paper.topic or {}).get("name") or "未标注"


@dataclass
class Paper:
    paper_key: str
    title: str
    year: int | None
    doi: str = ""
    arxiv_id: str = ""
    venue: str = ""
    venue_type: str = ""
    cites: int = 0
    counts_by_year: list = field(default_factory=list)
    percentile: float | None = None
    in_top_1pct: bool = False
    in_top_10pct: bool = False
    type: str = ""
    authors: list = field(default_factory=list)
    abstract: str = ""
    topic: dict = field(default_factory=dict)
    topics: list = field(default_factory=list)
    pdf_url: str = ""
    landing_url: str = ""
    referenced_works_count: int = 0
    openalex_ids: list = field(default_factory=list)
    duplicates: list = field(default_factory=list)
    dedup_note: str = ""

    # 派生特征（由 features() 填写）
    features: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


def build_paper(raw: dict) -> Paper:
    doi = (raw.get("doi") or "").lower()
    arxiv_id = extract_arxiv_id(doi, raw.get("pdf_url", ""), raw.get("landing_url", ""), raw.get("title", ""))
    authors = raw.get("authors") or []
    paper = Paper(
        paper_key=raw.get("openalex_id") or doi or normalize_title(raw.get("title", ""))[:80],
        title=(raw.get("title") or "").strip(),
        year=raw.get("year"),
        doi=doi,
        arxiv_id=arxiv_id,
        venue=raw.get("venue") or "",
        venue_type=raw.get("venue_type") or "",
        cites=int(raw.get("cites") or 0),
        counts_by_year=sorted(raw.get("counts_by_year") or [], key=lambda x: x.get("year") or 0),
        percentile=raw.get("percentile"),
        in_top_1pct=bool(raw.get("in_top_1pct")),
        in_top_10pct=bool(raw.get("in_top_10pct")),
        type=raw.get("type") or "",
        authors=authors,
        abstract=raw.get("abstract") or "",
        topic=raw.get("topic") or {},
        topics=raw.get("topics") or [],
        pdf_url=raw.get("pdf_url") or "",
        landing_url=raw.get("landing_url") or "",
        referenced_works_count=int(raw.get("referenced_works_count") or 0),
        openalex_ids=[raw.get("openalex_id")] if raw.get("openalex_id") else [],
    )
    return paper


def deduplicate(papers: list[Paper]) -> tuple[list[Paper], list[dict]]:
    """保守去重：DOI / arXiv 一致，或标题高度相似且作者高度重合。

    返回 (canonical_papers, dedup_log)。去重只做"同一个作品的不同版本/重复条目"，
    不做"主题相似"的合并，避免把不同论文当成一篇。
    """

    log: list[dict] = []
    clusters: list[list[Paper]] = []

    def find_cluster(paper: Paper) -> int | None:
        for index, cluster in enumerate(clusters):
            for member in cluster:
                if paper.doi and member.doi and paper.doi == member.doi:
                    return index
                if paper.arxiv_id and member.arxiv_id and paper.arxiv_id == member.arxiv_id:
                    return index
                similarity = title_similarity(paper.title, member.title)
                if similarity >= 0.90:
                    overlap = _author_overlap(paper, member)
                    year_gap = abs((paper.year or 0) - (member.year or 0))
                    both_have_authors = bool(paper.authors) and bool(member.authors)
                    # 作者重合是最强证据；年份接近只在"至少一侧拿不到作者"时才可作替代证据，
                    # 否则两篇同名但作者不同的论文（不同团队同年发同名数据集/综述）会被误并。
                    if overlap >= 0.5 or (year_gap <= 1 and not both_have_authors):
                        return index
                    log.append({
                        "type": "title_collision",
                        "detail": "标题高度相似但作者重合度低，按不同论文保留",
                        "titles": [pap.title for pap in (paper, member)],
                        "similarity": round(similarity, 3),
                        "author_overlap": round(overlap, 3),
                    })
        return None

    for paper in sorted(papers, key=lambda p: -(p.cites or 0)):
        index = find_cluster(paper)
        if index is None:
            clusters.append([paper])
        else:
            clusters[index].append(paper)

    canonical: list[Paper] = []
    for cluster in clusters:
        if len(cluster) == 1:
            canonical.append(cluster[0])
            continue
        best = max(cluster, key=lambda p: (
            _venue_rank(p), p.cites, -(p.year or 9999),
        ))
        duplicates = []
        for member in cluster:
            if member is best:
                continue
            duplicates.append({
                "paper_id": member.paper_key,
                "title": member.title,
                "year": member.year,
                "venue": member.venue,
                "doi": member.doi,
                "cites": member.cites,
            })
        best.duplicates = duplicates
        best.openalex_ids = list(dict.fromkeys(best.openalex_ids + [m.paper_key for m in cluster if m is not best]))
        best.dedup_note = _dedup_note(best, duplicates)
        log.append({
            "type": "version_cluster",
            "kept": {"title": best.title, "year": best.year, "venue": best.venue, "doi": best.doi},
            "merged": [d["title"] for d in duplicates],
            "reason": best.dedup_note,
        })
        canonical.append(best)
    canonical.sort(key=lambda p: (-(p.cites or 0), -(p.year or 0)))
    return canonical, log


def _venue_rank(paper: Paper) -> int:
    tier, score = venue_tier(paper.venue, paper.venue_type, paper.doi)
    return {"flagship": 5, "strong": 4, "strong_journal": 4, "good_journal": 3, "journal": 2,
            "conference": 2, "other": 1, "preprint": 0}.get(tier, 1)


def _author_overlap(left: Paper, right: Paper) -> float:
    names_a = {normalize_title(a.get("name") or a.get("raw_name") or "") for a in left.authors} - {""}
    names_b = {normalize_title(a.get("name") or a.get("raw_name") or "") for a in right.authors} - {""}
    if not names_a or not names_b:
        return 0.0
    return len(names_a & names_b) / min(len(names_a), len(names_b))


def _dedup_note(best: Paper, duplicates: list[dict]) -> str:
    if not duplicates:
        return ""
    reasons = []
    if best.doi:
        reasons.append(f"保留 DOI {best.doi}")
    if best.arxiv_id:
        reasons.append(f"arXiv {best.arxiv_id}")
    kinds = {d["venue"] for d in duplicates}
    if any("arXiv" in (k or "") or "CoRR" in (k or "") for k in kinds):
        reasons.append("合并预印本版本")
    return "；".join(reasons) + f"；合并 {len(duplicates)} 条重复/版本记录"


def compute_features(paper: Paper, focus_name: str = "") -> dict:
    age_years = max(0.5, (CURRENT_YEAR - (paper.year or CURRENT_YEAR)) + 0.5)
    counts = {int(item.get("year")): int(item.get("cited_by_count") or 0) for item in paper.counts_by_year or []}
    recent_years = [CURRENT_YEAR - 1, CURRENT_YEAR - 2, CURRENT_YEAR - 3]
    recent3 = sum(counts.get(year, 0) for year in recent_years)
    active_years = len([1 for year, value in counts.items() if value > 0])
    persistence = min(1.0, active_years / max(1.0, age_years))
    role = _author_role(paper, focus_name)
    tier, venue_score = venue_tier(paper.venue, paper.venue_type, paper.doi)
    features = {
        "cites": paper.cites,
        "age_years": round(age_years, 2),
        "cites_per_year": round(paper.cites / age_years, 2),
        "recent3": recent3,
        "recent_share": round(recent3 / paper.cites, 4) if paper.cites else 0.0,
        "active_years": active_years,
        "persistence": round(persistence, 4),
        "percentile": paper.percentile,
        "in_top_1pct": paper.in_top_1pct,
        "in_top_10pct": paper.in_top_10pct,
        "venue_tier": tier,
        "venue_score": venue_score,
        "authors": len(paper.authors),
        "role": role,
        "type": paper.type,
        "has_abstract": bool(paper.abstract),
        "subfield": domain_label(paper),
        "openalex_subfield": (paper.topic or {}).get("subfield") or "未标注",
        "field": (paper.topic or {}).get("field") or "未标注",
        "topic": (paper.topic or {}).get("name") or "未标注",
    }
    paper.features = features
    return features


def _author_role(paper: Paper, focus_name: str) -> str:
    if not focus_name:
        return "unknown"
    target = normalize_title(focus_name)
    positions = []
    for index, author in enumerate(paper.authors):
        names = {normalize_title(author.get("name") or ""), normalize_title(author.get("raw_name") or "")}
        if target in names:
            positions.append((index, author))
    if not positions:
        return "not_listed"
    index, author = positions[0]
    if index == 0:
        return "first"
    if index == len(paper.authors) - 1:
        return "last"
    if index >= len(paper.authors) - 2:
        return "senior"
    return "corresponding" if author.get("is_corresponding") else "middle"


# ---------------------------------------------------------------------------
# 候选池
# ---------------------------------------------------------------------------

POOL_ROUTES = [
    ("R1_top_cited", "总引用量前 15", 15),
    ("R2_velocity", "年均引用前 12（发表满 1 年）", 12),
    ("R3_normalized", "领域归一化引用前 12", 12),
    ("R4_recent", "近 4 年高被引前 8", 8),
    ("R5_venue", "各主要发表venue最高被引前 10", 10),
    ("R6_sustained", "近 3 年仍在被引前 8", 8),
]


def build_candidate_pool(papers: list[Paper], limit: int = 30, min_cites: int = 15) -> tuple[list[Paper], dict]:
    routes: dict[str, list[str]] = {}
    selected: dict[str, set] = {}
    papers = [p for p in papers if p.cites >= min_cites]

    def add(route: str, items: list[Paper]) -> None:
        routes[route] = [p.paper_key for p in items]
        for paper in items:
            selected.setdefault(paper.paper_key, set()).add(route)

    add("R1_top_cited", sorted(papers, key=lambda p: -p.cites)[:15])
    velocity_pool = [p for p in papers if (p.year or CURRENT_YEAR) <= CURRENT_YEAR - 1 and p.cites > 0]
    add("R2_velocity", sorted(velocity_pool, key=lambda p: -p.features["cites_per_year"])[:12])
    normalized_pool = [p for p in papers if p.percentile is not None]
    add("R3_normalized", sorted(normalized_pool, key=lambda p: -(p.percentile or 0))[:12])
    add("R4_recent", sorted([p for p in papers if (p.year or 0) >= CURRENT_YEAR - 4], key=lambda p: -p.cites)[:8])

    by_venue: dict[str, Paper] = {}
    for paper in sorted(papers, key=lambda p: -p.cites):
        venue = canonical_venue(paper.venue)
        if venue == "arXiv":
            continue
        by_venue.setdefault(venue, paper)
    add("R5_venue", list(by_venue.values())[:10])

    add("R6_sustained", sorted(
        [p for p in papers if p.cites >= 20 and p.features["persistence"] >= 0.3],
        key=lambda p: -p.features["recent3"],
    )[:8])

    pool_ids = list(selected)
    pool = [p for p in papers if p.paper_key in selected]
    if len(pool) > limit:
        pool = sorted(pool, key=lambda p: -p.cites)[:limit]
    for paper in pool:
        paper.features["routes"] = sorted(selected[paper.paper_key])
    return pool, {"routes": routes, "pool_size": len(pool), "min_cites": min_cites,
                  "eligible_papers": len(papers),
                  "route_definitions": {key: label for key, label, _ in POOL_ROUTES}}


# ---------------------------------------------------------------------------
# 评分
# ---------------------------------------------------------------------------

def percentile_rank(values: list[float], value: float) -> float:
    if not values:
        return 0.0
    below = sum(1 for item in values if item < value)
    equal = sum(1 for item in values if item == value)
    return (below + 0.5 * equal) / len(values)


def _dimension(key: str, score: float | None, basis: str, evidence: list, sources: list,
               status: str = "proxy", confidence: float = 0.7, components: dict | None = None) -> dict:
    return {
        "key": key,
        "label": DIMENSION_LABELS[key],
        "weight": WEIGHTS[key],
        "score": None if score is None else round(score, 2),
        "basis": basis,
        "evidence": evidence,
        "sources": sources,
        "status": status,
        "confidence": round(confidence, 2),
        "components": components or {},
    }


def score_paper(paper: Paper, ctx: dict) -> dict:
    features = paper.features
    pool = ctx["pool"]
    pool_cpy = [p.features["cites_per_year"] for p in pool]
    pool_persist = [p.features["persistence"] for p in pool]
    pool_recent = [p.features["recent_share"] for p in pool]
    text_evidence = ctx.get("text_evidence", {}).get(paper.paper_key, {})
    citing_evidence = ctx.get("citing_evidence", {}).get(paper.paper_key, {})
    sources = [f"OpenAlex {', '.join(paper.openalex_ids) or paper.paper_key}"]
    if paper.doi:
        sources.append(f"https://doi.org/{paper.doi}")

    dims = {}

    # 1. 学术影响力：单一复合指标（归一化百分位 60% + 池内年均引用分位 40%）
    norm_component = (paper.percentile * 100) if paper.percentile is not None else \
        percentile_rank([p.cites for p in pool], paper.cites) * 100
    cpy_component = percentile_rank(pool_cpy, features["cites_per_year"]) * 100
    impact = 0.6 * norm_component + 0.4 * cpy_component
    dims["academic_impact"] = _dimension(
        "academic_impact", impact,
        basis=(
            f"领域归一化引用百分位 {paper.percentile if paper.percentile is not None else 'N/A'}"
            f"（OpenAlex citation_normalized_percentile，已按发表年与领域归一化）；"
            f"年均引用 {features['cites_per_year']}，池内分位 {round(cpy_component, 1)}。"
            "引用量/年均/归一化引用存在强相关，故合成为单一复合指标，不重复累计。"
        ),
        evidence=[f"总被引 {paper.cites}", f"发表年 {paper.year}", f"年均引用 {features['cites_per_year']}"],
        sources=sources, status="verified", confidence=0.9,
        components={"normalized_percentile": paper.percentile, "cites_per_year_pool_percentile": round(cpy_component, 1)},
    )

    # 2. 原创性与创新性：需要正文证据
    if text_evidence.get("available"):
        dims["originality"] = _dimension(
            "originality", text_evidence["originality_score"],
            basis=text_evidence["originality_basis"],
            evidence=text_evidence.get("contribution_quotes", [])[:4],
            sources=[text_evidence.get("pdf_url") or ""] + sources, status="verified", confidence=0.8,
            components=text_evidence.get("originality_components", {}),
        )
    else:
        dims["originality"] = _dimension(
            "originality", None,
            basis=f"缺少正文证据（{text_evidence.get('reason') or '未取得全文'}），按 N/A 处理，不补分。",
            evidence=[], sources=sources, status="na", confidence=0.0,
        )

    # 3. 后续研究影响
    sub_scores: dict[str, float] = {}
    sub_weights: dict[str, float] = {}
    if citing_evidence.get("relations"):
        sub_scores["adoption"] = citing_evidence["adoption_score"]
        sub_weights["adoption"] = 0.55
    sub_scores["recent"] = percentile_rank(pool_recent, features["recent_share"]) * 100
    sub_weights["recent"] = 0.45
    subsequent = sum(sub_scores[k] * sub_weights[k] for k in sub_scores) / sum(sub_weights.values())
    basis = []
    if citing_evidence.get("relations"):
        basis.append(citing_evidence["summary"])
    else:
        basis.append("本轮未取得该论文的施引正文证据，仅使用近 3 年被引占比作为代理指标")
    basis.append(f"近 3 年被引占总量 {round(features['recent_share'] * 100, 1)}%（池内分位 {round(percentile_rank(pool_recent, features['recent_share']) * 100, 1)}）")
    dims["subsequent_impact"] = _dimension(
        "subsequent_impact", subsequent, basis="；".join(basis),
        evidence=citing_evidence.get("examples", [])[:3],
        sources=sources + [citing_evidence.get("source", "")],
        status="verified" if citing_evidence.get("relations") else "proxy",
        confidence=0.85 if citing_evidence.get("relations") else 0.55,
        components={"adoption_score": citing_evidence.get("adoption_score"), "recent_share": features["recent_share"]},
    )

    # 4. 学术认可度
    tier, venue_score = features["venue_tier"], features["venue_score"]
    recognition = venue_score
    recognition += 10 if paper.in_top_1pct else (5 if paper.in_top_10pct else 0)
    recognition += 10 if features["role"] in {"last", "senior", "corresponding"} else (5 if features["role"] == "first" else 0)
    dims["recognition"] = _dimension(
        "recognition", min(100, recognition),
        basis=(
            f"发表venue {paper.venue or '未标注'}（{tier}，基准分 {venue_score}）；"
            f"被引进入全球前 {'1%' if paper.in_top_1pct else ('10%' if paper.in_top_10pct else '未进入前 10%')}；"
            f"署名角色 {features['role'] if features['role'] != 'not_listed' else '未在作者列表定位'}。"
            "未检索到最佳论文奖等额外认可证据，相关加分记为 N/A 而非默认给分。"
        ),
        evidence=[f"venue: {paper.venue}", f"venue_tier: {tier}"],
        sources=sources, status="proxy", confidence=0.7,
        components={"venue_score": venue_score, "top_percentile_bonus": 10 if paper.in_top_1pct else 0},
    )

    # 5. 研究贡献
    contribution_parts: dict[str, float] = {}
    if text_evidence.get("available"):
        contribution_parts["artifact"] = 40.0 if text_evidence.get("artifact_markers") else 0.0
    if citing_evidence.get("relations"):
        contribution_parts["adoption"] = 40.0 if citing_evidence.get("adoption_level") in {"high", "medium"} else 15.0
    if text_evidence.get("is_survey"):
        contribution_parts["survey"] = 20.0
    if contribution_parts:
        dims["contribution"] = _dimension(
            "contribution", min(100, sum(contribution_parts.values())),
            basis=(
                "研究贡献由可核验证据组成："
                + ("正文中声明的数据集/模型/工具产出；" if "artifact" in contribution_parts else "")
                + ("施引文献中作为方法/基线被采用；" if "adoption" in contribution_parts else "")
                + ("综述/教程类系统性贡献。" if "survey" in contribution_parts else "")
            ),
            evidence=(text_evidence.get("artifact_quotes", [])[:2] + citing_evidence.get("examples", [])[:2]),
            sources=sources, status="verified", confidence=0.75, components=contribution_parts,
        )
    else:
        dims["contribution"] = _dimension(
            "contribution", None,
            basis="既无正文产出证据，也无施引采用证据，按 N/A 处理。",
            evidence=[], sources=sources, status="na", confidence=0.0,
        )

    # 6. 持续影响力
    sustained = (
        50 * features["persistence"]
        + 30 * percentile_rank(pool_recent, features["recent_share"])
        + (20 if _cited_last_year(paper) else 0)
    )
    dims["sustained_impact"] = _dimension(
        "sustained_impact", sustained,
        basis=(
            f"有引用记录的年份占比 {round(features['persistence'] * 100, 1)}%（{features['active_years']} 年 / "
            f"{features['age_years']} 年）；近 3 年被引占比 {round(features['recent_share'] * 100, 1)}%；"
            f"{'近一年' if _cited_last_year(paper) else '近一年无'}新增引用。"
        ),
        evidence=[f"counts_by_year: {paper.counts_by_year[-3:]}"],
        sources=sources, status="verified", confidence=0.85,
        components={"persistence": features["persistence"], "recent_share": features["recent_share"]},
    )

    available = {k: v for k, v in dims.items() if v["score"] is not None}
    weight_sum = sum(WEIGHTS[k] for k in available)
    quality = sum(dims[k]["score"] * WEIGHTS[k] for k in available) / weight_sum if weight_sum else 0.0
    coverage = weight_sum / 100.0
    # 证据覆盖率惩罚：把 N/A 维度当"不扣分"会让缺证据的论文凭空白拿高分，
    # 因此综合分 = 质量分 × (0.6 + 0.4 × 覆盖率)，覆盖率越低折扣越大。
    total = quality * (0.6 + 0.4 * coverage)
    confidence = sum(dims[k]["confidence"] * WEIGHTS[k] for k in available) / weight_sum if weight_sum else 0.0
    return {
        "paper_key": paper.paper_key,
        "title": paper.title,
        "year": paper.year,
        "venue": paper.venue,
        "total": round(total, 2),
        "quality_score": round(quality, 2),
        "coverage": round(coverage, 4),
        "confidence": round(confidence, 3),
        "dimensions": dims,
        "na_dimensions": [DIMENSION_LABELS[k] for k in WEIGHTS if k not in available],
    }


def _cited_last_year(paper: Paper) -> bool:
    for item in paper.counts_by_year or []:
        if int(item.get("year") or 0) >= CURRENT_YEAR - 1 and int(item.get("cited_by_count") or 0) > 0:
            return True
    return False


# ---------------------------------------------------------------------------
# MMR 选择
# ---------------------------------------------------------------------------

def _tfidf_matrix(papers: list[Paper]):
    from sklearn.feature_extraction.text import TfidfVectorizer
    texts = [f"{p.title} {p.abstract}" for p in papers]
    vectorizer = TfidfVectorizer(max_features=4000, stop_words="english", sublinear_tf=True)
    matrix = vectorizer.fit_transform(texts)
    return matrix


def _cosine(matrix, i: int, j: int) -> float:
    from sklearn.metrics.pairwise import cosine_similarity
    if i == j:
        return 1.0
    return float(cosine_similarity(matrix[i], matrix[j])[0][0])


def select_representative_papers(
    pool: list[Paper], scores: dict, *, k: int = 8, lam: float = 0.65, max_per_subfield: int = 2,
) -> tuple[list[dict], dict]:
    matrix = _tfidf_matrix(pool)
    index_of = {paper.paper_key: i for i, paper in enumerate(pool)}
    relevance = {p.paper_key: scores[p.paper_key]["total"] / 100.0 for p in pool}
    chosen: list[str] = []
    trace: list[dict] = []
    subfield_count: dict[str, int] = {}

    ranked = sorted(pool, key=lambda p: -relevance[p.paper_key])
    first = ranked[0]
    chosen.append(first.paper_key)
    subfield_count[first.features["subfield"]] = 1
    trace.append({"step": 1, "picked": first.paper_key, "title": first.title,
                  "reason": "池内综合评分最高，作为多样性选择的起点", "mmr": None})

    def fill_up(cap: int) -> None:
        while len(chosen) < k:
            best = None
            for paper in pool:
                if paper.paper_key in chosen:
                    continue
                subfield = paper.features["subfield"]
                if subfield_count.get(subfield, 0) >= cap:
                    continue
                max_sim = max(
                    (_cosine(matrix, index_of[paper.paper_key], index_of[key]) for key in chosen), default=0.0,
                )
                mmr = lam * relevance[paper.paper_key] - (1 - lam) * max_sim
                if best is None or mmr > best[0]:
                    best = (mmr, paper, max_sim)
            if best is None:
                return
            mmr, paper, max_sim = best
            chosen.append(paper.paper_key)
            subfield_count[paper.features["subfield"]] = subfield_count.get(paper.features["subfield"], 0) + 1
            trace.append({
                "step": len(chosen), "picked": paper.paper_key, "title": paper.title,
                "reason": f"MMR={round(mmr, 3)}（相关性 {round(relevance[paper.paper_key], 3)}，"
                          f"与已选最大相似度 {round(max_sim, 3)}，同领域上限 {cap}）",
                "mmr": round(mmr, 3), "max_similarity": round(max_sim, 3),
            })

    cap = max(1, max_per_subfield)
    fill_up(cap)
    # 候选池领域过窄时逐步放宽同领域上限，保证最终篇数达到要求（仍受 MMR 多样性约束）
    while len(chosen) < k and cap < len(pool):
        cap += 1
        fill_up(cap)
        if cap > max_per_subfield + 3:
            break

    picked = [p for p in pool if p.paper_key in chosen]
    constraints = _check_constraints(pool, picked)
    if not constraints["recent_included"]:
        replacement = _best_for_constraint(pool, picked, "recent")
        if replacement:
            picked = _swap(picked, replacement, chosen)
            constraints = _check_constraints(pool, picked)
            trace.append({"step": "constraint_fix", "picked": replacement.paper_key,
                          "reason": "补充近年成果，避免代表作全部集中在早期"})
    if not constraints["classic_included"]:
        replacement = _best_for_constraint(pool, picked, "classic")
        if replacement:
            picked = _swap(picked, replacement, chosen)
            constraints = _check_constraints(pool, picked)
            trace.append({"step": "constraint_fix", "picked": replacement.paper_key,
                          "reason": "补充早期经典成果"})

    subfields = {p.features["subfield"] for p in picked}
    return picked, {
        "trace": trace,
        "constraints": {**constraints, "distinct_subfields": len(subfields),
                        "subfields": sorted(subfields)},
        "lambda": lam, "k": len(picked),
    }


def _check_constraints(pool: list[Paper], picked: list[Paper]) -> dict:
    years = [p.year or 0 for p in picked]
    return {
        "recent_included": any(year >= CURRENT_YEAR - 4 for year in years),
        "classic_included": any(0 < year <= CURRENT_YEAR - 10 for year in years),
        "distinct_subfields_ok": len({p.features["subfield"] for p in picked}) >= 3,
    }


def _best_for_constraint(pool: list[Paper], picked: list[Paper], kind: str) -> Paper | None:
    chosen_ids = {p.paper_key for p in picked}
    candidates = []
    for paper in pool:
        if paper.paper_key in chosen_ids:
            continue
        year = paper.year or 0
        if kind == "recent" and year < CURRENT_YEAR - 3:
            continue
        if kind == "classic" and not (0 < year <= CURRENT_YEAR - 10):
            continue
        candidates.append(paper)
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.cites)


def _swap(picked: list[Paper], better: Paper, chosen: list[str]) -> list[Paper]:
    ordered = sorted(picked, key=lambda p: -p.cites)
    removed = ordered[-1]
    result = [p for p in picked if p.paper_key != removed.paper_key] + [better]
    chosen[:] = [p.paper_key for p in result]
    return result


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

PAPER_COLUMNS = [
    "paper_key", "title", "year", "venue", "doi", "arxiv_id", "cites", "cites_per_year",
    "percentile", "in_top_1pct", "recent3", "recent_share", "persistence", "venue_tier",
    "subfield", "topic", "role", "authors", "type", "doi_url", "pdf_url", "duplicate_count", "dedup_note",
]

SCORE_COLUMNS = ["paper_key", "title", "year", "subfield", "total", "coverage", "confidence",
                 "rank_in_pool"] + [f"score_{key}" for key, _, _ in DIMENSIONS] + ["na_dimensions", "notes"]


def paper_row(paper: Paper) -> dict:
    features = paper.features
    return {
        "paper_key": paper.paper_key,
        "title": paper.title,
        "year": paper.year,
        "venue": paper.venue,
        "doi": paper.doi,
        "arxiv_id": paper.arxiv_id,
        "cites": paper.cites,
        "cites_per_year": features.get("cites_per_year"),
        "percentile": paper.percentile,
        "in_top_1pct": paper.in_top_1pct,
        "recent3": features.get("recent3"),
        "recent_share": features.get("recent_share"),
        "persistence": features.get("persistence"),
        "venue_tier": features.get("venue_tier"),
        "subfield": features.get("subfield"),
        "topic": features.get("topic"),
        "role": features.get("role"),
        "authors": features.get("authors"),
        "type": paper.type,
        "doi_url": f"https://doi.org/{paper.doi}" if paper.doi else "",
        "pdf_url": paper.pdf_url,
        "duplicate_count": len(paper.duplicates),
        "dedup_note": paper.dedup_note,
    }


def write_csv_rows(path: Path, rows: list[dict], columns: list[str]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: _csv(row.get(key)) for key in columns})


def _csv(value):
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return "" if value is None else value


def score_row(score: dict, rank: int) -> dict:
    row = {
        "paper_key": score["paper_key"],
        "title": score["title"],
        "year": score["year"],
        "subfield": None,
        "total": score["total"],
        "coverage": score["coverage"],
        "confidence": score["confidence"],
        "rank_in_pool": rank,
        "na_dimensions": score["na_dimensions"],
        "notes": "",
    }
    for key, _, _ in DIMENSIONS:
        row[f"score_{key}"] = score["dimensions"][key]["score"]
    return row


def write_json(path: Path, payload) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
