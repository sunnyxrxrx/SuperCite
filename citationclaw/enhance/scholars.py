"""学者记录归一：姓名校验、荣誉拆分、层级判定、跨语种重名合并。

判定规则只在本模块实现一次。baseline 的解析（``scholar_search_agent``）、
导出（``exporter``）、看板（``dashboard_generator``）三处都调用这里，
避免同一份荣誉在不同环节被贴上不同标签。

所有判定都带证据：``derive_tier`` 返回命中的原文片段，``normalize_records``
返回被剔除、被合并、被改判的逐条明细，供写盘复核。
"""
from __future__ import annotations

import re
from typing import Iterable, Sequence

SCHEMA_VERSION = "1.1"

TIER_ACADEMICIAN_CN = "两院院士"
TIER_ACADEMICIAN_OTHER = "其他院士"
TIER_AWARD = "重大奖项"
TIER_FELLOW = "Fellow"
TIER_TALENT = "国家级人才"
TIER_INDUSTRY = "知名机构核心"
TIER_LEADERSHIP = "大学领导层"
TIER_UNQUALIFIED = "未达判定标准"

# 同一人多条荣誉时，取优先级最高的一项作为展示层级。
TIER_PRIORITY = (
    TIER_ACADEMICIAN_CN,
    TIER_ACADEMICIAN_OTHER,
    TIER_AWARD,
    TIER_FELLOW,
    TIER_TALENT,
    TIER_INDUSTRY,
    TIER_LEADERSHIP,
)
# 计入“院士 / Fellow”统计的层级。
TOP_TIERS = frozenset({TIER_ACADEMICIAN_CN, TIER_ACADEMICIAN_OTHER, TIER_AWARD, TIER_FELLOW})

# ── 判定规则 ──────────────────────────────────────────────────────────────

_CN_ACADEMY = re.compile(r"(中国科学院|中国工程院)\s*(外籍\s*)?院士|两院院士")
_ANY_ACADEMICIAN = re.compile(r"院士|academician", re.I)
_FOREIGN_ACADEMY = re.compile(
    r"美国国家(?:工程|科学|医学)院|美国艺术(?:与|和)科学院|加拿大(?:皇家)?(?:工程|科学)院|"
    r"澳大利亚(?:技术科学与工程|国家工程|科学)院|日本工程院|德国国家[^，。；]{0,8}院|"
    r"欧洲科学院|欧盟科学院|academia europaea|national academy|royal society|"
    r"\b(?:nae|nas|frs)\b|academy of (?:engineering|sciences?|engineering and technology)",
    re.I,
)
# 国家级科学院 / 工程院的 Fellowship，按“其他院士”计。
_FELLOW_OF_ACADEMY = re.compile(
    r"fellow of (?:the )?[^；;、，,]*?(?:academy|royal society)", re.I
)

_AWARD = re.compile(
    r"turing|图灵奖|nobel|诺贝尔奖|fields medal|菲尔兹奖|沃尔夫奖|wolf prize|阿贝尔奖|abel prize|"
    r"国家最高科学技术奖|国家(?:自然科学|技术发明|科学技术进步|科技进步)(?:[一二三特]?等奖|奖)|"
    r"best paper (?:award|prize)|最佳论文|杰出论文奖|test[- ]of[- ]time|时间检验奖|macarthur",
    re.I,
)
# 入围、提名不算获奖。
_AWARD_WEAK = re.compile(r"finalist|honorable|nominee|shortlist|提名|入围", re.I)

_SOCIETIES = (
    "ieee|acm|acl|aaai|aps|acs|rsc|ifac|asme|aaas|iapr|isca|incose|iet|aaia|caai|ccf|"
    "ieice|osa|siam|aaas|apsipa"
)
_FELLOW = re.compile(
    rf"(?:{_SOCIETIES})\s*(?:distinguished\s*)?fellow|fellow of (?:the )?(?:{_SOCIETIES})\b",
    re.I,
)

_TALENT = re.compile(
    r"杰青|国家杰出青年|杰出青年(?:科学)?基金|优青|优秀青年(?:科学)?基金|长江学者|长江讲席|长江特聘|"
    r"万人计划|国家高层次(?:青年)?人才|国家级(?:青年)?人才|海外高层次人才|国家特聘专家|"
    r"千人计划|青年千人|百人计划|国家(?:级)?人才计划",
    re.I,
)

