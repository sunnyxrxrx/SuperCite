"""学者身份消歧、职位/荣誉核验与影响力分级。

核心约束（与任务书一致）
------------------------
* 姓名相似度只作为辅助信号，权重上限 0.10，且单独不足以触发合并。
* 触发合并必须满足：命中确定性锚点（ORCID / OpenAlex ID / 个人主页 / 论文署名 ID），
  或（得分 >= 0.62 且至少两项非姓名信号一致）。
* 存在硬冲突（如两侧 ORCID 不同、机构与研究方向均不重合）时一律不合并。
* 无法确认时保留多个实体并标记 ``needs_review``，绝不猜测。
"""
from __future__ import annotations

import csv
import json
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

SCHEMA_VERSION = "1.0"

# ---------------------------------------------------------------------------
# 目标学者画像
# ---------------------------------------------------------------------------

RESEARCH_DIRECTION_SYNONYMS = {
    "speech recognition": ["speech recognition", "asr", "automatic speech", "acoustic model", "语音识别"],
    "speech synthesis": ["speech synthesis", "tts", "text-to-speech", "vocoder", "语音合成"],
    "spoken dialogue": ["dialogue", "spoken language understanding", "slot filling", "对话", "口语理解"],
    "natural language processing": ["natural language", "nlp", "language model", "semantic parsing", "自然语言"],
    "speaker verification": ["speaker verification", "speaker recognition", "声纹"],
    "multimodal": ["multi-modal", "multimodal", "audio-language", "speech llm", "多模态"],
}


def normalize_text(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value or "").casefold().split())


def is_han(value: str) -> bool:
    return bool(re.fullmatch(r"[\u4e00-\u9fff·\s]{2,}", unicodedata.normalize("NFKC", value or "").strip()))


@dataclass
class TargetProfile:
    """待核验学者的输入画像。全部字段来自用户输入或权威来源，不含推测。"""

    canonical_name: str
    name_variants: list[str] = field(default_factory=list)
    orcid: str = ""
    openalex_id: str = ""
    homepage: str = ""
    affiliations: list[str] = field(default_factory=list)
    research_directions: list[str] = field(default_factory=list)
    known_coauthors: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, payload: dict) -> "TargetProfile":
        return cls(
            canonical_name=payload.get("canonical_name") or "",
            name_variants=list(payload.get("name_variants") or []),
            orcid=re.sub(r"^https?://orcid\.org/", "", payload.get("orcid") or "", flags=re.I).upper(),
            openalex_id=re.sub(r"^https?://openalex\.org/", "", payload.get("openalex_id") or "", flags=re.I).upper(),
            homepage=(payload.get("homepage") or "").rstrip("/"),
            affiliations=list(payload.get("affiliations") or []),
            research_directions=list(payload.get("research_directions") or []),
            known_coauthors=list(payload.get("known_coauthors") or []),
        )

    @property
    def names(self) -> list[str]:
        names = [self.canonical_name, *self.name_variants]
        return [n for n in dict.fromkeys(names) if n]

    def direction_keywords(self) -> set[str]:
        keys: set[str] = set()
        for direction in self.research_directions:
            lowered = normalize_text(direction)
            keys.add(lowered)
            for canonical, synonyms in RESEARCH_DIRECTION_SYNONYMS.items():
                if canonical in lowered or any(s in lowered for s in synonyms):
                    keys.update(normalize_text(s) for s in synonyms)
                    keys.add(canonical)
        return keys


# ---------------------------------------------------------------------------
# 身份记录
# ---------------------------------------------------------------------------

@dataclass
class IdentityRecord:
    """一条来源独立的身份观测。一个真人可能对应多条记录，这正是需要消歧的原因。"""

    record_id: str
    source: str                      # openalex | orcid | homepage | semantic_scholar | paper_signature
    display_name: str
    source_id: str = ""
    source_url: str = ""
    aliases: list[str] = field(default_factory=list)
    orcid: str = ""
    openalex_id: str = ""
    s2_id: str = ""
    homepage: str = ""
    institutions: list[str] = field(default_factory=list)
    institution_years: dict = field(default_factory=dict)
    topics: list[str] = field(default_factory=list)
    coauthors: list[str] = field(default_factory=list)
    works_count: int | None = None
    cited_by_count: int | None = None
    h_index: int | None = None
    language: str = "en"
    raw: dict = field(default_factory=dict)
    error: str = ""

    def all_names(self) -> list[str]:
        return [n for n in dict.fromkeys([self.display_name, *self.aliases]) if n]

    def all_institutions(self) -> set[str]:
        return {normalize_text(i) for i in self.institutions if i}


@dataclass
class MergeEdge:
    left: str
    right: str
    decision: str            # merge | review | distinct
    score: float
    anchors: list[str] = field(default_factory=list)
    signals: dict = field(default_factory=dict)
    conflicts: list[str] = field(default_factory=list)
    confidence: float = 0.0

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Entity:
    entity_id: str
    canonical_name: str
    record_ids: list[str] = field(default_factory=list)
    aliases: list[dict] = field(default_factory=list)      # {alias, script, source, evidence, confidence}
    orcid: str = ""
    openalex_ids: list[str] = field(default_factory=list)
    institutions: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)
    confidence: float = 0.0
    status: str = "confirmed"        # confirmed | merged | needs_review | distinct
    evidence: list[str] = field(default_factory=list)
    works_count: int | None = None
    cited_by_count: int | None = None
    h_index: int | None = None

    def as_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# 消歧判定
# ---------------------------------------------------------------------------

MERGE_THRESHOLD = 0.62
REVIEW_THRESHOLD = 0.40
NAME_WEIGHT = 0.10
INSTITUTION_WEIGHT = 0.32
TOPIC_WEIGHT = 0.22
COAUTHOR_WEIGHT = 0.26
IDENTIFIER_WEIGHT = 0.10


