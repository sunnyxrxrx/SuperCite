"""Typed action contracts shared by the LLM, runtime and replay tests."""

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


CitationUse = Literal["方法采用", "方法扩展", "资源复用", "实验比较", "评测协议", "明确评价", "明确正面评价"]
StopReason = Literal[
    "goals_covered", "reading_budget_exhausted", "candidate_pool_exhausted", "low_expected_gain"
]
STOP_LABELS = {
    "goals_covered": "调查目标已有证据支持",
    "reading_budget_exhausted": "阅读预算已用完",
    "candidate_pool_exhausted": "当前调查范围已无可补查候选",
    "low_expected_gain": "继续调查的预期收益低",
}


class CitationCheck(Schema):
    uses: list[CitationUse] = Field(min_length=1)
    match: Literal["any", "all"] = "all"
    work_names: list[str] = []
    per_work: bool = False


class Task(Schema):
    name: str
    published_name: str = ""
    institution: str = ""
    author_id: str = ""
    homepage: str = ""
    orcid: str = ""
    identity_fields: list[str] = []
    source: Literal["openalex", "semantic_scholar"] = "openalex"
    target_years: list[int] = []
    preferred_years: list[int] = []
    citing_years: list[int] = []
    required_topics: list[str] = []
    publication_types: list[str] = []
    preferred_works: list[str] = []
    required_works: list[str] = []
    preferences: list[str] = []
    coverage_topics: list[str] = []
    overall_impact: bool = False
    prioritize_renowned: bool = False
    goals: list[str] = Field(min_length=1)
    citation_checks: dict[str, CitationCheck] = {}
    provenance: dict[str, str] = {}
    target_limit: PositiveInt = 10
    paper_limit: PositiveInt = 50
    attempt_limit: PositiveInt | None = None

    fetch_target_limit: PositiveInt | None = None
    per_target: PositiveInt | None = None
    rounds: PositiveInt = 30
    token_limit: PositiveInt | None = None
    request_limit: PositiveInt | None = None

    @model_validator(mode="after")
    def check_goal_ids(self):
        if not self.citation_checks.keys() <= {f"G{i}" for i in range(1, len(self.goals) + 1)}:
            raise ValueError("citation_checks 的键必须对应 goals 的 G1、G2 等编号")
        return self

    @property
    def attempt_cap(self):
        return self.attempt_limit or 2 * self.paper_limit


class Decision(Schema):
    observation: str = Field(default="", description="首轮概括用户需求，后续概括上一轮实际结果")
    action: str = Field(default="", description="用一句自然语言说明本轮要对什么对象做什么")
    reason: str = Field(min_length=1, max_length=500)
    goal_ids: list[str] = []
    based_on: list[str] = []
    goal_progress: dict[str, Literal["open", "partial", "resolved"]] = {}
    expected_gain: str = ""
    strategy: str | None = Field(default=None, description="跨轮调查策略，有调整时更新")
    open_questions: list[str] | None = Field(default=None, description="尚未解决的问题完整清单，有变化时更新")
    finding: str | None = None


class Discover(Decision):
    """查作品或补充检索署名变体，返回多视角概览。"""

    alias: str = ""


class Fetch(Decision):
    """为指定候选作品新增采集施引记录，limit 是每篇增量。"""

    target_ids: list[str] = Field(min_length=1)
    limit: PositiveInt | None = None


class Inspect(Decision):
    """仅查询已有候选池，不联网。分页查询。字段 cited_by_count annual year position corresponding venue ccf_rank H J cosine entity_count topic_match has_pdf。"""

    kind: Literal["target", "citing"]
    target_ids: list[str] = []
    keywords: list[str] = []
    include_reserve: bool = False
    include_abstract: bool = False
    filters: dict = {}
    sort_by: list[str] = []
    weights: dict[str, float] = {}
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=15, ge=1, le=30)


class Queue(Decision):
    """整体替换待读关系列表。仅提供relation_ids和理由，自动推导代表作。"""

    relation_ids: list[str] = Field(min_length=1)


class Read(Decision):
    """按队列顺序读前 count 篇独立论文，或对指定已读关系尝试其他公开版本。"""

    target_id: str = ""
    count: int = Field(default=5, ge=1, le=10)
    alternate_relation: str = ""
    lead: str = ""


class Review(Decision):
    """复核指定位置，用 reason 描述疑点。"""

    evidence_id: str


class Verify(Decision):
    """核验指定署名作者或指定引用关系中的候选作者。"""

    target_id: str = ""
    keys: list[str] = []
    relation_ids: list[str] = []


class Evidence(Decision):
    """根据关系ID、位置ID或学者键回查证据。"""

    ids: list[str] = Field(min_length=1, max_length=10)


class Finish(Decision):
    """结束并说明各项目标已解决或无法继续的依据，保留未知。"""

    goals: dict[str, str]
    unresolved: list[str]
    stop_reason: StopReason | None = None


class PlanItem(Schema):
    target_id: str
    reason: str = Field(min_length=1)
    topics: list[str] = []
    goal_ids: list[str] = Field(min_length=1)


class PlanInvestigation(Decision):
    """选首轮代表作或补充新作，每篇提供目标、方向与理由，系统均衡分配每篇最多5篇试读。"""

    works: list[PlanItem] = Field(min_length=1)
    skipped: dict[str, str] = Field(default_factory=dict, description="无法纳入的方向或点名作品及原因")


class StartWork(Decision):
    """按计划采集一篇作品的施引并排序。仅正式回访时提供新线索。"""

    target_id: str
    new_lead: str = ""


class CloseWork(Decision):
    """结束当前作品，保留证据和缺口。结束后可选下一篇或结束整个调查。"""

    target_id: str = ""
    outcome: Literal["answered", "low_yield", "technical_block", "reserve_budget"]


TOOLS = dict(
    plan_investigation=PlanInvestigation,
    discover_scholar=Discover,
    fetch_citations=Fetch,
    inspect_candidates=Inspect,
    update_queue=Queue,
    investigate_papers=Read,
    review_evidence=Review,
    verify_scholars=Verify,
    inspect_evidence=Evidence,
    finish_investigation=Finish,
    start_work=StartWork,
    close_work=CloseWork,
)
