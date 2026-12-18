"""离线测试：学者层级口径、结构多样性度量与核验集成。"""
import asyncio
import json
from types import SimpleNamespace

from citationclaw.core import scholar_tiers as st
from citationclaw.core.scholar_investigation import (
    attach, audit_profiles, select, select_expansion,
)
from citationclaw.core.scholar_verification import assess, verify
from test_scholar_verification import ANSWER, EMPTY, RULES, SOURCE, samples


def test_canonical_title_and_tier_mapping():
    assert st.canonical_title("Fellow of the IEEE") == "IEEE Fellow"
    assert st.canonical_title("IEEE Fellow") == "IEEE Fellow"
    assert st.canonical_title("Member of the National Academy of Engineering") == "NAE Member"
    assert st.canonical_title("杰青") == "国家杰出青年科学基金"
    assert st.canonical_title("Senior Member of IEEE") is None
    assert st.canonical_title("Best Paper Award") is None
    assert st.tier_of("Fellow of the IEEE") == "Fellow"
    assert st.tier_of("中国科学院院士") == "两院院士"
    assert st.tier_of("NAE Member") == "其他院士"
    assert st.tier_of("Turing Award") == "重大奖项"
    assert st.tier_of("国家杰出青年科学基金") == "国家级人才"
    assert st.tier_of("Chief Scientist") == "知名机构核心"
    assert st.tier_of("University President") == "大学领导层"


def test_classify_titles_prefers_highest_tier():
    assert st.classify_titles(["AAAI Fellow (2022)", "ACM Fellow"]) == "Fellow"
    assert st.classify_titles(["IEEE Fellow", "中国科学院院士"]) == "两院院士"
    assert st.classify_titles("ACM Fellow (2020) / IEEE Fellow") == "Fellow"
    assert st.classify_titles(["Professor", "Senior Member of IEEE"]) == st.UNRANKED
    assert st.classify_titles([]) == st.UNRANKED


def test_diversity_verdicts_and_focus_hint():
    assert st.diversity([])["verdict"] == "empty"
    assert st.diversity(["Fellow"])["verdict"] == "insufficient"
    single = st.diversity(["Fellow", "Fellow", "Fellow"])
    assert single["verdict"] == "single_tier" and single["dominant_share"] == 1.0
    assert single["counts"] == {"Fellow": 3}
    dominated = st.diversity(["Fellow", "Fellow", "Fellow", "两院院士"], 0.75)
    assert dominated["verdict"] == "dominated" and dominated["dominant_share"] == 0.75
    mixed = st.diversity(["Fellow", "Fellow", "两院院士"], 0.75)
    assert mixed["verdict"] == "diverse" and mixed["distinct"] == 2
    hint = st.focus_hint(single)
    assert "两院院士" in hint and "重大奖项" in hint and "Fellow：" not in hint


def test_alias_honor_is_canonicalised_and_tiered():
    candidate, = select(*samples(), True, EMPTY)
    url = "https://www.ieee.org/fellows/bob"
    source = dict(url=url, title="IEEE Fellows",
                  snippet="IEEE Fellow Bob Jones, Old University, elected Fellow of the IEEE in 2021.")
    answer = dict(identity="verified", identity_reason="姓名及单位一致",
                  honors=[dict(title="Fellow of the IEEE", status="verified", year=2021, reason="学会官网")],
                  sources=[{"for": "Fellow of the IEEE", "url": url}])
    result = assess(candidate, answer, {url: source}, RULES)
    assert result["verification_status"] == "verified"
    assert result["honors"][0]["title"] == "IEEE Fellow"
    assert result["honors"][0]["tier"] == "Fellow"


def test_position_tier_honor_requires_reputed_institution():
    candidate, = select(*samples(), True, EMPTY)
    common = dict(identity="verified", identity_reason="姓名及单位一致",
                  honors=[dict(title="Chief Scientist", status="verified", year=None, reason="官网简历")])
    plain = "https://www.smallco.example/profile"
    plain_source = dict(url=plain, title="Bob Jones",
                        snippet="Bob Jones (Old University) is Chief Scientist at SmallCo.")
    bad = assess(candidate, dict(common, sources=[{"for": "Chief Scientist", "url": plain}]),
                 {plain: plain_source}, RULES)
    assert bad["honors"] and bad["honors"][0]["status"] == "pending"
    assert bad["verification_status"] != "verified"

    good = "https://www.xiaomi.com/team/bob"
    good_source = dict(url=good, title="Bob Jones",
                       snippet="Bob Jones (Old University) is Chief Scientist at Xiaomi.")
    ok = assess(candidate, dict(common, sources=[{"for": "Chief Scientist", "url": good}]),
                {good: good_source}, RULES)
    assert ok["verification_status"] == "verified"
    assert ok["honors"][0]["tier"] == "知名机构核心"


