"""测试 1–2：中英文身份合并正确；相似姓名不被误合并。"""
from __future__ import annotations

import pytest

from citationclaw.enhance.identity import (
    IdentityRecord,
    MergeEdge,
    TargetProfile,
    evaluate_pair,
    resolve_identities,
)

TARGET = TargetProfile(
    canonical_name="Kai Yu",
    name_variants=["俞凯", "Yu Kai", "Yu, Kai", "K. Yu"],
    openalex_id="A5043098653",
    homepage="https://x-lance.sjtu.edu.cn/~kaiyu/",
    affiliations=["Shanghai Jiao Tong University"],
    research_directions=["speech recognition", "spoken language understanding"],
)


def test_english_and_chinese_records_merge_into_one_entity():
    """同一人的英文 OpenAlex 记录、中文主页记录、ORCID 记录应合并为一个实体。"""
    records = [
        IdentityRecord(
            record_id="oa-en", source="openalex", display_name="Kai Yu",
            openalex_id="A5043098653", aliases=["俞凯", "Yu Kai"],
            institutions=["Shanghai Jiao Tong University"],
            topics=["speech recognition"], language="en",
        ),
        IdentityRecord(
            record_id="home-zh", source="homepage", display_name="俞凯",
            homepage="https://x-lance.sjtu.edu.cn/~kaiyu/",
            aliases=["Kai Yu"], institutions=["Shanghai Jiao Tong University"], language="zh",
        ),
        IdentityRecord(
            record_id="orcid", source="orcid", display_name="Yu Kai",
            orcid="0000-0001-9615-3147", institutions=["Shanghai Jiao Tong University"],
        ),
    ]
    target_with_orcid = TargetProfile(**{**TARGET.__dict__, "orcid": "0000-0001-9615-3147"})

    for record in records:
        edge = evaluate_pair(record, target_with_orcid)
        assert edge.decision == "merge", f"{record.record_id} 未被合并：{edge.as_dict()}"

    entities, _edges, stats = resolve_identities(records, target_with_orcid)
    merged_entities = [e for e in entities if e.status == "merged"]
    assert len(merged_entities) == 1
    assert len(merged_entities[0].record_ids) == 3
    # 中英文别名都进入实体别名表，供后续展示与检索（别名项带来源，便于追溯）
    aliases = {item["alias"] if isinstance(item, dict) else item
               for item in merged_entities[0].aliases}
    assert {"Kai Yu", "俞凯"} <= aliases
    assert stats["anchor_merges"] >= 2  # OpenAlex ID 与主页两个锚点


def test_orcid_and_homepage_anchors_produce_explanations():
    """合并必须留下可复核的锚点说明，不能只给一个分数。"""
    record = IdentityRecord(
        record_id="oa-en", source="openalex", display_name="Kai Yu", openalex_id="A5043098653",
    )
    edge = evaluate_pair(record, TARGET)
    assert edge.anchors, "有锚点时必须在 edge.anchors 中记录依据"
    assert any("OpenAlex" in a for a in edge.anchors)


def test_same_name_different_field_is_not_merged():
    """同名但机构、方向完全不同（且带别的 OpenAlex ID）→ 判为不同人，不得合并。"""
    stranger = IdentityRecord(
        record_id="other-kai-yu", source="openalex", display_name="Kai Yu",
        openalex_id="A5000000001",
        institutions=["Tsinghua University"], topics=["computer vision"],
    )
    edge = evaluate_pair(stranger, TARGET)
    assert edge.decision == "distinct", edge.as_dict()
    assert edge.conflicts, "ID 冲突必须被记录，而不是静默丢弃"
    assert edge.confidence == 0.0


def test_same_name_without_evidence_goes_to_review_not_merge():
    """只同名、无非姓名证据（无 ID、无同名机构、无共同作者）→ 待复核，不合并。"""
    lookalike = IdentityRecord(
        record_id="homonym", source="semantic_scholar", display_name="Kai Yu",
        s2_id="", institutions=[], topics=[],
    )
    edge = evaluate_pair(lookalike, TARGET)
    assert edge.decision == "review", edge.as_dict()
    assert "name" in edge.signals
    assert len([k for k in edge.signals if k != "name"]) == 0


def test_name_similarity_alone_cannot_reach_merge_threshold():
    """姓名单项权重必须低于合并阈值：仅凭姓名相似一律不得合并。"""
    from citationclaw.enhance.identity import MERGE_THRESHOLD, NAME_WEIGHT

    assert NAME_WEIGHT < MERGE_THRESHOLD
    probe = IdentityRecord(record_id="x", source="homepage", display_name="Kai Yu")
    edge = evaluate_pair(probe, TARGET)
    assert edge.decision != "merge"
    assert edge.score <= NAME_WEIGHT + 1e-6


def test_resolve_identities_reports_auditable_counts():
    """统计口径必须能区分"合并""待复核""同名不同人"，供报告直接引用。"""
    records = [
        IdentityRecord(record_id="oa", source="openalex", display_name="Kai Yu",
                       openalex_id="A5043098653", institutions=["Shanghai Jiao Tong University"]),
        IdentityRecord(record_id="home", source="homepage", display_name="俞凯",
                       homepage="https://x-lance.sjtu.edu.cn/~kaiyu/"),
        IdentityRecord(record_id="homonym", source="semantic_scholar", display_name="Kai Yu"),
        IdentityRecord(record_id="stranger", source="openalex", display_name="Kai Yu",
                       openalex_id="A5000000009", institutions=["Tsinghua University"],
                       topics=["computer vision"]),
    ]
    entities, edges, stats = resolve_identities(records, TARGET)
    assert stats["records_total"] == 4
    assert stats["merged_records"] == 2
    assert stats["unconfirmed"] == 1
    assert stats["homonyms_rejected"] == 1
    assert stats["persons_after"] == len([e for e in entities if e.status != "distinct"])
    assert all(hasattr(e, "decision") for e in edges)
