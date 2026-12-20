"""Scholar tier labels shared by export and dashboard."""
from collections import Counter


def scholar_category(profile):
    """Classify once, without turning professional roles into formal honors."""
    if any(h.get("status") == "verified" and h.get("evidence") for h in profile.get("honors", [])):
        return "权威荣誉学者"
    facts = profile.get("standing", {})
    if facts and (profile.get("field_verified") or (
            "field_verified" not in profile and facts.get("学术任职") and facts.get("领域贡献"))):
        return "领域知名学者"
    return ""


def tier_of(text):
    if text == "领域知名学者":
        return text
    value = (text or "").lower()
    if any(k in value for k in ("中国科学院院士", "中国工程院院士", "两院院士")):
        return "院士"
    if any(k in value for k in (
        "院士", "academician", "nae", "nas member", "national academy",
        "fellow of the royal society", "frs", "欧洲科学院",
    )):
        return "其他院士"
    if any(k in value for k in (
        "turing", "图灵", "nobel", "诺贝尔", "fields medal", "国家最高科学技术奖",
        "国家科技进步", "国家科学技术进步奖", "国家自然科学奖", "国家技术发明奖",
        "wolf prize", "沃尔夫奖", "abel prize", "阿贝尔奖",
        "acm prize", "ieee medal",
    )):
        return "重大奖项"
    if any(k in value for k in (
        "杰青", "杰出青年", "青年科学基金", "优秀青年科学基金", "优青", "长江", "万人计划",
        "高层次人才特殊支持",
    )):
        return "国家级人才"
    if any(k in value for k in (
        "ieee fellow", "acm fellow", "acl fellow", "aaai fellow", "aps fellow",
        "rsc fellow", "acs fellow", "ifac fellow", "asme fellow", "aaas fellow",
        "iapr fellow", "isca fellow", "incose fellow", "iet fellow", "aaia fellow",
    )):
        return "Fellow"
    if any(k in value for k in (
        "chief scientist", "首席科学家", "vp of research", "研究副总裁",
        "lab director", "实验室主任", "distinguished scientist",
    )):
        return "知名机构核心"
    if any(k in value for k in ("校长", "院长", "president", "dean")):
        return "大学领导层"
    return "未达判定标准"


def diversity_verdict(tiers):
    counts = Counter(t for t in tiers if t and t != "未达判定标准")
    total = sum(counts.values())
    if not total:
        return dict(verdict="insufficient", total=0, counts={}, dominant=None, share=0.0)
    dominant, count = counts.most_common(1)[0]
    share = round(count / total, 3)
    if len(counts) == 1:
        verdict = "single_tier"
    elif total < 3:
        verdict = "insufficient"
    elif share > 0.5:
        verdict = "dominated"
    elif len(counts) < 3 or share > 0.4:
        verdict = "leaning"
    else:
        verdict = "diverse"
    return dict(verdict=verdict, total=total, counts=dict(counts), dominant=dominant, share=share)
