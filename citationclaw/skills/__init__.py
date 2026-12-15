from citationclaw.skills.base import SkillContext, SkillResult

def __getattr__(name):
    if name == 'SkillsRuntime':
        from citationclaw.skills.runtime import SkillsRuntime
        return SkillsRuntime
    raise AttributeError(name)

__all__ = [
    "SkillContext",
    "SkillResult",
    "SkillsRuntime",
]