def _name_hit(record: IdentityRecord, target: TargetProfile) -> list[str]:
    target_names = {normalize_text(n) for n in target.names}
    hits = []
    for name in record.all_names():
        normalized = normalize_text(name)
        if normalized in target_names:
            hits.append(name)
            continue
        # 允许 "Yu, Kai" / "Kai Yu" 这类语序与逗号差异，但要求词集合完全一致。
        tokens = set(re.findall(r"[a-z\u4e00-\u9fff]+", normalized))
        for candidate in target_names:
            if tokens and tokens == set(re.findall(r"[a-z\u4e00-\u9fff]+", candidate)):
                hits.append(name)
                break
    return list(dict.fromkeys(hits))


def _institution_hit(record: IdentityRecord, target: TargetProfile) -> list[str]:
    target_insts = {normalize_text(i) for i in target.affiliations}
    hits = []
    for institution in record.institutions:
        normalized = normalize_text(institution)
        for candidate in target_insts:
            if normalized == candidate or (len(candidate) > 8 and (candidate in normalized or normalized in candidate)):
                hits.append(institution)
                break
    return list(dict.fromkeys(hits))


def _topic_hit(record: IdentityRecord, target: TargetProfile) -> list[str]:
    keywords = target.direction_keywords()
    hits = []
    for topic in record.topics:
        lowered = normalize_text(topic)
        if any(keyword and keyword in lowered for keyword in keywords):
            hits.append(topic)
    return list(dict.fromkeys(hits))


def _coauthor_hit(record: IdentityRecord, target: TargetProfile) -> list[str]:
    known = {normalize_text(name) for name in target.known_coauthors}
    return [name for name in record.coauthors if normalize_text(name) in known]


def evaluate_pair(record: IdentityRecord, target: TargetProfile) -> MergeEdge:
    """判定一条观测是否属于目标学者。返回可解释的边。"""

    anchors: list[str] = []
    conflicts: list[str] = []
    signals: dict = {}

    if target.orcid and record.orcid:
        if record.orcid == target.orcid:
            anchors.append(f"ORCID 相同：{record.orcid}")
        else:
            conflicts.append(f"ORCID 冲突：观测 {record.orcid} ≠ 目标 {target.orcid}")
    if target.openalex_id and record.openalex_id:
        if record.openalex_id == target.openalex_id:
            anchors.append(f"OpenAlex 作者 ID 相同：{record.openalex_id}")
        else:
            conflicts.append(f"OpenAlex 作者 ID 冲突：{record.openalex_id} ≠ {target.openalex_id}")
    if target.homepage and record.homepage:
        # 两侧都要做同样的尾斜杠与大小写归一，否则 "…/~kaiyu/" 与 "…/~kaiyu" 会被判成不同主页
        if record.homepage.rstrip("/").lower() == target.homepage.rstrip("/").lower():
            anchors.append(f"个人主页一致：{record.homepage}")

    name_hits = _name_hit(record, target)
    institution_hits = _institution_hit(record, target)
    topic_hits = _topic_hit(record, target)
    coauthor_hits = _coauthor_hit(record, target)
    identifier_hits = [i for i in [record.s2_id and f"Semantic Scholar ID {record.s2_id}"] if i]

    score = 0.0
    if name_hits:
        score += NAME_WEIGHT
        signals["name"] = {"score": NAME_WEIGHT, "detail": name_hits}
    if institution_hits:
        share = min(1.0, len(institution_hits) / max(1, len(record.institutions)))
        value = round(INSTITUTION_WEIGHT * max(0.7, share), 4)
        score += value
        signals["institution"] = {"score": value, "detail": institution_hits}
    if topic_hits:
        share = min(1.0, len(topic_hits) / max(3, len(record.topics)))
        value = round(TOPIC_WEIGHT * max(0.5, share), 4)
        score += value
        signals["topic"] = {"score": value, "detail": topic_hits[:6]}
    if coauthor_hits:
        value = round(COAUTHOR_WEIGHT * min(1.0, len(coauthor_hits) / 3), 4)
        score += value
        signals["coauthor"] = {"score": value, "detail": coauthor_hits[:8]}
    if identifier_hits:
        score += IDENTIFIER_WEIGHT
        signals["identifier"] = {"score": IDENTIFIER_WEIGHT, "detail": identifier_hits}

    score = round(min(score, 1.0), 4)
    independent = [key for key in ("institution", "topic", "coauthor", "identifier") if key in signals]

    if anchors and not conflicts:
        decision, confidence = "merge", 1.0
    elif conflicts:
        decision = "distinct"
        confidence = 0.0
    elif len(independent) >= 2 and score >= MERGE_THRESHOLD:
        decision, confidence = "merge", round(score, 4)
    elif score >= REVIEW_THRESHOLD:
        decision, confidence = "review", round(score, 4)
    else:
        decision, confidence = "distinct", round(score, 4)

    if decision == "distinct" and name_hits and not anchors and not conflicts:
        # 同名但无任何非姓名证据：保留为独立个体，标记待复核，而不是合并。
        decision, confidence = "review", round(score, 4)

    return MergeEdge(
        left="target", right=record.record_id, decision=decision, score=score,
        anchors=anchors, signals=signals, conflicts=conflicts, confidence=confidence,
    )


def resolve_identities(
    records: Iterable[IdentityRecord],
    target: TargetProfile,
) -> tuple[list[Entity], list[MergeEdge], dict]:
    records = list(records)
    edges: list[MergeEdge] = []
    merged: list[IdentityRecord] = []
    review: list[IdentityRecord] = []
    distinct: list[IdentityRecord] = []

    for record in records:
        if record.error:
            continue
        edge = evaluate_pair(record, target)
        edges.append(edge)
        if edge.decision == "merge":
            merged.append(record)
        elif edge.decision == "review":
            review.append(record)
        else:
            distinct.append(record)

    entity = _build_entity("SE-1", merged, target, "merged" if merged else "distinct")
    entities = [entity] if merged else []
    for index, record in enumerate(review, start=1):
        entities.append(_build_entity(f"SE-review-{index}", [record], target, "needs_review"))
    for index, record in enumerate(distinct, start=1):
        entities.append(_build_entity(f"SE-other-{index}", [record], target, "distinct"))

    stats = {
        "records_total": len(records),
        "person_records_total": len([r for r in records if r.source != "paper_signature"]),
        "persons_before": len(merged) + len(review),
        "persons_after": len([e for e in entities if e.status in {"merged", "needs_review"}]),
        "entities_total": len(entities),
        "merged_records": len(merged),
        "resolved_conflicts": len([e for e in edges if e.decision == "merge"]),
        "unconfirmed": len(review),
        "homonyms_rejected": len(distinct),
        "anchor_merges": len([e for e in edges if e.anchors and e.decision == "merge"]),
        "identifier_conflicts": len([e for e in edges if e.conflicts]),
    }
    return entities, edges, stats


