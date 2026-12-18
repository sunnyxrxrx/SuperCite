from __future__ import annotations

from citationclaw.skills.base import Skill
from citationclaw.skills.phase0_author_disambiguate import AuthorDisambiguateSkill
from citationclaw.skills.phase1_citation_fetch import CitationFetchSkill
from citationclaw.skills.phase2_author_intel import AuthorIntelSkill
from citationclaw.skills.phase2_metadata import MetadataCollectionSkill
from citationclaw.skills.phase2_pdf_authors import PDFAuthorsSkill
from citationclaw.skills.phase3_citation_extract import CitationExtractSkill
from citationclaw.skills.phase4_export import ExportSkill
from citationclaw.skills.phase4_scholar_assess import ScholarAssessSkill
from citationclaw.skills.phase5_report import ReportGenerateSkill


class SkillRegistry:
    """Simple registry for pipeline skills."""

    def __init__(self):
        self._skills = {}

    def register(self, skill):
        if not hasattr(skill, "name") or not hasattr(skill, "run"):
            raise TypeError(
                f"Expected a Skill with 'name' and 'run' attributes, got {type(skill).__name__}"
            )
        self._skills[skill.name] = skill

    def get(self, name: str):
        if name not in self._skills:
            raise KeyError(f"Unknown skill: {name}")
        return self._skills[name]


def build_default_registry() -> SkillRegistry:
    reg = SkillRegistry()
    reg.register(AuthorDisambiguateSkill())
    # Phase 1: 施引文献检索 (unchanged)
    reg.register(CitationFetchSkill())
    # Phase 2: 作者信息采集 (old: LLM search, new: structured APIs)
    reg.register(AuthorIntelSkill())
    reg.register(MetadataCollectionSkill())
    reg.register(PDFAuthorsSkill())
    # Phase 3: 正文定位、引用用途、影响与态度
    reg.register(CitationExtractSkill())
    # Phase 4: 施引学者核验与结果导出
    reg.register(ScholarAssessSkill())
    reg.register(ExportSkill())
    # Phase 5: 报告生成与导出
    reg.register(ReportGenerateSkill())
    return reg
