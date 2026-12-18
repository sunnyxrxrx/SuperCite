"""Single source of truth for the renowned-scholar honor taxonomy.

规范荣誉名、声望层级、层级优先级和结构多样性度量都在这里定义；
核验（scholar_verification）、调查（scholar_investigation）、导出（exporter）
和看板（scholar_dashboard）共用。
"""
from __future__ import annotations

from collections import Counter
from functools import lru_cache
import hashlib
import json
import re
import unicodedata

from citationclaw.config.rules_loader import RulesLoader

# 从高到低的声望层级
TIER_ORDER = (
    "两院院士",
    "其他院士",
    "重大奖项",
    "Fellow",
    "国家级人才",
    "知名机构核心",
    "大学领导层",
)
UNRANKED = "未达判定标准"
PENDING_LABEL = "待核验"
# 计入“顶尖学者”的层级
TOP_TIERS = frozenset({"两院院士", "其他院士", "重大奖项", "Fellow"})
# 职务类层级：只认顶级机构，不做纯关键词匹配
POSITION_TIERS = frozenset({"知名机构核心", "大学领导层"})

_DEFAULT_DIVERSITY = {"enabled": True, "dominance_threshold": 0.75,
                      "min_h_index": 20, "max_extra_candidates": 12}

_FELLOW_ORG = {
    "ieee": "IEEE Fellow",
    "institute of electrical and electronics engineers": "IEEE Fellow",
    "institute of electrical and electronic engineers": "IEEE Fellow",
    "acm": "ACM Fellow",
    "association for computing machinery": "ACM Fellow",
    "acl": "ACL Fellow",
    "association for computational linguistics": "ACL Fellow",
    "aaai": "AAAI Fellow",
    "association for the advancement of artificial intelligence": "AAAI Fellow",
    "isca": "ISCA Fellow",
    "international speech communication association": "ISCA Fellow",
    "iapr": "IAPR Fellow",
    "international association for pattern recognition": "IAPR Fellow",
    "aaas": "AAAS Fellow",
    "aps": "APS Fellow",
    "iet": "IET Fellow",
    "ifac": "IFAC Fellow",
    "asme": "ASME Fellow",
    "rsc": "RSC Fellow",
    "acs": "ACS Fellow",
}


def norm(text) -> str:
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return " ".join(re.findall(r"[^\W_]+", text))


def _clean(text) -> str:
    text = unicodedata.normalize("NFKC", str(text or ""))
    text = re.sub(r"[\s\u3000]+", " ", text).strip().strip("\"'“”‘’")
    return text.strip("。.,;；")


def strip_year(text) -> str:
    """去掉荣誉名尾部的年份括号，如 'ACM Fellow (2020)'。"""
    text = _clean(text)
    return re.sub(r"\s*[（(]\s*(?:19|20)\d{2}(?:\s*[-–/]\s*(?:19|20)?\d{2})?\s*[）)]\s*$", "", text).strip()


@lru_cache(maxsize=1)
def _catalog():
    rules = RulesLoader().get("scholar_tiers").get("verification") or {}
    catalog = rules.get("honor_catalog") or {}
    accepted = list(rules.get("accepted_titles") or [])
    canonical = {norm(t): t for t in accepted}
    for titles in catalog.values():
        for title in titles:
            canonical.setdefault(norm(title), title)
    aliases = {norm(k): canonical.get(norm(v), v) for k, v in (rules.get("honor_aliases") or {}).items()}
    tiers = {}
    for tier, titles in catalog.items():
        for title in titles:
            tiers[canonical.get(norm(title), title)] = tier
    return canonical, aliases, tiers


def tier_order() -> tuple[str, ...]:
    return TIER_ORDER


def tier_rank(tier: str) -> int:
    try:
        return TIER_ORDER.index(tier)
    except ValueError:
        return len(TIER_ORDER)


def catalog() -> dict[str, list[str]]:
    """层级 → 规范荣誉名列表。"""
    rules = RulesLoader().get("scholar_tiers").get("verification") or {}
    return {tier: list(titles) for tier, titles in (rules.get("honor_catalog") or {}).items()}