def _build_entity(entity_id: str, records: list[IdentityRecord], target: TargetProfile, status: str) -> Entity:
    aliases: list[dict] = []
    institutions: list[str] = []
    topics: list[str] = []
    openalex_ids: list[str] = []
    orcid = ""
    evidence: list[str] = []
    for record in records:
        for name in record.all_names():
            aliases.append({
                "alias": name,
                "script": "han" if is_han(name) else "latin",
                "source": record.source,
                "source_url": record.source_url,
                "evidence": f"{record.source}:{record.record_id}",
                "confidence": 1.0 if normalize_text(name) in {normalize_text(n) for n in target.names} else 0.8,
            })
        institutions.extend(i for i in record.institutions if i)
        topics.extend(t for t in record.topics if t)
        if record.orcid:
            orcid = orcid or record.orcid
        if record.openalex_id:
            openalex_ids.append(record.openalex_id)
        if record.source == "paper_signature" and record.raw.get("signature_evidence"):
            evidence.append(record.raw["signature_evidence"])

    unique_aliases: dict[tuple, dict] = {}
    for alias in aliases:
        key = (normalize_text(alias["alias"]), alias["source"])
        if key not in unique_aliases or alias["confidence"] > unique_aliases[key]["confidence"]:
            unique_aliases[key] = alias

    names = list(dict.fromkeys(a["alias"] for a in unique_aliases.values()))
    canonical = target.canonical_name if target.canonical_name in names else (names[0] if names else target.canonical_name)
    works = [r.works_count for r in records if r.works_count]
    cites = [r.cited_by_count for r in records if r.cited_by_count]
    hindex = [r.h_index for r in records if r.h_index]
    confidence = round(max([1.0 if status == "merged" else 0.0] + [0.6] * bool(records)), 4)
    if status == "distinct":
        confidence = 0.0
    elif status == "needs_review":
        confidence = 0.35
    return Entity(
        entity_id=entity_id,
        canonical_name=canonical,
        record_ids=[r.record_id for r in records],
        aliases=list(unique_aliases.values()),
        orcid=orcid,
        openalex_ids=list(dict.fromkeys(openalex_ids)),
        institutions=list(dict.fromkeys(institutions)),
        topics=list(dict.fromkeys(topics))[:12],
        confidence=confidence,
        status=status,
        evidence=evidence,
        works_count=max(works) if works else None,
        cited_by_count=max(cites) if cites else None,
        h_index=max(hindex) if hindex else None,
    )


# ---------------------------------------------------------------------------
# 职位 / 荣誉抽取
# ---------------------------------------------------------------------------

CURRENT_YEAR = datetime.now(timezone.utc).year

NEGATION_MARKERS = ("无", "没有", "不是", "未", "非", "not ", "no ", "n/a", "无（")

# 招生/招聘语句里出现的 "PhD/master students" 不是本人的学位记录。
RECRUITMENT_HINT = re.compile(
    r"looking for|we are recruiting|positions? available|prospective students|"
    r"招生|招聘|招募|欢迎.{0,10}(?:报考|申请)",
    re.IGNORECASE,
)

POSITION_RULES = [
    # (rule_id, regex, category, 规范化标题, 优先级)
    # 优先级用于消解重叠匹配：高分规则命中的区间内，低分规则不再重复计入，
    # 避免 "Distinguished Professor" 同时产生 "Professor" 记录。
    ("distinguished_professor", r"distinguished professor|特聘教授", "current_position", "Distinguished Professor", 10),
    ("lab_head", r"head of the [^.;,]{3,60}?lab|实验室主任|实验室\s*主任", "current_position", "Head of Laboratory", 9),
    ("institute_director", r"director of (?:the )?[^.;,]{3,60}?institute|研究所所长|院长", "current_position", "Director of Institute", 9),
    ("chief_scientist", r"chief scientist|首席科学家", "current_position", "Chief Scientist", 8),
    ("co_founder", r"co-?founder|联合创始人", "current_position", "Co-founder", 8),
    ("professor", r"\bprofessor\b|教授|博导", "current_position", "Professor", 1),
    ("senior_research_associate", r"senior research associate|高级研究助理", "historical_position", "Senior Research Associate", 7),
    ("fellow", r"\bfellow of\b|\bFIEEE\b|\bFISCA\b|\bfellow\b|会士", "honor", "Fellow", 6),
    ("distinguished_member", r"distinguished member|杰出会员", "honor", "Distinguished Member", 6),
    ("academician", r"academician|院士", "honor", "Academician", 6),
    ("award", r"best paper award|test of time|杰出论文奖|优秀论文奖|最佳论文奖|outstanding paper award", "award", "Paper Award", 5),
    ("editor", r"associate editor|editor-in-chief|副主编|编委", "service_role", "Editor", 4),
    ("committee", r"technical committee|board member|program chair|general chair|area chair|steering committee|理事|委员|主席", "service_role", "Committee / Chair Role", 4),
    ("phd", r"\bph\.?d\.?\b|doctorate|博士学位", "education", "PhD", 3),
    ("bachelor", r"\bbachelor\b|master'?s? degree|本科学位|硕士学位", "education", "Bachelor / Master", 3),
]

