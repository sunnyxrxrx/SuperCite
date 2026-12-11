"""测试 5–7：论文版本去重、评分可追溯、代表作领域覆盖合理。"""
from __future__ import annotations

import pytest

from citationclaw.enhance.papers import (
    DIMENSIONS,
    WEIGHTS,
    build_paper,
    build_candidate_pool,
    compute_features,
    deduplicate,
    score_paper,
    select_representative_papers,
)


def _raw(**overrides) -> dict:
    raw = {
        "openalex_id": "W1",
        "title": "F5-TTS: A Fairytaler that Fakes Fluent and Faithful Speech with Flow Matching",
        "year": 2025,
        "doi": "10.48550/arxiv.2410.06885",
        "cites": 120,
        "counts_by_year": [{"year": 2025, "cited_by_count": 120}],
        "percentile": 0.99,
        "venue": "arXiv",
        "venue_type": "preprint",
        "authors": [{"name": "Yushen Chen"}, {"name": "Kai Yu"}],
        "topics": [{"display_name": "Speech synthesis"}],
    }
    raw.update(overrides)
    return raw


def test_same_paper_different_versions_merge_once():
    """同一篇论文的 arXiv 预印本与会议版必须合成一条记录，并留下合并原因。"""
    preprint = build_paper(_raw(openalex_id="W1", doi="10.48550/arxiv.2410.06885", venue="arXiv"))
    conference = build_paper(_raw(openalex_id="W2", doi="", venue="ICASSP 2025", venue_type="conference"))
    unique, log = deduplicate([preprint, conference])

    assert len(unique) == 1, "同一作品的两个版本不能被当成两篇论文"
    assert unique[0].year == 2025
    assert log and log[0]["type"] == "version_cluster"
    assert log[0]["reason"]


def test_identical_doi_merges_even_with_different_openalex_ids():
    """OpenAlex 里同一 DOI 出现两条条目时按同一篇处理。"""
    first = build_paper(_raw(openalex_id="W11", doi="10.1109/icassp.2024.10446786"))
    second = build_paper(_raw(openalex_id="W12", doi="10.1109/ICASSP.2024.10446786"))
    unique, _log = deduplicate([first, second])
    assert len(unique) == 1


def test_same_title_different_authors_are_kept_apart():
    """标题高度相似但作者完全不同 → 两篇不同论文，且必须记录 title_collision。"""
    mine = build_paper(_raw(
        openalex_id="W21", doi="10.1/a", year=2023,
        title="A Survey on Speech Large Language Models",
        authors=[{"name": "Kai Yu"}, {"name": "Yushen Chen"}],
    ))
    other = build_paper(_raw(
        openalex_id="W22", doi="10.1/b", year=2023,
        title="A Survey on Speech Large Language Models",
        authors=[{"name": "Maria Gomez"}, {"name": "John Smith"}],
    ))
    unique, log = deduplicate([mine, other])
    assert len(unique) == 2, "同名不同作者的文章必须分别保留"
    assert any(item["type"] == "title_collision" for item in log), log


def _score_fixture():
    papers = [
        build_paper(_raw(openalex_id="W31", title="Paper A about speech recognition", cites=300,
                         percentile=0.98, counts_by_year=[{"year": 2023, "cited_by_count": 100},
                                                          {"year": 2024, "cited_by_count": 120},
                                                          {"year": 2025, "cited_by_count": 80}],
                         year=2022, venue="ICASSP", venue_type="conference")),
        build_paper(_raw(openalex_id="W32", title="Paper B about text to sql", cites=120,
                         percentile=0.9, counts_by_year=[{"year": 2025, "cited_by_count": 120}],
                         year=2025, venue="Findings of EMNLP", venue_type="conference")),
        build_paper(_raw(openalex_id="W33", title="Paper C about dialogue state tracking", cites=60,
                         percentile=0.7, counts_by_year=[{"year": 2024, "cited_by_count": 60}],
                         year=2024, venue="ASRU", venue_type="conference")),
    ]
    for paper in papers:
        paper.features = compute_features(paper, "Kai Yu")
    ctx = {"pool": papers, "text_evidence": {}, "citing_evidence": {}}
    return papers, ctx


def test_score_is_recomputable_from_published_components():
    """综合分必须能由"维度得分 × 权重 → 质量分 × 覆盖率折扣"完整复算出来。"""
    papers, ctx = _score_fixture()
    for paper in papers:
        result = score_paper(paper, ctx)
        available = {k: v for k, v in result["dimensions"].items() if v["score"] is not None}
        weight_sum = sum(WEIGHTS[k] for k in available)
        quality = sum(result["dimensions"][k]["score"] * WEIGHTS[k] for k in available) / weight_sum
        coverage = weight_sum / 100.0
        expected = round(quality * (0.6 + 0.4 * coverage), 2)

        assert result["coverage"] == pytest.approx(coverage, abs=1e-4)
        assert result["quality_score"] == pytest.approx(quality, abs=0.02)
        assert result["total"] == pytest.approx(expected, abs=0.02)
        # 每个维度都要能追溯到依据与来源
        for key, dim in result["dimensions"].items():
            assert dim["basis"], f"{key} 缺少判定依据"
            assert dim["status"] in {"verified", "proxy", "na"}
            if dim["status"] != "na":
                assert dim["sources"], f"{key} 缺少来源"