_TOP_INSTITUTIONS = (
    "google", "deepmind", "openai", "meta", "microsoft", "apple", "amazon", "nvidia",
    "alibaba", "tencent", "bytedance", "huawei", "baidu", "sensetime", "msra",
    "阿里", "腾讯", "字节", "华为", "百度", "商汤", "旷视", "智谱", "微软", "谷歌", "英伟达",
)
_INDUSTRY_ROLE = re.compile(
    r"chief scientist|首席科学家|vp of research|研究副总裁|lab director|实验室主任|"
    r"distinguished scientist|head of research|research director|首席技术官|\bcto\b",
    re.I,
)
_LEADERSHIP = re.compile(
    r"校长|院长|系主任|dean\b|vice[- ]chancellor|department chair|chair of the department|"
    r"university president|honorary president",
    re.I,
)

# 否定：整句被判为“不成立”，其中的院士 / Fellow 字样不再计为荣誉。
_NEGATION = re.compile(
    r"不符合|不属于|不满足|不适用|未确认|未检索|未显示|未获得|未发现|未能确认|未查到|"
    r"无相关|不具备|不在|已排除|不列入|无法确认|^无|^没有|^未|^非",
)

# 下游会把内部 tier 词回填到"职务"字段（pipeline_adapter 的兜底）。
# 这类裸标签不构成荣誉证据，判定时跳过，避免用标签证明标签。
_TIER_LABELS = {
    "academician", "fellow", "major award winner", "national talent (china)",
    "industry leader", "university leadership", "notable scholar", "院士",
    "两院院士", "其他院士", "重大奖项", "国家级人才", "知名机构核心", "大学领导层",
    "未达判定标准",
}

_NON_PERSON_TOKENS = (
    "院士", "fellow", "professor", "university", "institute", "academy", "laborator",
    "director", "首席", "教授", "研究员", "博士", "大学", "学院", "研究所", "实验室",
    "公司", "集团", "核实", "检索", "搜索", "判定", "依据", "说明", "理由", "结论",
    "标准", "综上", "因此", "以上", "最终", "整理", "汇总", "统计", "注",
)
_NAME_STOPWORDS = {"of", "the", "and", "for", "with", "at", "in", "on", "by", "from", "to"}
# 允许出现在姓名里的连接词（van der Waals 一类）。
_NAME_PARTICLES = {"de", "van", "von", "der", "den", "la", "le", "di", "da", "bin", "al", "el"}
# 职务与机构里的高频词：全大写开头也会被误当人名（"Qwen Team Tech Lead"）。
_NON_NAME_WORDS = {
    "team", "tech", "lead", "head", "manager", "engineer", "researcher", "scientist",
    "fellow", "member", "director", "professor", "chair", "group", "lab", "labs",
    "department", "school", "college", "institute", "academy", "center", "centre",
    "foundation", "committee", "council", "editor", "student", "candidate", "phd",
    "doctor", "associate", "assistant", "chief", "chairman", "ceo", "cto", "vp",
}
_NAME_PUNCT = "。：；！？，、（）()《》〈〉【】“”‘’\"!"

_COMPOUND_SURNAMES = {
    "欧阳", "司马", "上官", "诸葛", "东方", "皇甫", "尉迟", "公孙", "慕容", "长孙",
    "宇文", "司徒", "司空", "令狐", "夏侯", "闻人", "南宫", "第五", "端木", "独孤",
    "轩辕", "赫连", "澹台", "公羊", "申屠", "太史", "万俟", "呼延", "钟离", "闾丘",
}


def is_han(value: str) -> bool:
    """是否包含汉字。"""

    return bool(re.search(r"[\u4e00-\u9fff]", value or ""))


def _split_alias(name: str) -> tuple[str, str]:
    """拆分“汉名（Latin 名）”这种规范写法，返回 (主体, 别名)。"""

    match = re.fullmatch(r"(.+?)\s*[（(](.+?)[）)]\s*", (name or "").strip())
    if not match:
        return (name or "").strip(), ""
    return match.group(1).strip(), match.group(2).strip()