_KNOWN_INSTITUTIONS = (
    r"Shanghai Jiao Tong University|University of Cambridge|Cambridge University|Tsinghua University|"
    r"AISpeech|Chinese Academy of Sciences|Peking University|Zhejiang University|"
    r"IEEE|ACM|ISCA|CCF|"
    r"上海交通大学|剑桥大学|清华大学|中国科学院|北京大学|浙江大学|思必驰|中国计算机学会"
)
# 通用机构名：英文机构不再写死名单，换目标学者后仍能认出
# “University of Edinburgh”“Stanford University”这类写法。
# 中文机构仍走已知名单：不加约束的通配会把“他在清华大学”整段吞进来，
# 抽错比抽不到更糟，缺机构时回落到目标学者的已知机构。
_GENERIC_INSTITUTION = (
    r"(?:University|Institute|College) of [A-Z][A-Za-z&.'\-]*(?:\s[A-Z][A-Za-z&.'\-]*){0,3}"
    r"|[A-Z][A-Za-z&.'\-]*(?:\s[A-Z][A-Za-z&.'\-]*){0,3}\s(?:University|Institute|College|Laboratory|Academy)"
)
_KNOWN_LIST = frozenset(_KNOWN_INSTITUTIONS.replace("\n", "").split("|"))
INSTITUTION_PATTERN = re.compile(r"((?:" + _KNOWN_INSTITUTIONS + r")|(?:" + _GENERIC_INSTITUTION + r"))")


INSTITUTION_CANONICAL = {
    "上海交通大学": "Shanghai Jiao Tong University",
    "思必驰": "AISpeech",
    "清华大学": "Tsinghua University",
    "剑桥大学": "University of Cambridge",
    "Cambridge University": "University of Cambridge",
    "中国科学院": "Chinese Academy of Sciences",
    "北京大学": "Peking University",
    "浙江大学": "Zhejiang University",
    "中国计算机学会": "CCF",
}

# 年份区间：`2019–2024`、右端开放的 `2019–present`、中文 `2019 年至今` 都算一条区间。
YEAR_RANGE = re.compile(
    r"\((?:19|20)\d{2}\s*[-–—~至]\s*(?:(?:19|20)\d{2}|present|now|today|至今|今)\)"
    r"|(?:19|20)\d{2}\s*[-–—~至]\s*(?:(?:19|20)\d{2}|present|now|today|至今|今)",
    re.IGNORECASE,
)
YEAR_SINGLE = re.compile(r"(?:since|from|in)\s+((?:19|20)\d{2})|((?:19|20)\d{2})\s*年(?:起|至今)?")

# 机构起始年：主页常以“2012 年回国加入/创立某机构”交代任职起点，而不是逐个头衔注明授予年。
# 这类句子可以把起始年记到机构名下，供同机构的现任职位引用；没有这类句子就留空。
JOIN_MARKERS = re.compile(
    r"\bjoined\b|\bfounded\b|\bfounding\b|\bestablished\b|\bmoved to\b|"
    r"加入|入职|任教|回国|创立|创建|组建",
    re.IGNORECASE,
)

CURRENT_MARKERS = ("currently", "is a ", "is an ", "am a ", "is the ", "am the ",
                   "serve as", "serves as", "现任", "目前", "现为", "现担任", "任职于", "担任")
PAST_MARKERS = ("served as", "used to", "was a ", "was an ", "曾任", "曾担任", "担任过",
                "worked as", "此前担任")

# 这些规则描述高校/研究机构内的学术职位，缺机构时可回落到目标学者已知机构；
# 企业类头衔（首席科学家、联合创始人）不回落到高校，避免"把企业职位挂到大学名下"。
ACADEMIC_RULES = {"distinguished_professor", "professor", "lab_head", "institute_director", "phd", "bachelor"}


def _sentences(text: str) -> list[str]:
    text = text or ""
    # 保护常见缩写，避免 "U.K. in 2006" 被切成两句而丢失年份
    for pattern, replacement in (
        (r"\bU\.K\.", "UK"), (r"\bU\.S\.A?\.", "USA"), (r"\bPh\.D\.", "PhD"),
        (r"\bet al\.", "et al"), (r"\be\.g\.", "eg"), (r"\bi\.e\.", "ie"), (r"\bvs\.", "vs"),
    ):
        text = re.sub(pattern, replacement, text)
    chunks = re.split(r"(?<=[.;!?])\s+(?=[A-Z\u4e00-\u9fff])|。|；|\n+", text)
    return [" ".join(chunk.split()) for chunk in chunks if chunk and chunk.strip()]


def _clauses(sentence: str) -> list[str]:
    """把长句按并列关系切成分句，使"头衔—机构"在分句内配对，避免整句共用第一个机构。"""

    parts = re.split(
        r"，|；|;|,\s*(?:as well as|and also|while)\s+|,\s*(?=(?:a|an|the)\s+[a-z])",
        sentence,
    )
    return [" ".join(part.split()) for part in parts if part and part.strip()]


def _status_for(category: str, sentence: str, start_year: int | None, end_year: int | None,
                *, context: str = "") -> tuple[str, float]:
    """判定记录的时效状态。

    ``sentence`` 是头衔所在分句，``context`` 是所在整句：分句常被连接词切走谓语
    （"as well as the co-founder and chief scientist of AISpeech"），只看分句会把
    现任职位误判为状态不明，因此分句判不出时回退到整句的时态。
    """

    if category == "education":
        return "former", 0.9
    if category == "award":
        # 奖项的授予年份来源页通常不写，状态列按“获奖”渲染，不参与在任/曾任判断。
        return "unverified", 0.6
    if end_year is not None:
        return ("former" if end_year < CURRENT_YEAR else "current"), 0.9
    lowered = normalize_text(sentence)
    wider = normalize_text(context or "")
    if category == "honor":
        if any(marker in lowered for marker in ("无", "not ", "no ")):
            return "unverified", 0.3
        return "current", 0.75 if any(m in lowered for m in CURRENT_MARKERS) else 0.6
    if any(marker in lowered or marker in wider for marker in PAST_MARKERS):
        return "former", 0.7
    if any(marker in lowered or marker in wider for marker in CURRENT_MARKERS):
        return "current", 0.85
    if start_year is not None:
        return "current", 0.8
    return "unverified", 0.55