def canonical_title(title) -> str | None:
    """把模型输出的荣誉名归一到规范名；不在白名单内返回 None。"""
    raw = _clean(title)
    if not raw:
        return None
    key = norm(strip_year(raw)) or norm(raw)
    canonical, aliases, _ = _catalog()
    if key in aliases:
        return aliases[key]
    if key in canonical:
        return canonical[key]
    match = re.match(r"^fellow of (?:the )?(.+)$", key)
    if match and match.group(1) in _FELLOW_ORG:
        return _FELLOW_ORG[match.group(1)]
    return None


def tier_of(title) -> str | None:
    """规范荣誉名（或别名）→ 层级；未收录返回 None。"""
    canonical = canonical_title(title)
    if not canonical:
        return None
    return _catalog()[2].get(canonical)


def classify_titles(titles, default: str = UNRANKED) -> str:
    """一组荣誉 -> 其中最高的声望层级。接受 list 或 'A / B' 字符串。"""
    if isinstance(titles, str):
        titles = re.split(r"\s*/\s*", titles)
    best = None
    for raw in titles or []:
        tier = tier_of(strip_year(raw))
        if tier and (best is None or tier_rank(tier) < tier_rank(best)):
            best = tier
    return best or default


def honor_tier(honor: dict) -> str | None:
    title = honor.get("title") if isinstance(honor, dict) else honor
    return tier_of(title)


def profile_tier(profile: dict, verified_only: bool = True) -> str:
    """学者层级：只由已核验的荣誉决定，取最高层级。"""
    titles = [h.get("title", "") for h in profile.get("honors") or []
              if isinstance(h, dict) and (not verified_only or h.get("status") == "verified")]
    if not titles:
        titles = [t for t in str(profile.get("titles") or "").split(" / ") if t.strip()]
    return classify_titles(titles)


def enrich_honors(honors) -> list[dict]:
    """给荣誉记录补上规范名与 tier。"""
    result = []
    for honor in honors or []:
        honor = dict(honor)
        canonical = canonical_title(honor.get("title"))
        if canonical:
            honor["title"] = canonical
            honor["tier"] = _catalog()[2].get(canonical)
        else:
            honor.setdefault("tier", None)
        result.append(honor)
    return result


def counts(tiers) -> dict[str, int]:
    ordered = {tier: 0 for tier in TIER_ORDER}
    extra = Counter(t for t in tiers if t)
    for tier, n in extra.items():
        ordered[tier] = ordered.get(tier, 0) + n
    return {tier: n for tier, n in ordered.items() if n}


def diversity(tiers, dominance_threshold: float = 0.75) -> dict:
    """层级结构：判断是否集中在单一层级 / 被某一层垄断。"""
    values = [t for t in tiers if t]
    total = len(values)
    if total == 0:
        return dict(total=0, distinct=0, dominant=None, dominant_share=0.0,
                    verdict="empty", counts={})
    counted = Counter(values)
    dominant, top = counted.most_common(1)[0]
    share = round(top / total, 4)
    distinct = len(counted)
    if total < 2:
        verdict = "insufficient"
    elif distinct == 1:
        verdict = "single_tier"
    elif share >= dominance_threshold:
        verdict = "dominated"
    else:
        verdict = "diverse"
    return dict(total=total, distinct=distinct, dominant=dominant,
                dominant_share=share, verdict=verdict, counts=counts(values))


_FOCUS_HINTS = {
    "两院院士": "中国科学院院士 / 中国工程院院士",
    "其他院士": "国际科学院院士（NAE、NAS、Fellow of the Royal Society、欧洲科学院等）",
    "重大奖项": "Turing Award、Nobel Prize、Fields Medal、Wolf Prize、国家最高科学技术奖、国家三大奖",
    "Fellow": "IEEE / ACM / ACL / AAAI / ISCA 等学会 Fellow",
    "国家级人才": "国家杰出青年科学基金、优秀青年科学基金、长江学者、万人计划",
    "知名机构核心": "顶级机构的 Chief Scientist、Lab Director、VP of Research、Distinguished Scientist",
    "大学领导层": "顶尖大学的 University President、Dean",
}


def focus_hint(report: dict, limit: int = 4) -> str:
    """结构单一/被垄断时，点名尚未覆盖的层级，作为定向补查的提示。"""
    covered = set((report or {}).get("counts") or {})
    missing = [tier for tier in TIER_ORDER if tier not in covered][:limit]
    if not missing:
        return ""
    detail = "；".join(f"{tier}：{_FOCUS_HINTS.get(tier, tier)}" for tier in missing)
    return ("首轮已核验结果集中在同一层级，本轮请重点排查以下尚未覆盖的层级，"
            "若确有其事必须给出官网依据，没有则如实留空：" + detail)


