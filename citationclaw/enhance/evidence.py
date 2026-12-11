"""证据层：论文正文证据（PDF）与施引文献证据（复用 Baseline 结果）。

两个来源都是"真实可回查"的：
* 正文证据：从开放获取 PDF 的前几页抽取作者自己写的贡献陈述句，逐字保留。
* 施引证据：直接复用 CitationClaw Baseline 已经通过段落级校验的
  ``scholar_citing_desc.jsonl`` / ``.evidence.jsonl``，不重新调用模型。
"""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from citationclaw.enhance.net import FetchError, HttpCache, http_get

PURPOSE_WEIGHTS = {
    "方法采用": 3.0,
    "实验比较": 2.0,
    "改进扩展": 3.0,
    "背景综述": 1.0,
    "问题提出": 1.5,
    "数据集使用": 2.5,
}

CONTRIBUTION_PATTERNS = (
    r"\bwe propose\b", r"\bwe present\b", r"\bwe introduce\b", r"\bwe develop\b",
    r"\bwe design\b", r"\bwe build\b", r"\bthis paper (?:proposes|presents|introduces)\b",
    r"\bin this (?:paper|work), we\b", r"\bour (?:main )?contributions?\b",
)
NOVELTY_PATTERNS = (
    r"\bfor the first time\b", r"\bthe first (?:work|study|framework|attempt)\b",
    r"\bnovel\b", r"\bunlike (?:prior|previous|existing)\b", r"\bdiffers? from (?:prior|previous)\b",
    r"\bwe are the first\b",
)
ARTIFACT_PATTERNS = (
    r"\bdataset\b", r"\bbenchmark\b", r"\bcorpus\b", r"\btoolkit\b", r"\bopen[- ]source\b",
    r"\bwe (?:will )?release\b", r"\bcode (?:and|is) (?:publicly )?available\b", r"\bpre-?trained model\b",
)
SURVEY_PATTERNS = (r"\bsurvey\b", r"\breview\b", r"\boverview\b", r"\btutorial\b")


def _sentences(text: str) -> list[str]:
    text = re.sub(r"-\n", "", text)
    text = re.sub(r"\s+", " ", text)
    chunks = re.split(r"(?<=[.!?])\s+(?=[A-Z(])", text)
    return [" ".join(chunk.split()) for chunk in chunks if 40 <= len(chunk) <= 400]


def extract_text_from_pdf(path: Path, max_pages: int = 6) -> str:
    try:
        import pymupdf  # type: ignore
    except ImportError:  # pragma: no cover
        try:
            import fitz as pymupdf  # type: ignore
        except ImportError:
            return ""
    try:
        document = pymupdf.open(str(path))
    except Exception:
        return ""
    pages = []
    for index in range(min(max_pages, document.page_count)):
        pages.append(document.load_page(index).get_text("text"))
    document.close()
    return "\n".join(pages)


def download_pdf(url: str, cache_dir: Path, cache: HttpCache | None = None) -> Path | None:
    if not url:
        return None
    cache_dir.mkdir(parents=True, exist_ok=True)
    import hashlib
    name = hashlib.sha256(url.encode()).hexdigest()[:16] + ".pdf"
    target = cache_dir / name
    if target.exists() and target.stat().st_size > 1024:
        return target
    try:
        result = http_get(url, retries=1, timeout=30, cache=None)
    except FetchError:
        return None
    if not result.body.startswith(b"%PDF"):
        return None
    target.write_bytes(result.body)
    return target