def _header_lines(units: list[str]) -> list[str]:
    """页面顶部连续短行（主页头衔块），返回行列表以便调用方跳过它们。"""

    if not units:
        return []
    head = []
    for line in units[:12]:
        # 成句的正文（以句号收尾、或过长）不算头衔块，避免把正文再抽一遍
        if len(line) > 80 or line.rstrip().endswith((".", "。")):
            break
        head.append(line)
    return head


def _header_block(units: list[str]) -> str:
    """把顶部头衔行拼成可匹配的块（主页头衔通常被换行拆散）。"""

    return " / ".join(_header_lines(units))[:600]


def _role_matches(sentence: str) -> list[dict]:
    matches: list[dict] = []
    for rule_id, pattern, category, title, priority in POSITION_RULES:
        for match in re.finditer(pattern, sentence, flags=re.I):
            matches.append({
                "rule_id": rule_id, "category": category, "title": title, "priority": priority,
                "start": match.start(), "end": match.end(), "text": match.group(0),
            })
    # 高优先级匹配覆盖的区间内，低优先级匹配不重复计入
    kept: list[dict] = []
    for match in sorted(matches, key=lambda m: (-m["priority"], m["start"])):
        if any(other["priority"] > match["priority"] and other["start"] <= match["start"]
               and match["end"] <= other["end"] for other in matches):
            continue
        if any(k["rule_id"] == match["rule_id"] and k["start"] == match["start"] for k in kept):
            continue
        kept.append(match)
    return sorted(kept, key=lambda m: m["start"])


def _year_ranges(sentence: str) -> list[tuple[int, int, int | None]]:
    """取出句子里的年份区间，返回 ``(位置, 起始年, 结束年)``。

    右端开放的区间（``2019–present``）结束年为 ``None``，表示"自 2019 年起"。
    """

    ranges = []
    for match in YEAR_RANGE.finditer(sentence):
        years = re.findall(r"(?:19|20)\d{2}", match.group(0))
        if not years:
            continue
        end = int(years[1]) if len(years) > 1 else None
        ranges.append((match.start(), int(years[0]), end))
    return ranges


def _pick_years(role_start: int, ranges: list[tuple[int, int, int | None]],
                *, allow_backward: bool = False) -> tuple[int | None, int | None]:
    following = [item for item in ranges if item[0] >= role_start]
    if following:
        start, first, second = min(following, key=lambda item: item[0])
        if role_start == 0 or start - role_start <= 220:
            return first, second
        return None, None
    if allow_backward:
        # 教育/过往职位常写成"2006 年毕业，随后在此任职"，年份在头衔之前。
        previous = [item for item in ranges if item[0] < role_start]
        if previous:
            start, first, _ = max(previous, key=lambda item: item[0])
            if role_start - start <= 220:
                return first, None
    return None, None


def _institution_years(text: str, default_institution: str) -> dict[str, int]:
    """从"2012 年回国加入/创立某机构"这类句子取机构起始年。

    机构侧同时接受全名与首字母缩写（``Shanghai Jiao Tong University`` / ``SJTU``）；
    缩写由机构名现算，不维护缩写表，换学者后仍可用。只收句子中同时出现
    起始动词与四位年份的情形，其余一律不推断。
    """

    target = (default_institution or "").strip()
    if not target:
        return {}
    initials = "".join(word[0] for word in re.findall(r"[A-Za-z]+", target)).lower()
    if len(initials) < 2:
        return {}
    abbreviation = re.compile(r"\b" + re.escape(initials) + r"\b", re.IGNORECASE)
    years: list[int] = []
    for sentence in _sentences(text):
        if not JOIN_MARKERS.search(sentence):
            continue
        found = re.findall(r"(?:19|20)\d{2}", sentence)
        if not found:
            continue
        # 中英文机构名都要认：中文页写作"在上海交通大学创立…"，英文页写作"joined SJTU"。
        mentioned = {_canonical_institution(m.group(1)).lower()
                     for m in INSTITUTION_PATTERN.finditer(sentence)}
        if target.lower() in mentioned or abbreviation.search(sentence):
            years.append(int(found[0]))
    # 同一机构出现多次时取最早的一次，作为该机构的起始年。
    return {target: min(years)} if years else {}


def _award_title(clause: str, role_start: int, role_end: int, fallback: str) -> str:
    """还原被泛化成 "Paper Award" 的奖项全名（如 ``ISCA ... Best Paper Award``）。

    奖项在主页上常并列成一串、没有分隔符，只能按词形回退：从 "Best Paper Award"
    往前连续取大写词与连接词，遇到分界词（Award/Prize/Honor…）或小写词即停，
    这样既保留主办方，也不会把上一条奖项的尾部并进来。
    """

    base = clause[role_start:role_end].strip()
    if not re.match(r"(?:Best|Outstanding)", base, re.IGNORECASE):
        # 中文表述（"优秀论文奖"）本身就是奖项名，按原文保留。
        return base or fallback
    tokens = clause[max(0, role_start - 90): role_start].replace("/", " ").split()
    stop = {"award", "awards", "prize", "honor", "medal", "winner", "paper", "thesis"}
    connect = {"of", "and", "on", "for", "in"}
    prefix: list[str] = []
    for token in reversed(tokens):
        word = token.strip(",;:")
        if word.lower() in stop:
            break
        if word[:1].isupper() or word.lower() in connect:
            prefix.insert(0, word)
            if len(prefix) >= 8:
                break
            continue
        break
    label = " ".join(prefix + [base])
    return re.sub(r"\s+", " ", label).strip(" ,;") or fallback


def _canonical_institution(value: str) -> str:
    value = (value or "").strip()
    return INSTITUTION_CANONICAL.get(value, value)


