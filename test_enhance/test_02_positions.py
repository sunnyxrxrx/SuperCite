"""测试 3–4：当前职位与历史职位区分；荣誉不被当成职位。"""
from __future__ import annotations

from citationclaw.enhance.identity import (
    detect_position_conflicts,
    extract_positions,
)

HOMEPAGE = "https://x-lance.sjtu.edu.cn/~kaiyu/"
SJTU = "Shanghai Jiao Tong University"

BIO = (
    "Kai Yu is a Distinguished Professor at Shanghai Jiao Tong University and Head of the X-LANCE Lab. "
    "He served as a Senior Research Associate at the University of Cambridge from 2006 to 2008. "
    "He is a Fellow of ISCA and IEEE. "
    "He served as an Associate Editor of IEEE/ACM Transactions on Audio, Speech, and Language Processing (2017-2019). "
    "院士：无（未检索到院士头衔）。"
)


def _rows(text: str = BIO, **kwargs):
    return extract_positions(text, HOMEPAGE, default_institution=SJTU, **kwargs)


def _of(rows, category):
    return [r for r in rows if r["category"] == category]


def test_current_and_former_positions_are_not_mixed():
    """现任教职标 current，带 served as 的过往职位标 former，二者不得互串。"""
    rows = _rows()
    professors = [r for r in _of(rows, "current_position") if r["title"] == "Distinguished Professor"]
    assert professors, rows
    assert professors[0]["status"] == "current"

    historical = [r for r in rows if r["title"] == "Senior Research Associate"]
    assert historical, "过往职位必须被抽出来，而不是丢弃"
    assert historical[0]["status"] == "former"
    assert historical[0]["institution"] == "University of Cambridge"

    # 历史职位不能出现在现任列表里，否则会被当成"目前仍在剑桥任职"
    assert historical[0] not in professors


def test_education_and_service_are_separate_categories():
    """学位、编委任职、教职是三类记录，不能混成"职位"。"""
    rows = _rows()
    assert _of(rows, "service_role"), "Associate Editor 应记为 service_role"
    editor = _of(rows, "service_role")[0]
    assert editor["start_year"] == 2017 and editor["end_year"] == 2019
    assert editor["status"] == "former"  # 2019 已结束


def test_honors_are_not_recorded_as_positions():
    """院士/Fellow/奖项归 honor，绝不出现在 current_position 里。"""
    rows = _rows()
    honors = _of(rows, "honor")
    assert honors, "Fellow 必须被识别为荣誉"
    assert all(r["category"] != "current_position" for r in honors)
    for honor in honors:
        assert "Fellow" in honor["title"]
        # 荣誉要落在学术组织名下，而不是被挂到高校
        assert honor["institution"] in {"IEEE", "ISCA", "ACM", "CCF", "AAAI", "ACL"}, honor


def test_negated_honor_is_suppressed_with_counter():
    """"无（未检索到院士）"这类否定表述不得产出荣誉记录，且必须计数以便复核。"""
    stats: dict = {}
    rows = _rows(stats=stats)
    assert not [r for r in rows if r["title"] == "Academician"], rows
    assert stats.get("negated_suppressed", 0) >= 1


def test_header_block_is_marked_unverified_not_current():
    """主页顶部的头衔块没有年份与上下文，只能标 unverified，不能冒充"现任"。"""
    header_text = (
        "Kai Yu\nDistinguished Professor\nShanghai Jiao Tong University\n"
        "Head of the X-LANCE Lab\nBiography\n"
        "He received his PhD from the University of Cambridge in 2006."
    )
    rows = _rows(header_text)
    header_rows = [r for r in rows if r["category"] == "current_position"]
    assert header_rows, rows
    assert all(r["status"] == "unverified" for r in header_rows)
    # 头衔块与正文不能重复产出同一条记录
    titles = [(r["title"], r["institution"]) for r in header_rows]
    assert len(titles) == len(set(titles))
    assert [r for r in rows if r["category"] == "education"], "正文里的 PhD 仍要被抽出"


def test_two_current_positions_at_different_institutions_raise_conflict():
    """同一头衔被两家机构标为现任 → 必须报冲突，交由人工复核。"""
    rows = [
        {"title": "Professor", "institution": SJTU, "category": "current_position",
         "status": "current", "start_year": None, "end_year": None},
        {"title": "Professor", "institution": "Tsinghua University", "category": "current_position",
         "status": "current", "start_year": None, "end_year": None},
    ]
    conflicts = detect_position_conflicts(rows)
    assert conflicts, "同头衔多机构现任必须被检出"
    assert conflicts[0]["type"] == "title_at_two_institutions"


def test_every_position_row_carries_required_fields():
    """每条记录必须带齐可核验字段，缺字段即视为不合格输出。"""
    required = {"title", "institution", "category", "status", "start_year", "end_year",
                "source_url", "verification_time", "confidence"}
    for row in _rows():
        assert required <= set(row), f"缺少字段：{required - set(row)}"
        assert row["source_url"] == HOMEPAGE
        assert row["verification_time"]
        assert 0.0 <= row["confidence"] <= 1.0
