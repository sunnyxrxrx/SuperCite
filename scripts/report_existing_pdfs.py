"""Continue a scholar run using cached PDFs and authors only; no retrieval or author searches."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


async def run(directory):
    import pandas as pd
    from citationclaw.app.config_manager import ConfigManager
    from citationclaw.core.affiliation_validator import AffiliationValidator
    from citationclaw.core.author_disambiguation import write_json
    from citationclaw.core.citation_identity import document_key, merge_descriptions
    from citationclaw.core.pdf_downloader import PDFDownloader
    from citationclaw.core.pdf_mineru_parser import MinerUParser
    from citationclaw.core.pdf_parse_cache import PDFParseCache
    from citationclaw.core.pipeline_adapter import PipelineAdapter
    from citationclaw.core.pipeline_records import read_records, write_records
    from citationclaw.skills.runtime import SkillsRuntime
    from scripts.finalize_scholar_report import run as finalize_report
    from scripts.setup_deepseek import redact

    config = ConfigManager().get().model_copy(update={
        "test_mode": False, "citation_source": "semantic_scholar",
        "scraper_api_keys": [], "pdf_parser_backend": "pymupdf",
    })
    secrets = [
        value for key, value in config.model_dump().items()
        if ("key" in key or "token" in key) and isinstance(value, str) and value
    ]

    def log(message):
        text = redact(str(message), *secrets)
        print(text, flush=True)
        with (directory / "existing_pdf_run.log").open("a", encoding="utf-8") as stream:
            stream.write(text + "\n")

    records = read_records(directory / "phase2_metadata.jsonl")
    manifest_path = directory / "run_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["interrupted_run_status"] = manifest["status"]
    manifest.update(status="running_existing_pdfs", run_mode="existing_pdfs_only",
                    full_pipeline_complete=False,
                    skipped_stages=["additional_pdf_retrieval", "online_author_metadata_supplement",
                                    "renowned_scholar_web_search"])
    write_json(manifest_path, manifest)
    cache = PDFParseCache()
    parser = MinerUParser()
    validator = AffiliationValidator()
    adapter = PipelineAdapter()
    downloader = PDFDownloader()
    paths = []
    legacy = []
    try:
        for index, record in enumerate(records):
            paper, metadata = record["paper"], record["metadata"]
            pdf = downloader.get_cached_pdf({"doi": metadata.get("doi", ""),
                                             "title": paper.get("paper_title", "")})
            paths.append(pdf)
            key = parser.paper_key({"doi": metadata.get("doi", ""),
                                    "title": paper.get("paper_title", "")})
            authors = cache.get_authors(key) if pdf else None
            if authors:
                metadata["authors"] = validator.validate(metadata.get("authors", []), authors)
            record["pdf_path"] = str(pdf) if pdf else None
            record["pdf_authors_snapshot"] = authors or []
            paper["_pdf_source"] = "existing_pdf_cache" if pdf else ""
            legacy.append(adapter.to_legacy_record(
                paper, metadata, record["self_citation"], [], record["canonical_title"], index,
                api_authors_snapshot=record["api_authors_snapshot"],
                pdf_authors_snapshot=authors, pdf_downloaded=bool(pdf), pdf_path=str(pdf) if pdf else "",
            ))
    finally:
        await downloader.close()
    write_records(directory / "phase2_pdf_authors.jsonl", records)
    merged = directory / "merged_authors.jsonl"
    merged.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in legacy) + "\n",
                      encoding="utf-8")
    log(f"Existing PDFs: {len({str(path) for path in paths if path})}; relations: {len(records)}")
    runtime = SkillsRuntime()
    excel = directory / "scholar_results.xlsx"
    await runtime.run("phase3_export", config=config, log=log, input_file=merged,
                      excel_output=excel, json_output=directory / "scholar_results.json")
    selection = json.loads((directory / "selected_publications.json").read_text(encoding="utf-8"))
    targets = {paper["s2_id"]: paper for paper in selection["selected_publications"]}
    targets.update({paper["title"]: paper for paper in selection["selected_publications"]})
    extracted = directory / "scholar_citing_desc.jsonl"
    await runtime.run(
        "phase4_citation_extract", config=config, log=log, input_file=merged,
        output_file=extracted, target_title="", target_metadata_map=targets, pdf_paths=paths,
    )
    rows = [json.loads(line) for line in extracted.read_text(encoding="utf-8").splitlines() if line.strip()]
    frame = merge_descriptions(pd.read_excel(excel), rows)
    frame.to_excel(directory / "scholar_results_with_citing_desc.xlsx", index=False)
    write_json(directory / "scholar_results.json", rows)
    counts = Counter(row.get("citing_desc_source") for row in rows)
    manifest.update(
        status="complete", citation_relations=len(rows),
        unique_citing_papers=len({document_key(row) for row in rows}),
        unique_pdfs=len({str(path) for path in paths if path}),
        pdf_relations=sum(bool(path) for path in paths),
        pdf_description_relations=counts["pdf"], cached_description_relations=counts["cache"],
        missing_pdf_relations=counts["unavailable"], no_context_relations=counts["pdf_no_context"],
        model_failure_relations=counts["llm_failed"], parse_failure_relations=counts["pdf_parse_failed"],
        source_collections=[
            {key: value for key, value in json.loads(path.read_text()).items() if key != "raw_pages"}
            for path in sorted(directory.glob("paper*_citing.s2.json"))
        ],
        outputs={
            "selection": str(directory / "selected_publications.json"),
            "json": str(directory / "scholar_results.json"),
            "excel": str(directory / "scholar_results_with_citing_desc.xlsx"),
            "evidence": str(directory / "scholar_citing_desc.evidence.jsonl"),
            "html": str(directory / "scholar_dashboard.html"),
        },
    )
    write_json(manifest_path, manifest)
    await finalize_report(directory)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result-dir", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(run(args.result_dir.resolve()))