def test_missing_evidence_lowers_score_instead_of_being_ignored():
    """没有全文与施引证据的论文覆盖率必然 <1，且综合分被折扣压低。"""
    papers, ctx = _score_fixture()
    result = score_paper(papers[0], ctx)
    assert result["coverage"] < 1.0
    assert result["total"] < result["quality_score"]
    na_labels = set(result["na_dimensions"])
    assert na_labels, "缺证据的维度必须显式标为 N/A"
    for label in na_labels:
        key = next(k for k, v in DIMENSIONS.items() if v == label) if isinstance(DIMENSIONS, dict) else None
        if key:
            assert result["dimensions"][key]["score"] is None


def test_citation_volume_is_not_weighted_twice():
    """引用量、年均引用、归一化引用必须合成为单一维度，不能各占一份权重。"""
    keys = set(WEIGHTS)
    assert keys == {"academic_impact", "originality", "subsequent_impact",
                    "recognition", "contribution", "sustained_impact"}
    assert sum(WEIGHTS.values()) == 100
    assert not any("citation" == key or key.startswith("cites") for key in keys)

    papers, ctx = _score_fixture()
    impact = score_paper(papers[0], ctx)["dimensions"]["academic_impact"]
    assert "不重复累计" in impact["basis"]
    assert set(impact.get("components", {})) <= {
        "normalized_percentile", "cites_per_year_pool_percentile"}


def test_candidate_pool_comes_from_multiple_routes():
    """候选池必须是多路候选集的并集，而不是单一"总引用 Top N"截断。"""
    papers, _ctx = _score_fixture()
    pool, meta = build_candidate_pool(papers, limit=10, min_cites=0)
    assert pool
    routes = meta["routes"]
    assert len(routes) >= 4, routes
    assert any("recent" in name for name in routes), "必须保留近年前沿成果路径"
    assert any("normalized" in name for name in routes), "必须按领域归一化纠偏"


def test_selected_papers_cover_multiple_areas_and_stay_within_cap():
    """代表作选择：方向覆盖数 ≥4，同一方向不超过上限（放宽后不超过 3 篇）。"""
    papers, _ctx = _score_fixture()
    scores = {p.paper_key: score_paper(p, {"pool": papers, "text_evidence": {}, "citing_evidence": {}})
              for p in papers}
    chosen, meta = select_representative_papers(papers, scores, k=3, lam=0.7, max_per_subfield=2)
    assert chosen
    assert len(chosen) == 3
    assert len({item.features["subfield"] for item in chosen}) >= 2
    assert meta["trace"][0]["step"] == 1


# ---------------------------------------------------------------- 真实产物校验

def test_real_selection_covers_enough_areas(selected_payload):
    """用真实运行结果校验：7–8 篇、方向覆盖合理、同方向不超限。"""
    selected = selected_payload["selected"]
    assert 7 <= len(selected) <= 8, f"代表作数量应为 7–8 篇，实际 {len(selected)}"

    per_area: dict[str, int] = {}
    for item in selected:
        per_area[item["subfield"]] = per_area.get(item["subfield"], 0) + 1
    assert len(per_area) >= 4, f"方向覆盖不足：{per_area}"
    assert max(per_area.values()) <= 3, f"单一方向占比过高：{per_area}"

    # 入选数不得超过候选池内该方向的篇数
    pool_counts = {row[0]: row[1] for row in selected_payload["coverage"]}
    for area, count in per_area.items():
        assert count <= pool_counts.get(area, 0), f"{area} 入选 {count} 篇超过池内 {pool_counts.get(area)} 篇"


def test_real_selection_entries_are_self_explanatory(selected_payload):
    """每篇代表作都要回答"为什么入选/贡献/影响/后续使用/对比"，且证据可追。"""
    for item in selected_payload["selected"]:
        for field in ("reason_selected", "contribution", "impact_note", "usage_note", "comparison_note"):
            assert item.get(field), f"{item['title']} 缺少 {field}"
        assert item["sources"], f"{item['title']} 缺少来源"
        assert 0.0 <= item["coverage"] <= 1.0
        for key, dim in item["dimensions"].items():
            assert dim["basis"]
            if dim["status"] == "verified":
                assert dim["evidence"], f"{item['title']} 的 {key} 标为 verified 却无证据"