def analyze_text(title: str, text: str, pdf_url: str = "") -> dict:
    """从正文抽取贡献陈述并给出"是否有证据"的判断（不含臆造）。"""

    if not text or len(text) < 500:
        return {"available": False, "reason": "正文文本不足 500 字符，无法判定", "pdf_url": pdf_url}
    sentences = _sentences(text[:40000])
    contribution = []
    novelty = []
    artifact = []
    for sentence in sentences:
        lowered = sentence.lower()
        if any(re.search(pattern, lowered) for pattern in CONTRIBUTION_PATTERNS):
            contribution.append(sentence)
        if any(re.search(pattern, lowered) for pattern in NOVELTY_PATTERNS):
            novelty.append(sentence)
        if any(re.search(pattern, lowered) for pattern in ARTIFACT_PATTERNS):
            artifact.append(sentence)
    # 每类只保留前 3 条，避免把整段正文塞进报告
    contribution = contribution[:3]
    novelty = novelty[:3]
    artifact = artifact[:3]
    is_survey = bool(re.search(r"|".join(SURVEY_PATTERNS), (title or "").lower())) or \
        bool(re.search(r"this (?:paper|article) (?:surveys|reviews)", text[:6000].lower()))

    base = 20.0 if contribution else 0.0
    contribution_score = {0: 0.0, 1: 15.0, 2: 24.0}.get(len(contribution), 30.0)
    novelty_score = 25.0 if novelty else 0.0
    artifact_score = 25.0 if artifact else 0.0
    total = min(100.0, base + contribution_score + novelty_score + artifact_score)

    parts = {
        "contribution_statement": {"score": contribution_score, "count": len(contribution)},
        "novelty_marker": {"score": novelty_score, "count": len(novelty)},
        "artifact_output": {"score": artifact_score, "count": len(artifact)},
        "evidence_base": {"score": base},
    }
    basis = (
        f"正文抽取到 {len(contribution)} 条作者自述贡献句、{len(novelty)} 条新颖性表述、"
        f"{len(artifact)} 条数据集/模型/工具产出表述（每类最多取 3 条计入）。"
        "评分只依据逐字引用的正文句子，未使用摘要推断创新点。"
    )
    return {
        "available": True,
        "pdf_url": pdf_url,
        "contribution_quotes": contribution,
        "novelty_quotes": novelty,
        "artifact_quotes": artifact,
        "artifact_markers": bool(artifact),
        "is_survey": is_survey,
        "originality_score": round(total, 2),
        "originality_basis": basis,
        "originality_components": parts,
    }


def load_citing_evidence(baseline_dir: Path | None) -> tuple[dict, dict]:
    """读取 Baseline 的施引描述结果，按目标论文聚合。

    返回 (by_openalex_id, by_title)。
    """

    by_id: dict[str, dict] = {}
    by_title: dict[str, dict] = {}
    if not baseline_dir:
        return by_id, by_title
    path = Path(baseline_dir) / "scholar_citing_desc.jsonl"
    if not path.is_file():
        return by_id, by_title
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue

    groups: dict[str, list[dict]] = {}
    for row in rows:
        target_id = row.get("Target_Paper_ID") or ""
        groups.setdefault(target_id, []).append(row)

    for target_id, items in groups.items():
        relations = []
        for item in items:
            for description in item.get("Citation_Descriptions") or []:
                purpose = description.get("purpose") or "未分类"
                relations.append({
                    "citing_paper": item.get("Paper_Title") or "",
                    "citing_id": item.get("Citing_Paper_ID") or "",
                    "purpose": purpose,
                    "sentiment": description.get("sentiment") or "",
                    "section": description.get("section") or "",
                    "quote": description.get("sentence") or "",
                    "summary": description.get("summary") or "",
                    "source": item.get("pdf_url") or item.get("Paper_Link") or "",
                })
        total_weight = sum(PURPOSE_WEIGHTS.get(rel["purpose"], 1.0) for rel in relations)
        adoption_score = min(100.0, 100.0 * total_weight / 15.0) if relations else 0.0
        level = "high" if total_weight >= 8 else ("medium" if total_weight >= 4 else ("low" if relations else "none"))
        purpose_counts: dict[str, int] = {}
        for rel in relations:
            purpose_counts[rel["purpose"]] = purpose_counts.get(rel["purpose"], 0) + 1
        payload = {
            "relations": len(relations),
            "relation_rows": len(items),
            "purpose_counts": purpose_counts,
            "adoption_score": round(adoption_score, 2),
            "adoption_level": level,
            "summary": (
                f"Baseline 中 {len(items)} 篇施引论文共给出 {len(relations)} 条通过段落级校验的引用证据"
                f"（用途分布：{('、'.join(f'{k} {v} 条' for k, v in purpose_counts.items())) or '无'}）；"
                f"采用强度 {level}"
            ),
            "examples": [
                {
                    "citing_paper": rel["citing_paper"],
                    "purpose": rel["purpose"],
                    "quote": rel["quote"][:240],
                    "summary": rel["summary"][:200],
                }
                for rel in sorted(relations, key=lambda r: -PURPOSE_WEIGHTS.get(r["purpose"], 1.0))[:3]
            ],
            "source": str(path),
            "title": items[0].get("Citing_Paper") or "",
        }
        by_id[target_id] = payload
        title_key = _normalize(items[0].get("Citing_Paper") or "")
        if title_key:
            by_title[title_key] = payload
    return by_id, by_title


def _normalize(value: str) -> str:
    text = unicodedata.normalize("NFKC", value or "").casefold()
    text = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", " ", text)
    return " ".join(text.split())


def lookup_citing_evidence(paper, by_id: dict, by_title: dict) -> dict:
    for openalex_id in paper.openalex_ids:
        key = f"openalex:{openalex_id}"
        if key in by_id:
            return by_id[key]
        if openalex_id in by_id:
            return by_id[openalex_id]
    return by_title.get(_normalize(paper.title), {})
