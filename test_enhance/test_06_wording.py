"""表述修补与 dashboard 注入的回归测试。"""
from __future__ import annotations

from copy import deepcopy

import pytest
from bs4 import BeautifulSoup

from citationclaw.enhance import wording


def _identity_payload() -> dict:
    return {
        "schema_version": "1.2",
        "generated_at": "2026-12-11T10:53:55+0800",
        "target": {
            "canonical_name": "Kai Yu",
            "name_variants": ["俞凯"],
            "orcid": "0000-0002-7102-9826",
            "openalex_id": "A5043098653",
            "affiliations": ["Shanghai Jiao Tong University"],
        },
        "entities": [{
            "entity_id": "SE-1",
            "canonical_name": "Kai Yu",
            "aliases": [{"alias": "Kai Yu"}, {"alias": "俞凯"}, {"alias": "K. Yu"}],
        }],
        "positions": [
            {"category": "current_position", "title": "Professor",
             "institution": "Shanghai Jiao Tong University", "status": "current",
             "start_year": None, "end_year": None, "source_url": "https://x-lance.sjtu.edu.cn/~kaiyu/",
             "evidence_quote": "He is a professor at SJTU."},
            {"category": "current_position", "title": "Distinguished Professor",
             "institution": "Shanghai Jiao Tong University", "status": "current",
             "start_year": None, "end_year": None, "source_url": "https://x-lance.sjtu.edu.cn/~kaiyu/",
             "evidence_quote": "Distinguished Professor at SJTU."},
            {"category": "award", "title": "Paper Award", "institution": "",
             "status": "unverified", "start_year": None, "end_year": None,
             "source_url": "https://x-lance.sjtu.edu.cn/~kaiyu/",
             "evidence_quote": "ISCA Computer Speech and Language Best Paper Award"},
            {"category": "service_role", "title": "General Chair", "institution": "",
             "status": "current", "start_year": 2025, "end_year": None,
             "source_url": "https://x-lance.sjtu.edu.cn/~kaiyu/",
             "evidence_quote": "General Chair of ICASSP 2025 Satellite Event in Suzhou"},
            {"category": "education", "title": "PhD", "institution": "Shanghai Jiao Tong University",
             "status": "former", "start_year": None, "end_year": None,
             "source_url": "https://x-lance.sjtu.edu.cn/~kaiyu/",
             "evidence_quote": "We are looking for self-motivated PhD/master students."},
            {"category": "education", "title": "PhD", "institution": "University of Cambridge",
             "status": "former", "start_year": 2006, "end_year": None,
             "source_url": "https://x-lance.sjtu.edu.cn/~kaiyu/",
             "evidence_quote": "I obtained my PhD at Cambridge University in 2006."},
        ],
        "tier": {"tier": "A", "label": "院士 / 重要国际学术组织 Fellow",
                 "evidence": [{"rule": "IEEE Fellow"}, {"rule": "ISCA Fellow"}]},
        "statistics": {"persons_before": 9, "persons_after": 3, "merged_records": 7,
                       "homonyms_rejected": 84, "unconfirmed": 2, "position_conflicts": 0,
                       "verification_source_coverage": 1.0},
        "source_status": [
            {"source": "openalex.author", "ok": True, "detail": "540 works"},
            {"source": "orcid", "ok": True, "detail": "3 employments"},
            {"source": "homepage.en", "ok": True, "detail": "13320 chars"},
        ],
    }


def _papers_doc() -> dict:
    return {
        "summary": {"raw_works": 487, "unique_works": 470, "merged_records": 17,
                    "pool_size": 25, "text_evidence_available": 14, "citing_evidence_covered": 16},
        "selected": [
            {"title": "Paper B", "year": 2021, "subfield": "语音识别", "total": 70.1,
             "cites": 100, "coverage": 1.0},
            {"title": "Paper A", "year": 2024, "subfield": "语音合成", "total": 88.8,
             "cites": 50, "coverage": 0.8},
        ],
        "coverage": [["语音识别", 10, 1, ""], ["语音合成", 1, 1, ""]],
    }


@pytest.mark.parametrize("quote,expected", [
    ("ISCA Computer Speech and Language Best Paper Award", "Best Paper Award"),
    ("IEEE SLT Best Paper Award", "Best Paper Award"),
])
def test_polish_restores_award_name(quote: str, expected: str) -> None:
    """奖项标题泛化为 Paper Award 时按原文还原。"""
    records, log = wording.polish_positions(
        [{"category": "award", "title": "Paper Award", "institution": "",
          "status": "unverified", "evidence_quote": quote}]
    )
    assert records[0]["title"] == expected
    assert any(item["rule"] == "restore_award_name" for item in log)