def diversity_rules() -> dict:
    rules = (RulesLoader().get("scholar_tiers").get("verification") or {}).get("diversity") or {}
    return {**_DEFAULT_DIVERSITY, **rules}


@lru_cache(maxsize=1)
def rules_fingerprint() -> str:
    """荣誉白名单 / 别名 / 层级 / 机构别名规则的指纹；规则变化后旧核验缓存自动失效重查。"""
    rules = (RulesLoader().get("scholar_tiers") or {}).get("verification") or {}
    institutions = RulesLoader().get("institutions") or {}
    blob = json.dumps({"verification": rules, "institutions": institutions},
                      ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def is_reputed_institution(text) -> bool:
    """文本里是否出现 institutions.yaml 中的顶级科技公司 / 顶尖高校。"""
    if not text:
        return False
    haystack = " " + norm(text) + " "
    data = RulesLoader().get("institutions") or {}
    for key in ("tech_companies", "top_universities_cn", "top_universities_intl"):
        for name in data.get(key) or []:
            needle = norm(name)
            if needle and f" {needle} " in haystack:
                return True
    return False


def honor_variants(title) -> set[str]:
    """规范荣誉名 + 白名单别名，用于在证据文本里查找荣誉名称。"""
    canonical = canonical_title(title) or _clean(title)
    variants = {canonical}
    rules = (RulesLoader().get("scholar_tiers").get("verification") or {})
    for alias in (rules.get("honor_aliases") or {}):
        if canonical_title(alias) == canonical:
            variants.add(alias)
    return {v for v in variants if v}


def _mentions(haystack_norm: str, needle_norm: str) -> bool:
    if not needle_norm:
        return False
    if needle_norm.isascii():
        return f" {needle_norm} " in f" {haystack_norm} "
    return needle_norm.replace(" ", "") in haystack_norm.replace(" ", "")


@lru_cache(maxsize=1)
def _institution_groups() -> tuple[tuple[str, ...], ...]:
    data = RulesLoader().get("institutions") or {}
    groups = []
    for group in data.get("institution_aliases") or []:
        names = tuple(str(n).strip() for n in group if str(n).strip())
        if names:
            groups.append(names)
    return tuple(groups)


def institution_variants(affiliation) -> list[str]:
    """署名单位 → 该机构的中英文名 / 常见缩写（跨语种识别同一机构）。"""
    raw = _clean(affiliation)
    if not raw:
        return []
    normalized = norm(raw)
    variants = [raw]
    for group in _institution_groups():
        if any(_mentions(normalized, norm(name)) for name in group):
            variants.extend(group)
    seen, result = set(), []
    for variant in variants:
        key = norm(variant)
        if key and key not in seen:
            seen.add(key)
            result.append(variant)
    return result


_ACADEMIC_WORDS = ("university", "institute", "academy", "college",
                   "大学", "学院", "研究院", "研究所", "科学院")


def institution_kind(affiliation) -> str:
    """粗略划分署名单位类型：academic / company / other。"""
    raw = _clean(affiliation)
    if not raw:
        return "other"
    data = RulesLoader().get("institutions") or {}
    normalized = norm(raw)
    for key in ("top_universities_cn", "top_universities_intl"):
        for name in data.get(key) or []:
            if _mentions(normalized, norm(name)):
                return "academic"
    if any(_mentions(normalized, norm(word)) for word in _ACADEMIC_WORDS):
        return "academic"
    for name in data.get("tech_companies") or []:
        if _mentions(normalized, norm(name)):
            return "company"
    return "other"


_POSITION_KEYWORDS = {
    "知名机构核心": ("chief scientist", "lab director", "vp of research", "vice president of research",
                 "distinguished scientist", "首席科学家", "实验室主任", "研究副总裁", "研究院院长"),
    "大学领导层": ("university president", "president", "dean", "校长", "院长"),
}


def classify_position(job, institution="") -> str:
    """按职务判断层级。"""
    text = norm(job)
    if not text:
        return UNRANKED
    if institution and not is_reputed_institution(institution):
        return UNRANKED
    for tier in ("知名机构核心", "大学领导层"):
        if any(keyword in text for keyword in _POSITION_KEYWORDS[tier]):
            return tier
    return UNRANKED