def is_person_name(name: str) -> bool:
    """判断一个字符串是否可能是人名。

    拒绝三类写成姓名的内容：模型的行文（"经逐条网络搜索核实"）、
    头衔串（"Fellow of the IEEE"）、机构或职务。

    Args:
        name: 待判定的字符串。

    Returns:
        True 表示可以当人名使用。
    """

    text = (name or "").strip()
    if not text or len(text) > 40:
        return False
    base, alias = _split_alias(text)
    if alias:
        return is_person_name(base) and is_person_name(alias)
    if any(ch in _NAME_PUNCT for ch in text) or "\n" in text or "\t" in text:
        return False
    if re.search(r"\d", text):
        return False
    lowered = text.lower()
    if any(token in lowered for token in _NON_PERSON_TOKENS):
        return False
    if text.endswith((":", "：")):
        return False
    if is_han(text):
        han = re.sub(r"[^\u4e00-\u9fff]", "", text)
        if not 2 <= len(han) <= 6:
            return False
        # 汉字名里混入成串拉丁字符，多半是拼接出来的说明。
        latin = re.sub(r"[^A-Za-z]", "", text)
        return len(latin) <= 2
    tokens = text.replace(",", " ").split()
    if not 1 < len(tokens) <= 6:
        return False
    for token in tokens:
        bare = token.strip(".'-")
        if not bare:
            return False
        if bare.lower() in _NAME_STOPWORDS:
            return False
        if bare.lower() in _NAME_PARTICLES or len(bare) == 1:
            # 连接词与单字母缩写（"Philip S. Yu"）都合法。
            continue
        if bare.lower() in _NON_NAME_WORDS:
            return False
        if not bare[0].isupper():
            return False
        if not re.fullmatch(r"[^\W\d_](?:[^\W\d_]|['\-])*", bare, re.UNICODE):
            return False
    return True


def split_clauses(text: str) -> list[str]:
    """按分号、顿号、逗号切分子句，括号内的分隔符不切。

    Args:
        text: 原始荣誉 / 职务串。

    Returns:
        子句列表，保持原顺序。
    """

    clauses: list[str] = []
    buffer: list[str] = []
    depth = 0
    for char in text or "":
        if char in "（(【[":
            depth += 1
        elif char in "）)】]":
            depth = max(0, depth - 1)
        if depth == 0 and char in "；;、，,\n":
            clause = "".join(buffer).strip()
            if clause:
                clauses.append(clause)
            buffer = []
            continue
        buffer.append(char)
    tail = "".join(buffer).strip()
    if tail:
        clauses.append(tail)
    return clauses


def is_negated(clause: str) -> bool:
    """子句是否在被否定的语境里（"无（不符合院士标准）"）。"""

    return bool(_NEGATION.search((clause or "").strip()))


def classify_clause(clause: str) -> list[tuple[str, str]]:
    """判定单个子句命中的层级，返回 (层级, 原文片段)。

    一个子句可能同时命中多个层级（"IEEE Fellow、加拿大工程院院士" 切分后不会），
    调用方按 ``TIER_PRIORITY`` 取最高。
    """

    text = (clause or "").strip()
    if not text or is_negated(text):
        return []
    hits: list[tuple[str, str]] = []
    if _CN_ACADEMY.search(text):
        hits.append((TIER_ACADEMICIAN_CN, _CN_ACADEMY.search(text).group(0)))
    elif _ANY_ACADEMICIAN.search(text) or _FOREIGN_ACADEMY.search(text) or _FELLOW_OF_ACADEMY.search(text):
        match = _ANY_ACADEMICIAN.search(text) or _FOREIGN_ACADEMY.search(text) or _FELLOW_OF_ACADEMY.search(text)
        hits.append((TIER_ACADEMICIAN_OTHER, match.group(0)))
    if _AWARD.search(text) and not _AWARD_WEAK.search(text):
        hits.append((TIER_AWARD, _AWARD.search(text).group(0)))
    if _FELLOW.search(text):
        hits.append((TIER_FELLOW, _FELLOW.search(text).group(0)))
    if _TALENT.search(text):
        match = _TALENT.search(text)
        # 省市级、校级人才计划不按国家级计。
        prefix = text[max(0, match.start() - 4):match.start()]
        if not re.search(r"[省市自治区]|校级|教育部", prefix):
            hits.append((TIER_TALENT, match.group(0)))
    if _INDUSTRY_ROLE.search(text) and any(inst in text.lower() for inst in _TOP_INSTITUTIONS):
        hits.append((TIER_INDUSTRY, _INDUSTRY_ROLE.search(text).group(0)))
    if _LEADERSHIP.search(text):
        hits.append((TIER_LEADERSHIP, _LEADERSHIP.search(text).group(0)))
    return hits