def test_focus_is_passed_to_verification_prompt():
    candidate, = select(*samples(), True, EMPTY)
    cfg = SimpleNamespace(openai_model="deepseek-flash", openai_base_url="https://api.deepseek.com")
    audit, seen = [], []

    async def create(**kwargs):
        seen.append(kwargs["messages"][0]["content"])
        calls = [{"calls": [dict(action={"queries": ["Bob"]}, sources=[SOURCE])]}]
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(message=SimpleNamespace(
            content=json.dumps(ANSWER), server_tool_calls=calls))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    asyncio.run(verify(candidate, client, cfg, audit, focus="重点核查：两院院士"))
    assert "重点核查：两院院士" in seen[0]


def test_select_expansion_uses_uninvestigated_reputed_authors():
    records, rows = samples()
    first = select(records, rows, True, EMPTY)
    assert select_expansion(records, rows, {c["key"] for c in first}, True) == []
    records[0]["metadata"]["authors"].append(
        {"name": "Wei Zhang", "affiliation": "Tsinghua University", "h_index": 30,
         "country": "China", "openalex_id": "A9"})
    extra = select_expansion(records, rows, {c["key"] for c in first}, True, min_h=20)
    assert [c["name"] for c in extra] == ["Wei Zhang"]
    assert extra[0]["reasons"] == ["结构补查候选"]
    assert extra[0]["key"] not in {c["key"] for c in first}
    assert not select_expansion(records, rows, {c["key"] for c in first}, True, min_h=40)


def test_audit_downgrades_unbacked_verification():
    good = dict(verification_status="verified",
                honors=[dict(title="IEEE Fellow", status="verified", tier="Fellow", evidence=[{"url": "u"}])])
    bad = dict(verification_status="verified",
               honors=[dict(title="IEEE Fellow", status="verified", tier="Fellow", evidence=[])])
    stats = audit_profiles([good, bad])
    assert stats == {"checked": 2, "downgraded": 1}
    assert good["verification_status"] == "verified"
    assert bad["verification_status"] == "pending"


def test_attach_exposes_tier_for_dashboard():
    records, rows = samples()
    only, = select(records, rows, True, EMPTY)
    profile = {**only, **assess(only, ANSWER, {SOURCE["url"]: SOURCE}, RULES)}
    attach(rows, records, [profile])
    scholar = rows[1]["Formated Renowned Scholar"][0]
    assert scholar["tier"] == "Fellow"
    assert "ACM Fellow" in scholar["titles"]


def test_alias_bridge_accepts_same_site_evidence_with_fabricated_url():
    candidate = dict(key="k1", name="Yao Yao", affiliation="Nanjing University",
                     affiliations=["Nanjing University"], orcid=None,
                     paper="Hallo: Hierarchical Audio-Driven Visual Synthesis", matches=[])
    tool_url = "https://njusz.nju.edu.cn/b7/9c/c53016a636828/page.htm"
    source = dict(url=tool_url, title="姚遥",
                  snippet="姚遥 Yao Yao 智能科学与技术学院准聘副教授，南京大学。2022年入选优秀青年科学基金。")
    answer = dict(identity="verified", identity_reason="姓名、单位一致", name_aliases=["姚遥"],
                  honors=[dict(title="优秀青年科学基金", status="verified", year=2022, reason="个人主页")],
                  sources=[{"for": "优秀青年科学基金", "url": "https://www.nju.edu.cn/yaoyao"}])
    result = assess(candidate, answer, {tool_url: source}, RULES)
    assert result["verification_status"] == "verified"
    assert result["honors"][0]["tier"] == "国家级人才"
    assert result["honors"][0]["year"] == 2022


def test_evidence_on_unrelated_site_is_rejected():
    candidate = dict(key="k1", name="Yao Yao", affiliation="Nanjing University",
                     affiliations=["Nanjing University"], orcid=None,
                     paper="Hallo: Hierarchical Audio-Driven Visual Synthesis", matches=[])
    tool_url = "https://www.tsinghua.edu.cn/teacher/yaoyao"
    source = dict(url=tool_url, title="Yao Yao",
                  snippet="Yao Yao, Tsinghua University, 优秀青年科学基金获得者。")
    answer = dict(identity="verified", identity_reason="姓名一致", name_aliases=[],
                  honors=[dict(title="优秀青年科学基金", status="verified", year=None, reason="个人主页")],
                  sources=[{"for": "优秀青年科学基金", "url": "https://www.nju.edu.cn/yaoyao"}])
    result = assess(candidate, answer, {tool_url: source}, RULES)
    assert result["verification_status"] != "verified"


