"""增强阶段的编排入口：身份核验 → 代表作评价 → 图表 → 并回看板。

主流程（``scripts/run_scholar_pipeline.py``）在 Baseline 产出结果目录后调用
``run``，因此命令行只有一条，产物目录与手工执行时一致。

编排只做调用与串接，具体计算在 ``enhance.identity`` / ``enhance.papers`` /
``enhance.scholar_table`` 里；缺依赖或缺少输入时记录原因并降级，
不编造结果。
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
WORK_DIR = "_enhance"


def _openalex_id(author: dict) -> str:
    """从选作文件里的作者记录取 OpenAlex ID。"""

    value = str(author.get("authorId") or author.get("openalex_id") or "")
    if value.startswith("http"):
        value = value.rstrip("/").rsplit("/", 1)[-1]
    return value if value.upper().startswith("A") else ""


def _orcid(author: dict) -> str:
    """取纯 ORCID 编号。"""

    value = str(author.get("orcid") or "")
    return value.rstrip("/").rsplit("/", 1)[-1] if value else ""


def _call(args: list[str], log, label: str) -> None:
    """跑一个子命令，失败时带上尾部输出抛错。"""

    proc = subprocess.run([sys.executable, *args], cwd=ROOT, capture_output=True, text=True)
    tail = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        raise RuntimeError(f"{label} 失败（exit {proc.returncode}）：{tail.strip()[-600:]}")
    for line in tail.strip().splitlines()[-6:]:
        log(f"  [enhance] {line}")


def run(result_dir: Path, selection: dict, *, log=print, homepage: str = "",
        papers_k: int = 8, skip_papers: bool = False) -> dict:
    """在已有结果目录上执行完整增强，并覆盖 ``scholar_dashboard.html``。

    Args:
        result_dir: Baseline 结果目录（须已含 dashboard 与知名学者表）。
        selection: ``selected_publications.json`` 的内容。
        log: 日志函数。
        homepage: 目标学者主页，可选；缺失时身份核验只用数据库来源。
        papers_k: 代表作篇数（7–8）。
        skip_papers: 跳过代表作评价（只做身份核验与看板同步）。

    Returns:
        各阶段状态与产物路径，写入 ``run_manifest.json`` 的 ``enhancement`` 字段。
    """

    result_dir = Path(result_dir)
    author = selection.get("author") or {}
    name = str(author.get("name") or "").strip()
    author_id = _openalex_id(author) if selection.get("citation_source", "openalex") == "openalex" else ""
    work = result_dir / WORK_DIR
    identity_dir = work / "identity"
    papers_dir = work / "papers"
    plot_dir = work / "plot"
    status: dict = {"status": "started", "work_dir": str(work)}

    if not author_id:
        status.update(status="skipped", reason="选作记录没有 OpenAlex 作者 ID，无法核验身份")
        log("[enhance] 跳过：选作记录没有 OpenAlex 作者 ID")
        return status
    if not name:
        status.update(status="skipped", reason="选作记录缺少作者姓名")
        log("[enhance] 跳过：选作记录缺少作者姓名")
        return status

    identity_cmd = [
        str(ROOT / "scripts/run_identity_resolution.py"),
        "--author-id", author_id, "--name", name, "--out", str(identity_dir),
    ]
    orcid = _orcid(author)
    if orcid:
        identity_cmd += ["--orcid", orcid]
    if homepage:
        identity_cmd += ["--homepage", homepage]
    log(f"[enhance] 身份核验：{name}（{author_id}）")
    _call(identity_cmd, log, "身份核验")
    status["identity"] = str(identity_dir / "scholar_identity.json")

    if not skip_papers:
        papers_cmd = [
            str(ROOT / "scripts/run_paper_evaluation.py"),
            "--author-id", author_id, "--name", name,
            "--out", str(papers_dir), "--baseline-dir", str(result_dir), "--k", str(papers_k),
        ]
        log("[enhance] 代表作评价：评分与选样")
        _call(papers_cmd, log, "代表作评价")
        status["papers"] = str(papers_dir / "selected_7_8_papers.json")
        try:
            _call([str(ROOT / "scripts/make_figures.py"),
                   "--data", str(papers_dir / "figure_data.json"),
                   "--out", str(plot_dir), "--title", f"{name} 代表作评价图表"],
                  log, "图表生成")
            status["figures"] = str(plot_dir)
        except Exception as error:  # matplotlib 缺失时不影响正文
            log(f"[enhance] 图表跳过：{error}")

    merge_cmd = [
        str(ROOT / "scripts/merge_into_baseline.py"),
        "--result-dir", str(result_dir),
        "--identity", str(identity_dir / "scholar_identity.json"),
        "--papers", str(papers_dir / "selected_7_8_papers.json") if not skip_papers
        else str(identity_dir / "scholar_identity.json"),
        "--replace", "--sync-scholars",
    ]
    if plot_dir.is_dir():
        merge_cmd += ["--figures", str(plot_dir)]
    if skip_papers:
        # merge 需要代表作文件；跳过时用一份空壳，避免伪造内容。
        stub = work / "selected_7_8_papers.stub.json"
        stub.parent.mkdir(parents=True, exist_ok=True)
        stub.write_text(json.dumps({"schema_version": 1, "selected": [], "skipped": True},
                                   ensure_ascii=False), encoding="utf-8")
        merge_cmd[merge_cmd.index("--papers") + 1] = str(stub)
    log("[enhance] 并回看板：注入区块、重建学者表")
    _call(merge_cmd, log, "并回看板")

    manifest_file = result_dir / "enhancement" / "enhance_manifest.json"
    if manifest_file.is_file():
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        status["dashboard"] = manifest.get("outputs", {}).get("dashboard", "")
        status["scholars"] = manifest.get("scholars", {})
        status["counts"] = manifest.get("counts", {})
    status["status"] = "complete"
    return status