def _institution_near(sentence: str, role_start: int) -> str:
    """取离头衔关键词最近的机构提及（前后都看，按字符距离排序）。"""

    candidates = []
    for match in INSTITUTION_PATTERN.finditer(sentence):
        distance = role_start - match.start() if match.start() <= role_start else match.start() - role_start
        if distance <= 240:
            # 名单内的机构优先于自由匹配："Machine Intelligence Institute of ... at
            # Shanghai Jiao Tong University" 应记作大学，而不是把下属实验室当成任职单位。
            curated = 0 if match.group(1) in INSTITUTION_CANONICAL or match.group(1) in _KNOWN_LIST else 1
            candidates.append((curated, distance, match.start(), match.group(1)))
    if not candidates:
        return ""
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    return _canonical_institution(candidates[0][3])


def _window(sentence: str, start: int, end: int) -> str:
    return sentence[max(0, start - 80): min(len(sentence), end + 120)]


def _refine_title(role: dict, window: str, institution: str = "", clause: str = "") -> str:
    rule_id, title = role["rule_id"], role["title"]
    lowered = normalize_text(window)
    if rule_id == "fellow":
        for key, label in (("ieee", "IEEE Fellow"), ("isca", "ISCA Fellow"), ("acm", "ACM Fellow"),
                           ("aaai", "AAAI Fellow"), ("acl", "ACL Fellow"), ("ccf", "CCF Fellow")):
            if key in lowered:
                return label
        if institution in {"IEEE", "ISCA", "ACM", "CCF"}:
            return f"{institution} Fellow"
        return "Fellow"
    if rule_id == "distinguished_member":
        if "ccf" in lowered or "中国计算机学会" in window or institution == "CCF":
            return "CCF Distinguished Member"
        return title
    if rule_id == "lab_head":
        match = re.search(r"head of the ([^,.;/]{3,60}?lab)", window, flags=re.I)
        return f"Head of {match.group(1).strip()}" if match else title
    if rule_id == "institute_director":
        match = re.search(r"director of (?:the )?([^,.;/]{3,60}?institute)", window, flags=re.I)
        return f"Director of {match.group(1).strip()}" if match else title
    if rule_id == "award":
        # 主页的奖项常并列成一串，抽取时被统一泛化为 "Paper Award"；
        # 这里按分句内的完整名称还原，保留主办方与奖项级别。
        return _award_title(clause or window, role["start"], role["end"], title)
    if rule_id == "committee":
        for key, label in (("council member", "Council Member"), ("coucil member", "Council Member"),
                           ("technical committee", "Technical Committee Member"),
                           ("board member", "Board Member"), ("program chair", "Program Chair"),
                           ("general chair", "General Chair"), ("area chair", "Area Chair"),
                           ("大会主席", "General Chair"), ("程序委员会主席", "Program Chair"),
                           ("领域主席", "Area Chair"), ("副主席", "Vice Chair"),
                           ("理事", "Council Member"), ("委员", "Committee Member")):
            if key in lowered or key in window:
                return label
    return title