def test_hyphenated_name_and_multi_affiliation_identity():
    candidate = dict(key="k2", name="Xiangyang Li", affiliation="ModelBest Inc",
                     affiliations=["ModelBest Inc", "University of Science and Technology of China"],
                     orcid=None, paper="NaturalSpeech 3: Zero-Shot Speech Synthesis", matches=[])
    url = "https://fusep.ustc.edu.cn/2025/01/15/xiangyang-li"
    source = dict(url=url, title="Xiangyang Li",
                  snippet="Professor Xiang-Yang Li is a full professor at the University of Science and "
                          "Technology of China (USTC). He has been honored with ACM Fellow and IEEE Fellow.")
    answer = dict(identity="verified", identity_reason="姓名单位一致", name_aliases=[],
                  honors=[dict(title="ACM Fellow", status="verified", year=None, reason="主页")],
                  sources=[{"for": "ACM Fellow", "url": url}])
    result = assess(candidate, answer, {url: source}, RULES)
    assert result["verification_status"] == "verified"
    assert result["honors"][0]["tier"] == "Fellow"


def test_orcid_record_anchors_identity_for_official_evidence():
    candidate = dict(key="k3", name="Zhiyuan Liu", affiliation="ModelBest Inc",
                     affiliations=["ModelBest Inc"], orcid="https://orcid.org/0000-0002-7709-2543",
                     paper="VoxCPM: Tokenizer-Free TTS for Context-Aware Speech Generation", matches=[])
    orcid_url = "https://orcid.org/0000-0002-7709-2543"
    tsinghua_url = "https://www.cs.tsinghua.edu.cn/csen/info/1312/4659.htm"
    sources = {
        orcid_url: dict(url=orcid_url, title="Zhiyuan Liu (0000-0002-7709-2543)",
                        snippet="Zhiyuan Liu. Employment: Tsinghua University, Department of Computer Science."),
        tsinghua_url: dict(url=tsinghua_url, title="Zhiyuan Liu",
                           snippet="Zhiyuan Liu, Professor, Department of Computer Science and Technology, "
                                   "Tsinghua University. 国家杰出青年科学基金获得者。"),
    }
    answer = dict(identity="verified", identity_reason="ORCID 与清华主页一致", name_aliases=[],
                  honors=[dict(title="国家杰出青年科学基金", status="verified", year=None, reason="清华主页")],
                  sources=[{"for": "国家杰出青年科学基金", "url": tsinghua_url}])
    result = assess(candidate, answer, sources, RULES)
    assert result["verification_status"] == "verified"
    assert result["honors"][0]["tier"] == "国家级人才"


def test_expansion_prefers_academic_candidates():
    records, rows = samples()
    first = select(records, rows, True, EMPTY)
    records[0]["metadata"]["authors"].extend([
        {"name": "Wei Zhang", "affiliation": "Adobe Research", "h_index": 35,
         "country": "USA", "openalex_id": "A8"},
        {"name": "Li Ming", "affiliation": "Tsinghua University", "h_index": 25,
         "country": "China", "openalex_id": "A9"},
    ])
    extra = select_expansion(records, rows, {c["key"] for c in first}, True, limit=1, min_h=20)
    assert [c["name"] for c in extra] == ["Li Ming"]
    assert extra[0]["affiliations"] == ["Tsinghua University"]
    assert st.institution_kind("Nanjing University") == "academic"
    assert st.institution_kind("Institute of Computing Technology, Chinese Academy of Sciences") == "academic"
    assert st.institution_kind("Speech Team, Tongyi Lab, Alibaba Group") == "company"
    assert "南京大学" in st.institution_variants("Nanjing University")


