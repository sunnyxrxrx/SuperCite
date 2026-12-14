"""Typed action contracts shared by the LLM, runtime and replay tests."""

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, PositiveInt


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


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
    goals: list[str] = Field(min_length=1)
    provenance: dict[str, str] = {}
    target_limit: PositiveInt = 10
    paper_limit: PositiveInt = 50
    attempt_limit: PositiveInt | None = None

    fetch_target_limit: PositiveInt | None = None
    per_target: PositiveInt = 100
    rounds: PositiveInt = 30
    token_limit: PositiveInt | None = None
    request_limit: PositiveInt | None = None

    @property
    def attempt_cap(self):
        return self.attempt_limit or 2 * self.paper_limit


class Decision(Schema):
    reason: str = Field(min_length=1, max_length=500)
    goal_ids: list[str] = []
    based_on: list[str] = []
    goal_progress: dict[str, Literal["open", "partial", "resolved"]] = {}
    expected_gain: str = ""
    strategy: str | None = None
    open_questions: list[str] | None = None
    finding: str | None = None


class Discover(Decision):
    """查作品或补充检索署名变体，返回多视角概览。"""

    alias: str = ""


class Fetch(Decision):
    """为指定候选作品新增采集施引记录，limit 是每篇增量。"""

    target_ids: list[str] = Field(min_length=1)
    limit: PositiveInt


class Inspect(Decision):
    """仅查询已有候选池，不联网。分页查询。字段 cited_by_count annual year position corresponding venue ccf_rank H J cosine entity_count topic_match has_pdf。"""

    kind: Literal["target", "citing"]
    target_ids: list[str] = []
    keywords: list[str] = []
    include_reserve: bool = False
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

    count: int = Field(default=5, ge=1, le=10)
    alternate_relation: str = ""


class Review(Decision):
    """复核指定位置，用 reason 描述疑点。"""

    evidence_id: str


class Verify(Decision):
    """核验指定署名作者或指定引用关系中的候选作者。"""

    keys: list[str] = []
    relation_ids: list[str] = []


class Evidence(Decision):
    """根据关系ID、位置ID或学者键回查证据。"""

    ids: list[str] = Field(min_length=1, max_length=10)


class Finish(Decision):
    """结束并说明各项目标已解决或无法继续的依据，保留未知。"""

    goals: dict[str, str]
    unresolved: list[str]


TOOLS = dict(
    discover_scholar=Discover,
    fetch_citations=Fetch,
    inspect_candidates=Inspect,
    update_queue=Queue,
    investigate_papers=Read,
    review_evidence=Review,
    verify_scholars=Verify,
    inspect_evidence=Evidence,
    finish_investigation=Finish,
)
