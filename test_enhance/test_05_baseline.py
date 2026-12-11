"""测试 9：原 CitationClaw 功能未被破坏（Baseline 回归）。"""
from __future__ import annotations

import subprocess
import sys

import pytest


def test_phase_modules_still_import(repo_root):
    """五阶段 skill 模块必须仍可导入；enhance 包不得影响它们的加载。"""
    from citationclaw.skills import registry

    names = [name for name in dir(registry) if not name.startswith("_")]
    assert names, "registry 失去全部导出"

    import citationclaw.skills.phase0_author_disambiguate  # noqa: F401
    import citationclaw.skills.phase1_citation_fetch  # noqa: F401
    import citationclaw.skills.phase2_metadata  # noqa: F401
    import citationclaw.skills.phase3_scholar_assess  # noqa: F401
    import citationclaw.skills.phase4_citation_extract  # noqa: F401
    import citationclaw.skills.phase5_report  # noqa: F401


def test_name_matching_behaviour_unchanged():
    """姓名匹配是 Baseline 多处依赖的核心函数，行为必须保持原样。

    注意：Baseline 把最后一个 token 当姓氏，因此 ``"Kai Yu"`` 与 ``"Yu Kai"``（中文拼音姓名
    的倒装写法）**不匹配**。这是既有行为，enhance 层不改它，而是靠自己维护别名表覆盖倒装写法；
    本测试把现状钉住，防止有人"顺手优化"从而改变 Baseline 的消歧结果。
    """
    from citationclaw.core.author_name_utils import names_match

    assert names_match("Kai Yu", "K. Yu")
    assert names_match("Kai Yu", "Yu, Kai")
    assert names_match("Kai Yu", "KAI YU")
    assert not names_match("Kai Yu", "Kai Yuan")
    assert not names_match("Kai Yu", "Wei Zhang")
    # 已知限制：拼音姓名的倒装写法不被 Baseline 识别（enhance 层用 alias 补齐）
    assert not names_match("Kai Yu", "Yu Kai")


def test_openalex_id_parsing_unchanged():
    from citationclaw.core.openalex_client import parse_openalex_author_id

    assert parse_openalex_author_id("A5043098653") == "A5043098653"
    assert parse_openalex_author_id("https://openalex.org/A5043098653") == "A5043098653"


def test_cli_entrypoint_still_works(repo_root):
    """原有 CLI 的 --help 必须仍能跑通（证明参数解析未被新代码影响）。"""
    result = subprocess.run(
        [sys.executable, "scripts/run_scholar.py", "--help"],
        cwd=repo_root, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr[-800:]
    assert "openalex" in result.stdout.lower()


def test_no_baseline_source_file_was_modified(repo_root):
    """用 git 工作区状态证明：core / skills / app / pyproject 一行未改。"""
    if not (repo_root / ".git").exists():
        pytest.skip("非 git 工作区，跳过改动范围检查")

    status = subprocess.run(["git", "status", "--porcelain"], cwd=repo_root,
                            capture_output=True, text=True, timeout=120)
    if status.returncode != 0:
        pytest.skip("git 不可用")

    protected = ("citationclaw/core/", "citationclaw/skills/", "citationclaw/app/",
                 "pyproject.toml", "requirements.txt", "config.json")
    touched = []
    for line in status.stdout.splitlines():
        code, _, path = line[:2], line[2:3], line[3:].strip()
        if not path or code.strip() == "??":
            continue  # 新增未跟踪文件不算修改
        if path.startswith(protected):
            touched.append(line)
    assert not touched, "Baseline 文件被改动，违反「不破坏原始流水线」约束：\n" + "\n".join(touched)


def test_enhance_package_is_optional_for_baseline(repo_root):
    """enhance 只被新脚本引用：Baseline 的 phase 模块不得反向依赖它。"""
    offenders = []
    for path in list((repo_root / "citationclaw" / "core").rglob("*.py")) + \
            list((repo_root / "citationclaw" / "skills").rglob("*.py")):
        text = path.read_text(encoding="utf-8", errors="replace")
        if "citationclaw.enhance" in text or "from ..enhance" in text:
            offenders.append(str(path.relative_to(repo_root)))
    assert not offenders, f"Baseline 反向依赖了 enhance：{offenders}"