def test_chinese_academy_alias_verifies_nae_member_with_cross_language_affiliation():
    assert st.canonical_title("美国国家工程院院士") == "NAE Member"
    assert st.canonical_title("美国工程院院士") == "NAE Member"
    assert st.tier_of("美国工程院院士") == "其他院士"
    candidate = dict(key="k9", name="Xuedong Huang", affiliation="Microsoft Research",
                     affiliations=["Microsoft Research"], orcid=None, paper="Paper", matches=[])
    url = "https://www.cs.tsinghua.edu.cn/info/1032/3244.htm"
    source = dict(
        url=url, title="计算机系1982级系友黄学东入选美国工程院院士",
        snippet="清华大学计算机系1982级系友、微软全球人工智能首席技术官黄学东入选美国工程院院士。")
    answer = dict(identity="verified", identity_reason="清华官网中文名与微软职务一致",
                  name_aliases=["黄学东"],
                  honors=[dict(title="NAE Member", status="verified", year=2023, reason="清华官网")],
                  sources=[{"for": "NAE Member", "url": url}])
    result = assess(candidate, answer, {url: source}, RULES)
    assert result["verification_status"] == "verified"
    assert result["honors"][0]["title"] == "NAE Member"
    assert result["honors"][0]["status"] == "verified"
    assert result["honors"][0]["tier"] == "其他院士"


def test_rules_fingerprint_invalidates_stale_cache(tmp_path):
    from citationclaw.core.scholar_investigation import read_cached, save_cached
    records, rows = samples()
    candidate, = select(records, rows, True, EMPTY)
    profile = {**candidate, **assess(candidate, ANSWER, {SOURCE["url"]: SOURCE}, RULES)}
    assert profile["verification_status"] == "verified"
    save_cached(profile, tmp_path)
    assert read_cached(candidate, tmp_path)["cached"]
    path = tmp_path / (candidate["key"] + ".json")
    stale = json.loads(path.read_text(encoding="utf8"))
    stale["rules_fingerprint"] = "outdated"
    path.write_text(json.dumps(stale, ensure_ascii=False), encoding="utf8")
    assert read_cached(candidate, tmp_path) is None


def test_middle_initial_and_plural_nae_evidence_is_grounded():
    candidate = dict(key="k10", name="Xuedong Huang", affiliation="Microsoft Research",
                     affiliations=["Microsoft Research"], orcid=None,
                     paper="The Microsoft 2016 Conversational Speech Recognition System", matches=[])
    nae_url = "https://www.nae.edu/Default.aspx?id=20412&PTF_LNfilterPerson=Rysavy"
    acm_url = "https://www.acm.org/articles/people-of-acm/2017/xuedong-huang"
    tsinghua_url = "https://www.tsinghua.edu.cn/en/info/1311/13411.htm"
    sources = {
        nae_url: dict(url=nae_url, title="Members Directory",
                      snippet="The NAE members directory lists Election Citation - Dr. Xuedong D. Huang "
                              "Member Chief Technology Officer Zoom Video Communications Election Year2023 "
                              "Section Computer Science"),
        acm_url: dict(url=acm_url, title="People of ACM: Xuedong Huang",
                      snippet="Xuedong Huang is a Microsoft Technical Fellow in AI and Research "
                              "and the company's Chief Speech Scientist."),
        tsinghua_url: dict(
            url=tsinghua_url,
            title="Two alumni elected as members of the National Academy of Engineering",
            snippet="Two alumni elected as members of the National Academy of Engineering and Xuedong Huang, "
                    "Chief Technology Officer of Global Artificial Intelligence, Microsoft."),
    }
    answer = dict(identity="verified", identity_reason="姓名、微软身份与 ACM/NAE 来源一致",
                  name_aliases=[],
                  honors=[dict(title="NAE Member", status="verified", year=2023, reason="NAE 目录与清华报道")],
                  sources=[{"for": "NAE Member", "url": nae_url}])
    result = assess(candidate, answer, sources, RULES)
    assert result["verification_status"] == "verified"
    honor = result["honors"][0]
    assert honor["title"] == "NAE Member" and honor["status"] == "verified"
    assert honor["tier"] == "其他院士"
    assert {s["url"] for s in honor["evidence"]} >= {nae_url, tsinghua_url}


