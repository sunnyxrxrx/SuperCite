"""CitationClaw 增强模块：学者身份消歧、职位核验与代表作评价。

本包只新增能力，不修改 ``citationclaw.core`` / ``citationclaw.skills`` 中的既有逻辑。
所有对外部数据源的访问都经过 :mod:`citationclaw.enhance.net`，以便统一缓存、限流退避与降级。
"""

SCHEMA_VERSION = "1.0"

__all__ = ["SCHEMA_VERSION"]
