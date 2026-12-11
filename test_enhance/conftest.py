"""TASK4 测试的公共配置（enhance 模块质量检查）。

两处可放置本目录：
1. 交付用的 ``CitationClaw/test_enhance/``（随分支提交）；
2. 分析工作区的 ``CitationClaw分析/test/``（运行时产物所在处）。
因此仓库根与产物目录都通过"向上查找 + 环境变量覆盖"定位，不写死绝对路径。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent


def _find_repo() -> Path:
    """定位 CitationClaw 仓库根（含 scripts/run_scholar.py 的那一层）。"""

    env = os.environ.get("CITATIONCLAW_ROOT")
    if env:
        return Path(env)
    # 逐层向上找：本目录、父目录，以及它们的 CitationClaw 子目录
    for base in (_HERE, *_HERE.parents[:3]):
        for candidate in (base, base / "CitationClaw"):
            if (candidate / "scripts" / "run_scholar.py").is_file() and (candidate / "citationclaw").is_dir():
                return candidate
    return _HERE.parent


def _find_output() -> Path:
    """定位 enhance 运行产物目录（含 identity/ 与 papers/）。"""

    env = os.environ.get("ENHANCE_OUT")
    if env:
        return Path(env)
    candidates = [
        _HERE / "output",
        _HERE.parent / "output",
        _HERE.parent / "CitationClaw分析" / "output",
        _HERE.parents[1] / "CitationClaw分析" / "output",
        _REPO / "output",
    ]
    for candidate in candidates:
        if (candidate / "papers").is_dir() or (candidate / "identity").is_dir():
            return candidate
    return candidates[1]


_REPO = _find_repo()
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

OUTPUT = _find_output()
IDENTITY_DIR = OUTPUT / "identity"
PAPERS_DIR = OUTPUT / "papers"
PLOT_DIR = OUTPUT.parent / "plot"


def require(*paths: Path) -> None:
    missing = [str(p) for p in paths if not p.exists()]
    if missing:
        pytest.skip("缺少运行产物，请先执行对应阶段的脚本：" + ", ".join(missing))


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return _REPO


@pytest.fixture(scope="session")
def identity_payload() -> dict:
    path = IDENTITY_DIR / "scholar_identity.json"
    require(path)
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def selected_payload() -> dict:
    path = PAPERS_DIR / "selected_7_8_papers.json"
    require(path)
    return json.loads(path.read_text(encoding="utf-8"))