def derive_tier(*texts: str) -> tuple[str, list[dict]]:
    """从荣誉、职务等文本推导层级。

    Args:
        *texts: 逐字段的文本（先荣誉后职务），各字段独立判定，
            一个字段里的否定不会影响另一个字段。

    Returns:
        ``(层级, 证据列表)``。证据项形如
        ``{"tier": ..., "span": ..., "clause": ...}``；无命中时为 ``未达判定标准``。
    """

    evidence: list[dict] = []
    for text in texts:
        if (text or "").strip().lower() in _TIER_LABELS:
            continue
        for clause in split_clauses(text or ""):
            for tier, span in classify_clause(clause):
                evidence.append({"tier": tier, "span": span, "clause": clause})
    if not evidence:
        return TIER_UNQUALIFIED, []
    found = {item["tier"] for item in evidence}
    for tier in TIER_PRIORITY:
        if tier in found:
            return tier, evidence
    return TIER_UNQUALIFIED, evidence


def pinyin_keys(name: str) -> set[str]:
    """姓名归一键，用于跨语种同一人合并。

    汉字名按“姓 + 名”转拼音；拉丁名同时给出“末词作姓”与“首词作姓”两种读法，
    以兼容 ``Kai Yu`` 与 ``Li Fei-Fei`` 两种书写习惯。真伪由调用方的
    机构 / 施引论文交集把关，单靠键相同不合并。

    Args:
        name: 姓名原文。

    Returns:
        归一键集合；无法归一时返回空集。
    """

    text = (name or "").strip()
    if not text:
        return set()
    if is_han(text):
        han = re.sub(r"[^\u4e00-\u9fff]", "", text)
        if not han:
            return set()
        surname = han[:2] if han[:2] in _COMPOUND_SURNAMES else han[:1]
        given = han[len(surname):]
        if not given:
            return set()
        try:
            from pypinyin import Style, lazy_pinyin
        except ImportError:  # pragma: no cover - 依赖缺失时退化为不合并
            return set()
        syllables = lazy_pinyin(surname + given, style=Style.NORMAL)
        return {"".join(syllables).lower()}
    tokens = [token.strip(".'-") for token in text.replace(",", " ").split() if token.strip(".'-")]
    tokens = [token for token in tokens if token.lower() not in _NAME_PARTICLES]
    if len(tokens) < 2:
        return set()
    keys = set()
    for family_index in (len(tokens) - 1, 0):
        family = tokens[family_index]
        given = [token for index, token in enumerate(tokens) if index != family_index]
        keys.add((family + "".join(given)).replace("-", "").replace(" ", "").lower())
    return {key for key in keys if key}


_GENERIC_INSTITUTION_TOKENS = {
    "university", "institute", "college", "department", "school", "laboratory", "laboratories",
    "research", "science", "sciences", "technology", "engineering", "national", "academy",
    "china", "beijing", "shanghai", "center", "centre", "group", "labs", "faculty",
    "大学", "学院", "研究所", "研究院", "实验室", "公司", "中心", "集团", "技术", "科学",
}


def _institution_tokens(value: str) -> set[str]:
    """机构名去掉通用词后的标识词，用于判断两条记录是否同一单位。"""

    text = (value or "").lower()
    latin = {token for token in re.findall(r"[a-z]{4,}", text)
             if token not in _GENERIC_INSTITUTION_TOKENS}
    han = {token for token in re.findall(r"[\u4e00-\u9fff]{2,}", text)
           if token not in _GENERIC_INSTITUTION_TOKENS}
    return latin | han


def _institution_key(value: str) -> str:
    """机构名归一，用于判断两条记录是否同一单位。"""

    return re.sub(r"[\s\W_]+", "", (value or "").lower())[:40]


def _same_institution(left: str, right: str) -> bool:
    """两条记录的机构是否可判为同一单位。

    归一后完全一致，或去掉“大学 / 学院 / University”一类通用词后仍有共同标识词，
    都算同一单位；任一侧缺失时不做否定判断。
    """

    if not left or not right:
        return True
    if _institution_key(left) == _institution_key(right):
        return True
    return bool(_institution_tokens(left) & _institution_tokens(right))


