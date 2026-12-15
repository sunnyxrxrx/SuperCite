"""Run the production CitationClaw pipeline with a bounded real S2 sample."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from setup_deepseek import redact


async def run(args):
    from citationclaw.app.config_manager import ConfigManager, DATA_DIR
    from citationclaw.app.log_manager import LogManager
    from citationclaw.app.task_executor import TaskExecutor

    manager = ConfigManager()
    config = manager.get().model_copy(update={
        "citation_source": "semantic_scholar",
        "max_citing_papers": args.max_papers,
        "scraper_api_keys": [],
        "service_tier": "full",
        "enable_citing_description": True,
        "enable_dashboard": True,
        "dashboard_skip_citing_analysis": False,
        "result_folder_prefix": "",
        "pdf_parser_backend": "pymupdf",
    })
    if config.test_mode or not config.openai_api_key:
        raise ValueError("A real model must be configured; mock mode is not accepted.")
    runtime = ROOT / "runtime"
    runtime.mkdir(exist_ok=True)
    manifest_path = runtime / "s2_smoke_manifest.json"
    manifest = {
        "source": config.citation_source,
        "scope": "Bounded S2 citation sample through the production title pipeline",
        "target_title": args.target_title,
        "paper_id": args.paper_id,
        "publication_year": args.citation_year,
        "max_papers": args.max_papers,
        "model": config.openai_model,
        "test_mode": False,
        "scraper_configured_for_run": False,
        "pdf_parser_backend": config.pdf_parser_backend,
        "sample_pipeline_complete": False,
    }
    logger = LogManager()
    secrets = [config.openai_api_key, config.effective_light_api_key()]
    original_log = logger._log
    events = []

    def log(level, message):
        safe = redact(str(message), *secrets)
        original_log(level, safe)
        with (runtime / "s2-smoke.log").open("a", encoding="utf-8") as stream:
            stream.write(f"[{level}] {safe}\n")

    async def broadcast(message):
        events.append(message)

    logger._log = log
    logger._broadcast = broadcast
    executor = TaskExecutor(logger, manager)
    executor.is_running = True
    try:
        await executor.execute_for_titles(
            paper_groups=[{
                "title": args.target_title, "aliases": [],
                "paper_id": args.paper_id, "citation_year": args.citation_year,
            }],
            config=config, output_prefix="s2_sample",
        )
        done = next((event["data"] for event in events if event["type"] == "all_done"), None)
        if not done or not done.get("dashboard"):
            raise RuntimeError("The production pipeline did not finish with a report.")
        report = DATA_DIR / done["dashboard"]
        output = report.parent
        phase1 = json.loads((output / "paper1_citing.s2.json").read_text(encoding="utf-8"))
        extracted = [
            json.loads(line)
            for line in (output / "s2_sample_citing_desc.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        manifest.update({
            "sample_pipeline_complete": report.is_file(),
            "result_dir": str(output),
            "source_collection": {key: value for key, value in phase1.items() if key != "raw_pages"},
            "pdf_count": sum(bool(row.get("PDF_Download")) for row in extracted),
            "pdf_description_count": sum(row.get("citing_desc_source") == "pdf" for row in extracted),
            "extracted_count": len(extracted),
            "scraper_requests": done["cost_summary"]["scraper_requests"],
            "report": str(report),
            "report_bytes": report.stat().st_size,
            "outputs": done,
        })
        (output / "smoke_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception as error:
        manifest["error"] = redact(str(error), *secrets)
        raise
    finally:
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(manifest, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--target-title",
        default="Measuring the Evolution of a Scientific Field through Citation Frames",
    )
    parser.add_argument("--paper-id", default="")
    parser.add_argument("--max-papers", type=int, default=2)
    parser.add_argument("--citation-year", type=int, default=2019)
    args = parser.parse_args()
    if args.max_papers < 1:
        parser.error("Use a positive --max-papers value for the bounded smoke test.")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
