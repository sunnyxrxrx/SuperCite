"""Run CitationClaw's real PDF extraction and report stages on one document."""

import argparse
import asyncio
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from setup_deepseek import redact


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


async def run(args):
    import pandas as pd
    from citationclaw.app.config_manager import ConfigManager, DATA_DIR
    from citationclaw.core.pdf_parser import PDFCitationParser
    from citationclaw.skills.base import SkillContext
    from citationclaw.skills.phase4_citation_extract import CitationExtractSkill
    from citationclaw.skills.phase5_report import ReportGenerateSkill

    config = ConfigManager().get()
    if not config.effective_light_api_key():
        raise ValueError("Configure the model first with scripts/setup_deepseek.py.")
    if config.test_mode:
        raise ValueError("This smoke test requires real inference, not mock mode.")
    if not args.pdf.is_file():
        raise FileNotFoundError("The supplied PDF does not exist.")

    output = DATA_DIR / "result-reproduction-smoke"
    output.mkdir(parents=True, exist_ok=True)
    pdf = output / "citing_paper.pdf"
    if args.pdf.resolve() != pdf.resolve():
        shutil.copyfile(args.pdf, pdf)

    log_path = output / "execution.log"
    key = config.effective_light_api_key()

    def log(message):
        text = redact(str(message), key)
        print(text, flush=True)
        with log_path.open("a", encoding="utf-8") as stream:
            stream.write(text + "\n")

    authors = [{"name": args.target_author}]
    parser = PDFCitationParser()
    contexts = parser.extract_citation_contexts(
        pdf, args.target_title, authors, args.target_year, context_window=1
    )
    if not contexts:
        raise RuntimeError("No citation context was found in the real PDF.")
    (output / "contexts.json").write_text(
        json.dumps(contexts, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    log(f"Parsed {len(contexts)} citation context blocks from the supplied PDF.")

    input_path = output / "input.jsonl"
    row = {
        "Paper_Title": args.citing_title,
        "Paper_Year": args.citing_year,
        "Paper_Link": args.source_url,
        "Citing_Paper": args.target_title,
        "Is_Self_Citation": False,
        "Citations": None,
        "Authors_Affiliation": "",
        "Renowned Scholar": "",
    }
    input_path.write_text(
        json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    ctx = SkillContext(config=config, log=log)
    extracted = output / "extracted.jsonl"
    result = await CitationExtractSkill().run(
        ctx,
        input_file=input_path,
        output_file=extracted,
        target_title=args.target_title,
        target_authors=authors,
        target_year=args.target_year,
        pdf_paths=[pdf],
    )
    rows = [json.loads(line) for line in extracted.read_text().splitlines() if line]
    description = rows[0].get("Citing_Description", "")
    if rows[0].get("citing_desc_source") != "pdf":
        raise RuntimeError("Real LLM extraction did not produce a PDF citation.")

    quote = re.sub(r"^\[[^\]]+\]\s*", "", description)
    quote = quote.replace("【正面引用】", "").replace("【负面引用】", "").strip()
    quote_match = any(normalize(quote) in normalize(item["text"]) for item in contexts)
    log(f"Extraction returned a citation; normalized literal match: {quote_match}.")

    excel = output / "citing_with_description.xlsx"
    pd.DataFrame(rows).to_excel(excel, index=False)
    columns = ["Name", "Institution", "Country", "Job", "Title", "CitingPaper"]
    all_scholars = output / "renowned_all.xlsx"
    top_scholars = output / "renowned_top.xlsx"
    # No scholar claims are fabricated: these stages are outside this smoke test.
    pd.DataFrame(columns=columns).to_excel(all_scholars, index=False)
    pd.DataFrame(columns=columns).to_excel(top_scholars, index=False)
    report = output / "report.html"
    await ReportGenerateSkill().run(
        ctx,
        citing_desc_excel=excel,
        renowned_all_xlsx=all_scholars,
        renowned_top_xlsx=top_scholars,
        output_html=report,
        canonical_titles=[args.target_title],
    )
    if not report.is_file() or report.stat().st_size < 1000:
        raise RuntimeError("The HTML report was not generated.")

    manifest = {
        "scope": "One real citing PDF -> citation extraction -> XLSX -> HTML report",
        "excluded_stages": [
            "Google Scholar citation collection",
            "Scholar metadata and honors verification",
        ],
        "test_mode": config.test_mode,
        "model": config.dashboard_model,
        "target_title": args.target_title,
        "citing_title": args.citing_title,
        "source_url": args.source_url,
        "pdf_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
        "context_count": len(contexts),
        "extraction_stats": result.data,
        "normalized_literal_match": quote_match,
        "report": str(report),
        "report_bytes": report.stat().st_size,
        "full_pipeline_complete": False,
    }
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(manifest, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument(
        "--target-title",
        default="Measuring the Evolution of a Scientific Field through Citation Frames",
    )
    parser.add_argument("--target-author", default="David Jurgens")
    parser.add_argument("--target-year", type=int, default=2018)
    parser.add_argument(
        "--citing-title",
        default="Structural Scaffolds for Citation Intent Classification in Scientific Publications",
    )
    parser.add_argument("--citing-year", type=int, default=2019)
    parser.add_argument(
        "--source-url", default="https://aclanthology.org/N19-1361.pdf"
    )
    args = parser.parse_args()
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
