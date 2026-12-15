"""Offline CLI compatibility. Never starts a live investigation."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("script,args", [
    ("run_scholar.py", ["--help"]), ("run_scholar.py", ["openalex", "--help"]),
    ("run_scholar.py", ["s2", "--help"]), ("run_scholar_pipeline.py", ["--help"]),
])
def test_existing_cli_help(script, args):
    result = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts" / script), *args],
                            capture_output=True, text=True, encoding="utf-8", timeout=15)
    assert result.returncode == 0, result.stderr
    assert "usage:" in result.stdout


def test_pipeline_parser_keeps_existing_options():
    sys.path.insert(0, str(ROOT))
    from scripts.run_scholar_pipeline import build_parser
    args = build_parser().parse_args(["--selection-file", "fixture.json", "--per-paper-max", "2", "--fresh-cache", "--output-dir", "new-output"])
    assert args.selection_file == Path("fixture.json")
    assert args.per_paper_max == 2 and args.fresh_cache
    assert args.output_dir == Path("new-output")


def test_fulltext_agent_can_run_with_or_without_token_panel():
    from scripts.run_scholar_pipeline import build_parser
    parser = build_parser()
    argv = ["--selection-file", "fixture.json", "--agent", "--fulltext", "--reading-budget", "8000"]
    assert not parser.parse_args(argv).no_token_panel
    args = parser.parse_args(argv + ["--no-token-panel"])
    assert args.no_token_panel and args.agent_enabled and args.fulltext and args.reading_budget == 8000