def extract_positions(
    text: str,
    source_url: str,
    *,
    source_type: str = "homepage",
    language: str = "en",
    entity_id: str = "SE-1",
    verified_at: str | None = None,
    default_institution: str = "",
    stats: dict | None = None,
    header_mode: bool = False,
) -> list[dict]:
    """从权威页面文本中抽取职位/荣誉记录。

    每条记录都带 ``evidence_quote``（原文句子），便于人工复核；抽不到的字段留空而不是猜测。
    头衔与年份采用"就近配对"：年份区间归属于其前面最近的头衔关键词，
    因此"技术委员会(2017-2019)、理事(2024-2025)、副主编(2019-2024)"这类长句不会被错配。
    带否定语义的句子（如"无（未检索到院士）"）会被显式抑制并计数，不产生荣誉记录。
    """

    verified_at = verified_at or datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
    rows: list[dict] = []
    units = _sentences(text)
    # 机构起始年只对"现任于该机构"的记录生效，且来源句子必须同时含起始动词与年份。
    institution_years = {} if header_mode else _institution_years(text, default_institution)
    body_units = units
    if not header_mode:
        head_lines = _header_lines(units)
        header = _header_block(units)
        if header and len(units) > 1:
            rows.extend(extract_positions(
                header, source_url, source_type=source_type, language=language, entity_id=entity_id,
                verified_at=verified_at, default_institution=default_institution, stats=stats,
                header_mode=True,
            ))
            # 头衔块已单独处理过的行不再逐句重复抽取，避免同一头衔出现两条记录
            body_units = units[len(head_lines):]
    for sentence in body_units:
        if len(sentence) < 6:
            continue
        sentence_years = re.findall(r"(?:19|20)\d{2}", sentence)
        for clause in ([sentence] if header_mode else _clauses(sentence)):
            roles = _role_matches(clause)
            if roles and header_mode:
                roles = [r for r in roles if r["priority"] >= 9 or r["rule_id"] == "professor"]
            if not roles:
                continue
            ranges = [] if header_mode else _year_ranges(clause)
            clause_offset = max(0, sentence.find(clause))
            for role in roles:
                wide_window = _window(clause, role["start"], role["end"])
                if any(marker in normalize_text(wide_window) for marker in NEGATION_MARKERS):
                    if stats is not None:
                        stats["negated_suppressed"] = stats.get("negated_suppressed", 0) + 1
                    continue
                narrow = clause[max(0, role["start"] - 8): role["start"] + 80]
                start_year, end_year = _pick_years(role["start"], ranges)
                year_basis = "clause" if start_year else ""
                institution = _institution_near(clause, role["start"])
                if not institution and not header_mode:
                    # 分句里没有机构时，回到整句范围找（处理 "worked ... there" 这类指代）
                    institution = _institution_near(sentence, clause_offset + role["start"])
                if header_mode:
                    institution = default_institution
                elif not institution and role["rule_id"] in ACADEMIC_RULES:
                    institution = default_institution
                if not start_year:
                    if role["category"] == "education" and len(sentence_years) >= 1:
                        start_year = int(sentence_years[0])
                        year_basis = "sentence"
                        if len(sentence_years) >= 2 and end_year is None:
                            end_year = int(sentence_years[1])
                    elif role["category"] == "historical_position":
                        # "2006 年毕业，随后在此任职"：年份在头衔之前，只取起始年。
                        preceding = re.findall(r"(?:19|20)\d{2}", clause[: role["start"]])
                        if preceding and role["start"] - clause.find(preceding[-1]) <= 90:
                            start_year, year_basis = int(preceding[-1]), "sentence"
                    elif role["category"] == "service_role":
                        years = re.findall(r"(?:19|20)\d{2}", clause)
                        if len(years) >= 2:
                            start_year, end_year = int(years[0]), int(years[1])
                        elif years:
                            start_year = int(years[0])
                        year_basis = "clause" if start_year else ""
                if not start_year and role["category"] == "current_position":
                    # "2012 年加入/创立该机构"：把机构起始年记到现任职位上，并标记依据。
                    resolved = _canonical_institution(institution) or institution
                    if resolved in institution_years:
                        start_year, year_basis = institution_years[resolved], "institution"
                if header_mode:
                    # 主页顶部的姓名+头衔块是本人对当前任职的自述，标 current 但置信度低于正文。
                    status, confidence = "current", 0.6
                else:
                    status, confidence = _status_for(role["category"], wide_window, start_year, end_year,
                                                     context=sentence)
                if role["category"] == "education" and not (institution or start_year):
                    continue
                if role["category"] == "education":
                    # 学术组织缩写被误当作机构、招生语句、以及"学生名录"里的 (PhD, 2021.3-) 条目都要排除
                    if institution in {"IEEE", "ISCA", "ACM", "CCF"}:
                        if stats is not None:
                            stats["education_suppressed"] = stats.get("education_suppressed", 0) + 1
                        continue
                    if RECRUITMENT_HINT.search(clause) or re.search(
                            r"[\w\u4e00-\u9fff]\s*\((?:phd|ph\.d\.|master|bachelor|m\.s\.)[^)]{0,24}\)",
                            clause, flags=re.I):
                        if stats is not None:
                            stats["education_suppressed"] = stats.get("education_suppressed", 0) + 1
                        continue
                if role["rule_id"] == "editor" and "ieee/acm" in narrow.lower():
                    institution = "IEEE/ACM"
                title = _refine_title(role, narrow, institution, clause)
                if role["category"] == "honor":
                    for org in ("IEEE", "ISCA", "ACM", "CCF", "AAAI", "ACL"):
                        if title.startswith(f"{org} "):
                            institution = org
                            break
                rows.append({
                    "entity_id": entity_id,
                    "title": title,
                    "institution": institution,
                    "category": role["category"],
                    "status": status,
                    "start_year": start_year,
                    "end_year": end_year,
                    "year_basis": year_basis,
                    "source_url": source_url,
                    "verification_time": verified_at,
                    "confidence": round(confidence, 2),
                    "source_type": source_type,
                    "language": language,
                    "rule_id": role["rule_id"],
                    "evidence_quote": (wide_window if header_mode else clause)[:300],
                })
    if not header_mode and institution_years:
        # 顶部头衔块走的是嵌套调用，拿不到机构起始年，这里统一补一次。
        for row in rows:
            if row["category"] != "current_position" or row["start_year"]:
                continue
            resolved = _canonical_institution(row["institution"]) or row["institution"]
            if resolved in institution_years:
                row["start_year"] = institution_years[resolved]
                row["year_basis"] = "institution"
    return rows


def positions_from_orcid(
    employments: Iterable, source_url: str, entity_id: str = "SE-1", verified_at: str | None = None,
) -> list[dict]:
    verified_at = verified_at or datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
    rows = []
    for item in employments:
        status = "current" if (item.end_year is None or item.end_year >= CURRENT_YEAR) else "former"
        if item.end_year is None and item.start_year is None:
            status = "unverified"
        rows.append({
            "entity_id": entity_id,
            "title": item.role or "Professor",
            "institution": _canonical_institution(item.organization),
            "category": "current_position" if status != "former" else "historical_position",
            "status": status,
            "start_year": item.start_year,
            "end_year": item.end_year,
            "source_url": source_url,
            "verification_time": verified_at,
            "confidence": 0.9,
            "source_type": "orcid",
            "language": "en",
            "rule_id": "orcid_employment",
            "evidence_quote": f"ORCID employment record: {item.role} @ {item.organization}"
                              + (f", department {item.department}" if item.department else ""),
        })
    return rows


def detect_position_conflicts(rows: list[dict]) -> list[dict]:
    """可解释的职位冲突检测（不猜测，只报告）。"""

    conflicts: list[dict] = []
    by_title: dict[tuple, list[dict]] = {}
    for row in rows:
        key = (normalize_text(row["title"]), normalize_text(row["institution"]))
        by_title.setdefault(key, []).append(row)
    for (title, institution), group in by_title.items():
        statuses = {row["status"] for row in group}
        if {"current", "former"} <= statuses and not any(row.get("end_year") for row in group):
            conflicts.append({
                "type": "status_conflict",
                "detail": f"同一职位（{title} @ {institution or '机构缺失'}）同时被标为现任与历任，缺少年份证据",
                "records": [row["evidence_quote"] for row in group],
            })
    current_by_title: dict[str, set] = {}
    for row in rows:
        if row["status"] == "current" and row["category"] == "current_position" and row["institution"]:
            current_by_title.setdefault(row["title"].strip().lower(), set()).add(row["institution"])
    for title, institutions in current_by_title.items():
        # 同一"教授"头衔同时以现任身份挂在两个机构，属于需要人工判断的冲突
        if len(institutions) > 1 and ("professor" in title or "教授" in title):
            conflicts.append({
                "type": "title_at_two_institutions",
                "detail": f"“{title}”同时被标为多家机构的现任职位：{sorted(institutions)}",
                "records": sorted(institutions),
            })
    for row in rows:
        if row["category"] == "honor" and row["status"] == "current":
            same_title = [r for r in rows if r is not row and normalize_text(r["title"]) == normalize_text(row["title"])
                          and r["category"] != "honor"]
            if same_title:
                conflicts.append({
                    "type": "category_conflict",
                    "detail": f"“{row['title']}”同时被识别为荣誉与职位",
                    "records": [row["evidence_quote"], same_title[0]["evidence_quote"]],
                })
    return conflicts