def test_broad_expansion_from_citing_works_uses_first_last_and_h_index(tmp_path):
    from citationclaw.core.scholar_investigation import select_citing_works_expansion
    work = {"openalex_page_1": {"paper_dict": {"paper_0": {"paper_title": "Citing Work", "metadata": {
        "title": "Citing Work", "authors": [
            {"name": "First Author", "openalex_id": "https://openalex.org/A1",
             "author_position": "first", "affiliation": "Tsinghua University", "country": "CN",
             "orcid": "https://orcid.org/0000-0000-0000-0001"},
            {"name": "Middle Author", "openalex_id": "https://openalex.org/A2",
             "author_position": "middle", "affiliation": "Nanjing University", "country": "CN"},
            {"name": "Low Last", "openalex_id": "https://openalex.org/A3",
             "author_position": "last", "affiliation": "Nanjing University", "country": "CN"},
        ]}}}}}
    (tmp_path / "paper1_citing.jsonl").write_text(json.dumps(work, ensure_ascii=False), encoding="utf8")

    class Client:
        async def get_authors_by_ids(self, ids):
            return [
                {"name": "First Author", "openalex_id": "https://openalex.org/A1", "h_index": 45,
                 "affiliation": "Tsinghua University", "country": "CN",
                 "orcid": "https://orcid.org/0000-0000-0000-0001"},
                {"name": "Middle Author", "openalex_id": "https://openalex.org/A2", "h_index": 99,
                 "affiliation": "Nanjing University", "country": "CN", "orcid": None},
                {"name": "Low Last", "openalex_id": "https://openalex.org/A3", "h_index": 5,
                 "affiliation": "Nanjing University", "country": "CN", "orcid": None},
            ]

    extra = asyncio.run(select_citing_works_expansion(
        tmp_path, exclude_names=set(), limit=5, min_h=20, client=Client()))
    assert [c["name"] for c in extra] == ["First Author"]
    assert extra[0]["relations"] == [] and extra[0]["source"] == "citing_works"
    assert extra[0]["paper"] == "Citing Work" and extra[0]["h_index"] == 45
    assert asyncio.run(select_citing_works_expansion(
        tmp_path, exclude_ids={"a1"}, limit=5, min_h=20, client=Client())) == []


def test_dashboard_extension_scholar_uses_verified_honors():
    from citationclaw.core.scholar_dashboard import extension_scholar
    profile = dict(key="kx", name="Talent", affiliation="Nanjing University", paper="Citing Work",
                   identity_reason="官方主页", identity_evidence=[{"url": "https://www.nju.edu.cn/a"}],
                   honors=[{"title": "国家杰出青年科学基金", "status": "verified", "year": 2022,
                            "evidence": [{"url": "https://www.nju.edu.cn/a"}]},
                           {"title": "IEEE Fellow", "status": "pending", "evidence": []}])
    scholar = extension_scholar(profile)
    assert scholar["tier"] == "国家级人才" and scholar["extension"] is True
    assert scholar["citing_paper"] == "Citing Work"
    assert "国家杰出青年科学基金 (2022)" in scholar["titles"]
    assert "IEEE Fellow" not in scholar["titles"]


def test_merge_expansion_candidates_prefers_broad_and_dedupes():
    from citationclaw.core.scholar_investigation import merge_expansion_candidates
    a = dict(key="k1", name="A", openalex_id="https://openalex.org/A1", orcid=None)
    b = dict(key="k2", name="B", openalex_id="https://openalex.org/A2", orcid=None)
    dup = dict(key="k3", name="A", openalex_id="https://openalex.org/A1", orcid=None)
    merged = merge_expansion_candidates([a, b], [dup], limit=10)
    assert [c["key"] for c in merged] == ["k1", "k2"]
    assert [c["key"] for c in merge_expansion_candidates([a, b], [dup], limit=1)] == ["k1"]


def test_exporter_includes_extension_profiles_in_renowned_sheets(tmp_path):
    from citationclaw.core.exporter import ResultExporter
    row = dict(Is_Self_Citation=False, Paper_Title="Target", Paper_Year=2024, Paper_Link="",
               Citations=0, Citing_Paper="Citing", **{"Formated Renowned Scholar": []})
    input_file = tmp_path / "merged.jsonl"
    input_file.write_text(json.dumps({"1": row}, ensure_ascii=False) + "\n", encoding="utf8")
    excel = tmp_path / "out.xlsx"
    json_out = tmp_path / "out.json"
    profile = dict(key="kx", name="Talent", affiliation="Nanjing University", country="CN",
                   paper="Citing Work", verification_status="verified",
                   honors=[dict(title="国家杰出青年科学基金", status="verified", year=2022,
                                evidence=[dict(url="https://www.nju.edu.cn/a")])])
    ResultExporter(lambda *a, **k: None).export(input_file, excel, json_out,
                                              extra_profiles=[profile])
    import pandas as pd
    all_sheet = pd.read_excel(tmp_path / "out_all_renowned_scholar.xlsx")
    assert list(all_sheet["Name"]) == ["Talent"]
    assert all_sheet.loc[0, "两院院士/其他院士/Fellow"] == "国家级人才"
    top_sheet = pd.read_excel(tmp_path / "out_top-tier_scholar.xlsx")
    assert top_sheet.empty