def canonicalize(rows: Sequence[dict]) -> tuple[list[dict], list[dict]]:
    """把同一人的中英文写法并成一个展示名。

    姓名归一键相同只是必要条件（"Yang Liu" 与 "刘洋" 归一到同一键，但可能是两个人），
    因此还要求机构归一后一致，或有一侧机构缺失。两条都对不上的保持原样。

    Args:
        rows: 含 ``Name`` / ``Institution`` 字段的记录。

    Returns:
        ``(归一后的记录, 合并明细)``。
    """

    records = [dict(row) for row in rows]
    if not records:
        return [], []

    institutions = [str(row.get("Institution") or row.get("institution") or "")
                    for row in records]
    keysets = [pinyin_keys(row.get("Name") or row.get("name") or "") for row in records]

    parent = list(range(len(records)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    by_key: dict[str, list[int]] = {}
    for index, keys in enumerate(keysets):
        for key in keys:
            by_key.setdefault(key, []).append(index)

    for indexes in by_key.values():
        for position, left in enumerate(indexes):
            for right in indexes[position + 1:]:
                if not _same_institution(institutions[left], institutions[right]):
                    continue
                union(left, right)

    clusters: dict[int, list[int]] = {}
    for index in range(len(records)):
        clusters.setdefault(find(index), []).append(index)

    merged: list[dict] = []
    canonical_of: dict[int, str] = {}
    for members in clusters.values():
        names = [str(records[index].get("Name") or "").strip() for index in members]
        distinct = sorted(set(name for name in names if name))
        if len(distinct) == 1:
            for index in members:
                canonical_of[index] = distinct[0]
            continue
        han_names = [name for name in distinct if is_han(name)]
        latin_names = [name for name in distinct if not is_han(name)]
        if han_names and latin_names:
            primary = max(han_names, key=lambda value: names.count(value))
            alias = max(latin_names, key=lambda value: names.count(value))
            canonical = f"{primary}（{alias}）"
        else:
            canonical = max(distinct, key=lambda value: names.count(value))
        for index in members:
            canonical_of[index] = canonical
        merged.append({
            "canonical": canonical,
            "aliases": distinct,
            "institutions": sorted({institutions[index][:60] for index in members if institutions[index]}),
            "records": len(members),
        })

    normalized = [{**records[index], "Name": canonical_of[index]}
                  for index in range(len(records))]
    return normalized, merged


def normalize_records(rows: Iterable[dict]) -> tuple[list[dict], dict]:
    """归一学者记录：剔除非人名、合并重名写法、重算层级。

    Args:
        rows: 来自解析结果或导出表的记录，字段为 ``Name`` / ``Institution`` /
            ``Job`` / ``Title`` / ``CitingPaper`` 等。

    Returns:
        ``(记录列表, 报告)``。报告含剔除明细、合并明细、层级改判与层级分布，
        可直接写入 JSON 复核。
    """

    kept: list[dict] = []
    dropped: list[dict] = []
    for row in rows:
        name = (row.get("Name") or row.get("name") or "").strip()
        if not is_person_name(name):
            dropped.append({"name": name, "reason": "不是人名", "title": (row.get("Title") or "")[:80]})
            continue
        kept.append(dict(row))

    canonical_rows, merged = canonicalize(kept)

    changed: list[dict] = []
    tier_counter: dict[str, int] = {}
    for row in canonical_rows:
        honors = (row.get("Title") or row.get("titles") or "").strip()
        position = (row.get("Job") or row.get("position") or "").strip()
        tier, evidence = derive_tier(honors, position)
        previous = (row.get("两院院士/其他院士/Fellow") or "").strip()
        row["两院院士/其他院士/Fellow"] = tier
        if previous != tier:
            changed.append({"name": row.get("Name"), "from": previous or "", "to": tier,
                            "span": evidence[0]["span"] if evidence else ""})
        tier_counter[tier] = tier_counter.get(tier, 0) + 1

    unique_names = {row.get("Name") for row in canonical_rows}
    report = {
        "schema_version": SCHEMA_VERSION,
        "records_in": len(kept) + len(dropped),
        "records_out": len(canonical_rows),
        "unique_names": len(unique_names),
        "dropped": dropped,
        "merged": merged,
        "tier_changes": changed,
        "tier_counts": dict(sorted(tier_counter.items(), key=lambda item: -item[1])),
        "top_tier_names": len({row.get("Name") for row in canonical_rows
                               if row.get("两院院士/其他院士/Fellow") in TOP_TIERS}),
    }
    return canonical_rows, report


def level_for(title: str, job: str = "") -> str:
    """单条记录的层级，供导出环节逐行调用。"""

    tier, _ = derive_tier(title or "", job or "")
    return tier