def test_polish_drops_recruitment_as_education() -> None:
    """招生语句不是本人的教育经历，整条剔除并留痕。"""
    records, log = wording.polish_positions([{
        "category": "education", "title": "PhD", "institution": "Shanghai Jiao Tong University",
        "status": "former", "evidence_quote": "We are looking for PhD students.",
    }])
    assert records == []
    assert log[0]["rule"] == "drop_recruitment_as_education"
    assert log[0]["action"] == "drop"


def test_polish_recovers_host_of_chair() -> None:
    """主席任职缺机构时从证据句里取出会议名。"""
    records, _ = wording.polish_positions([{
        "category": "service_role", "title": "General Chair", "institution": "",
        "status": "current", "evidence_quote": "General Chair of ICASSP 2025 Satellite Event in Suzhou",
    }])
    assert records[0]["institution"] == "ICASSP 2025 Satellite Event in Suzhou"


def test_polish_merges_role_variants() -> None:
    """同机构的 Professor 与 Distinguished Professor 合并为更具体的一条。"""
    records, log = wording.polish_positions(_identity_payload()["positions"])
    titles = [item["title"] for item in records
              if item["category"] == "current_position" and item["institution"] == "Shanghai Jiao Tong University"]
    assert titles == ["Distinguished Professor"]
    assert any(item["rule"] == "merge_role_variants" for item in log)


def test_digest_counts_and_sources() -> None:
    """摘要中的统计与数据源标签可直接展示。"""
    digest = wording.identity_digest(_identity_payload())
    assert digest["name_zh"] == "俞凯"
    assert digest["tier"] == "A"
    assert digest["sources"] == ["OpenAlex", "ORCID", "个人主页"]
    assert any(item["label"] == "影响力分级" and item["value"] == "A 级" for item in digest["kpis"])
    assert digest["groups"]["education"][0]["institution"] == "University of Cambridge"
    assert len(digest["groups"]["education"]) == 1


FORBIDDEN = ("不构成", "并非", "需要说明的是", "值得注意", "本报告不是", "严格对应")


def test_copy_avoids_defensive_phrasing() -> None:
    """正文不使用免责、辩解式措辞。"""
    payload = _identity_payload()
    payload["positions"].append({
        "category": "award", "title": "<script>alert(1)</script>", "institution": "",
        "status": "unverified", "evidence_quote": "x",
    })
    html = wording.render_identity_section(payload) + wording.render_papers_section(_papers_doc())
    text = BeautifulSoup(html, "html.parser").get_text()
    for phrase in FORBIDDEN:
        assert phrase not in text
    assert "<script>alert(1)</script>" not in html, "标题必须转义，不能注入脚本"


def test_papers_digest_sorted_and_complete() -> None:
    """代表作按综合分降序，覆盖方向数取自 coverage。"""
    digest = wording.papers_digest(_papers_doc())
    assert [row["total"] for row in digest["rows"]] == [88.8, 70.1]
    assert digest["areas"] == ["语音识别", "语音合成"]
    assert digest["pool_size"] == 25


def test_inject_is_idempotent() -> None:
    """重复注入不会产生重复区块，且原位插到范围说明之后。"""
    template = (
        '<!doctype html><html><head><title>t</title></head><body>'
        '<section id="scholar-sample-scope"><h2>范围</h2>'
        "<p>共 98 篇独立施引论文。本报告不是全量引用调查；选择依据保存在代表作清单中。</p>"
        "</section>"
        '<div class="main"><h1>报告</h1></div></body></html>'
    )
    once, repairs = wording_inject(template, _identity_payload(), _papers_doc())
    twice, _ = wording_inject(once, _identity_payload(), _papers_doc())

    for html in (once, twice):
        assert html.count('id="scholar-identity"') == 1
        assert html.count('id="representative-papers"') == 1
        assert html.count('id="enhance-style"') == 1

    assert any(item["rule"] == "rewrite_scope_note" for item in repairs)
    assert "本报告不是全量引用调查" not in once

    soup = BeautifulSoup(twice, "html.parser")
    scope = soup.find(id="scholar-sample-scope")
    assert scope.find_next_sibling("section")["id"] == "scholar-identity"


def wording_inject(html: str, payload: dict, papers: dict) -> tuple[str, list[dict]]:
    """测试内联的注入实现，避免测试依赖脚本目录的导入路径。"""

    from scripts.merge_into_baseline import inject  # noqa: PLC0415
    return inject(html, payload, papers)