# ---------------------------------------------------------------------------
# 影响力分级
# ---------------------------------------------------------------------------

TIER_RULES = {
    "S": [
        (r"nobel prize|诺贝尔奖", "国际顶级奖项：诺贝尔奖"),
        (r"turing award|图灵奖", "国际顶级奖项：图灵奖"),
        (r"fields medal|菲尔兹奖", "国际顶级奖项：菲尔兹奖"),
        (r"ieee medal of honor|ieee荣誉奖章", "国际顶级奖项：IEEE Medal of Honor"),
        (r"von neumann medal|冯·诺依曼奖章", "国际顶级奖项：IEEE von Neumann Medal"),
        (r"kyoto prize|京都奖", "国际顶级奖项：京都奖"),
    ],
    "A": [
        (r"中国科学院院士|中国工程院院士|academician of the chinese academy", "国家级学术机构院士"),
        (r"national academy of engineering|美国国家工程院", "国家级学术机构院士"),
        (r"national academy of sciences|美国国家科学院", "国家级学术机构院士"),
        (r"royal society|英国皇家学会", "国家级学术机构院士"),
        (r"academia europaea|欧洲科学院", "国家级/区域性学术机构院士"),
        (r"ieee fellow|FIEEE", "IEEE Fellow"),
        (r"isca fellow|FISCA", "ISCA Fellow"),
        (r"acm fellow", "ACM Fellow"),
        (r"aaai fellow", "AAAI Fellow"),
        (r"acl fellow", "ACL Fellow"),
        (r"ccf会士|ccf fellow|中国计算机学会会士", "CCF 会士"),
    ],
    "B": [
        (r"distinguished professor|特聘教授", "一流高校特聘教授"),
        (r"head of the [^.;]*?lab|实验室主任", "顶级实验室负责人"),
        (r"director of the [^.;]*?institute|研究所所长", "重要研究机构负责人"),
        (r"chief scientist|首席科学家", "重要研究团队/机构技术负责人"),
        (r"distinguished member|杰出会员", "重要学术组织杰出会员"),
    ],
    "C": [],
}


def classify_tier(texts: Iterable[tuple[str, str]]) -> dict:
    """依据文本证据给出 S/A/B/C 分级。

    ``texts`` 为 (source_url, text) 序列；只使用荣誉/职位表述，不使用引用量。
    """

    matches: list[dict] = []
    for source_url, text in texts:
        for sentence in _sentences(text or ""):
            lowered = normalize_text(sentence)
            if any(marker in lowered for marker in ("无", "not ", "no ", "不符合")):
                continue
            for tier in ("S", "A", "B"):
                for pattern, label in TIER_RULES[tier]:
                    if re.search(pattern, sentence, flags=re.I):
                        matches.append({
                            "tier": tier, "rule": label, "matched": pattern,
                            "evidence": sentence[:220], "source": source_url, "sentence": sentence,
                        })
    if not matches:
        return {"tier": "C", "label": "其他学术研究人员", "evidence": [], "note": "未检索到可核验的荣誉/职位证据"}
    best = min(("S", "A", "B", "C"), key=lambda t: ("S", "A", "B", "C").index(t) if any(m["tier"] == t for m in matches) else 9)
    labels = {"S": "国际顶级学术奖项获得者", "A": "院士 / 重要国际学术组织 Fellow", "B": "领域知名教授或重要研究团队负责人", "C": "其他学术研究人员"}
    evidence = [m for m in matches if m["tier"] == best]
    deduped: dict[str, dict] = {}
    for item in evidence:
        deduped.setdefault(item["rule"], item)
    return {"tier": best, "label": labels[best], "evidence": list(deduped.values())}


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

def write_json(path: Path, payload) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def write_csv(path: Path, rows: list[dict], columns: list[str]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: _csv_value(row.get(key)) for key in columns})


def _csv_value(value):
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return "" if value is None else value


ALIAS_COLUMNS = [
    "entity_id", "alias", "script", "is_canonical", "source", "source_url", "evidence", "confidence",
]
POSITION_COLUMNS = [
    "entity_id", "title", "institution", "category", "status", "start_year", "end_year",
    "source_url", "verification_time", "confidence", "source_type", "language", "evidence_quote",
    "year_basis",
]


def build_identity_payload(
    target: TargetProfile,
    entities: list[Entity],
    edges: list[MergeEdge],
    stats: dict,
    positions: list[dict],
    conflicts: list[dict],
    tier: dict,
    source_status: list[dict],
    generated_at: str | None = None,
) -> dict:
    generated_at = generated_at or datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    with_source = [row for row in positions if row.get("source_url")]
    stats = dict(stats)
    stats.update({
        "position_records": len(positions),
        "position_conflicts": len(conflicts),
        "verification_source_coverage": round(len(with_source) / len(positions), 4) if positions else 0.0,
        "current_positions": len([r for r in positions if r["status"] == "current" and r["category"] == "current_position"]),
        "historical_positions": len([r for r in positions if r["category"] == "historical_position"]),
        "former_records": len([r for r in positions if r["status"] == "former"]),
        "honors": len([r for r in positions if r["category"] == "honor"]),
        "unverified": len([r for r in positions if r["status"] == "unverified"]),
    })
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": generated_at,
        "target": asdict(target),
        "entities": [entity.as_dict() for entity in entities],
        "merge_edges": [edge.as_dict() for edge in edges],
        "positions": positions,
        "position_conflicts": conflicts,
        "tier": tier,
        "statistics": stats,
        "source_status": source_status,
        "notes": [
            "实体合并仅依据确定性锚点或（>=0.62 且至少两项非姓名信号），姓名相似度权重上限 0.10。",
            "无法确认的同名候选保留为独立实体并标记 needs_review，未做任何猜测式合并。",
            "职位记录区分 current_position / historical_position / honor / award / service_role / education。",
        ],
    }
