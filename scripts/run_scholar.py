"""Group an author's papers or resume a confirmed citation investigation."""
from __future__ import annotations

import argparse
from importlib.util import find_spec
import json
from pathlib import Path
import subprocess
import sys
from tempfile import mkdtemp


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
ASSETS = ROOT / "data/cache/s2and_assets"


def main() -> int:
    from scripts.cli_stdio import configure_stdio
    configure_stdio()

    parser = argparse.ArgumentParser(
        description=__doc__,
    )
    routes = parser.add_subparsers(dest="source", required=True)
    routes.add_parser("web", help="启动本地实时调查工作台")
    routes.add_parser("report", help="复用已完成调查的证据，重新综合报告").add_argument("directory")
    agent = routes.add_parser("investigate", help="自然语言学者调查")
    agent.add_argument("request")
    agent.add_argument("--budget", type=int, help="有效精读篇数上限")
    agent.add_argument("--attempt-limit", type=int, help="尝试的不同施引论文上限，默认有效精读篇数的两倍")
    agent.add_argument("--target-count", type=int)
    agent.add_argument("--max-rounds", type=int)
    agent.add_argument("--per-paper-max", type=int)
    routes.add_parser("resume", help="恢复主 Agent 调查").add_argument("directory")
    s2 = routes.add_parser("s2", help="Group and review works from a Semantic Scholar author ID",
                           usage="%(prog)s AUTHOR_ID | %(prog)s resume RESULT_DIR CLUSTER_ID [CLUSTER_ID ...]")
    s2.add_argument("author_id_or_resume", metavar="AUTHOR_ID_OR_RESUME")
    s2.add_argument("--top-n", type=int, default=30)
    s2.add_argument("args", nargs="*", metavar="REVIEW_ARG")
    openalex = routes.add_parser("openalex", help="Prepare works by OpenAlex author ID or byline")
    who = openalex.add_mutually_exclusive_group(required=True)
    who.add_argument("author_id", nargs="?")
    who.add_argument("--name", help="Published name, e.g. Lu Chen")
    openalex.add_argument("--institution", help="OpenAlex institution ID or exact institution name")
    openalex.add_argument("--direction", help="Research interests for two-stage screening")
    openalex.add_argument("--top-n", type=int, help="Number of candidate works to inspect (default: 30)")
    openalex.add_argument("--auto", action="store_true", help="Continue from the candidate list to the final report")
    command = parser.parse_args()
    if command.source == "report":
        import asyncio
        from citationclaw.agent.reader import rebuild
        print(asyncio.run(rebuild(Path(command.directory).resolve())))
        return 0
    if command.source == "web":
        import uvicorn
        from citationclaw.agent.workbench import app
        uvicorn.run(app,host="127.0.0.1",port=8765,access_log=False)
        return 0
    if command.source in ("investigate", "resume"):
        import asyncio
        from citationclaw.agent.cli import investigate
        if command.source == "resume":
            return asyncio.run(investigate(resume=command.directory))
        return asyncio.run(investigate(command.request, options=dict(paper_limit=command.budget, attempt_limit=command.attempt_limit,
            target_limit=command.target_count, rounds=command.max_rounds, per_target=command.per_paper_max)))
    if command.source == "openalex":
        args = sys.argv[2:]
        return subprocess.run(
            [sys.executable, "-X", "utf8", str(ROOT / "scripts/prepare_openalex_selection.py"), *args], cwd=ROOT,
        ).returncode

    disambiguate = [sys.executable, "-X", "utf8", str(ROOT / "scripts/disambiguate_authors.py")]

    if command.author_id_or_resume == "resume":
        if len(command.args) < 2:
            s2.error("resume requires RESULT_DIR and at least one CLUSTER_ID")
        directory, *clusters = command.args
        result_dir = Path(directory).resolve()
        confirmed = subprocess.run(
            [*disambiguate, "confirm", "--result-dir", str(result_dir),
             "--top-n", str(command.top_n), *(f"--cluster-id={cluster}" for cluster in clusters)], cwd=ROOT,
        )
        if confirmed.returncode:
            return confirmed.returncode
        return subprocess.run(
            [sys.executable, "-X", "utf8", str(ROOT / "scripts/run_scholar_pipeline.py"),
             "--selection-file", str(result_dir / "selected_publications.json")], cwd=ROOT,
        ).returncode

    if command.args or not command.author_id_or_resume.isdecimal():
        s2.error("provide a numeric Semantic Scholar author ID")
    if find_spec("s2and") is None:
        s2.error("S2AND is missing. Activate the citationclaw Conda environment.")
    if not all((ASSETS / name).is_file() for name in ("assets_manifest.json", "path_config.json")):
        s2.error("Prepare resources with: python scripts/setup_s2and_assets.py")

    result_dir = Path(mkdtemp(prefix="disambiguation-", dir=ROOT / "data"))
    grouped = subprocess.run(
        [*disambiguate, "cluster", "--author-id", command.author_id_or_resume,
         "--limit", "0", "--output-dir", str(result_dir)], cwd=ROOT,
    )
    partial = False
    if grouped.returncode == 0:
        manifest = json.loads((result_dir / "run_manifest.json").read_text(encoding="utf-8"))
        partial = bool(manifest.get("feature_coverage", {}).get("rate_limited_papers"))
        print(f'确认组 ID 后运行：python scripts/run_scholar.py s2 resume "{result_dir.as_posix()}" "组ID"')
    if (partial or grouped.returncode != 0) and (result_dir / "author_batch.json").is_file():
        snapshot = (result_dir / "author_batch.json").as_posix()
        print(f'Retry using the saved snapshot and feature cache: python scripts/disambiguate_authors.py '
              f'cluster --candidate-file "{snapshot}" --limit 0', file=sys.stderr)
    return grouped.returncode


if __name__ == "__main__":
    raise SystemExit(main())
