"""Inspect a Stage 4 batch, a unified document file or curated paper-to-repository mappings."""
import argparse
import json
from datetime import datetime
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from citationclaw.core.community_report import generate
from citationclaw.core.shared_cache import SharedCache
from citationclaw.core.ecosystem_io import read_jsonl


def read_list(path):
    if path is None:
        return []
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, list):
        raise ValueError(f"Expected a JSON list in {path.name}")
    return data


def load_documents(path):
    if not path:
        return
    if path.is_file():
        files = [path]
    elif (path/"unified_documents.jsonl").is_file():
        files = [path/"unified_documents.jsonl"]
    else:
        files = sorted(path.glob("*/result/unified_documents.jsonl"))
    if not files:
        raise ValueError("No unified_documents.jsonl found in supplied directory")
    for file in files:
        # PDFs can lack embedded titles. Only reuse metadata with the same canonical ID.
        titles = {r.get("canonical_citing_paper_id"): r.get("Paper_Title")
                  for r in read_jsonl(file.parent / "input_records.jsonl")}
        for doc in read_jsonl(file):
            if not doc.get("title") and doc.get("canonical_paper_id"):
                doc["title"] = titles.get(doc["canonical_paper_id"])
            yield doc


def read_paper(path):
    if path is None:
        return None
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not all(isinstance(data.get(k), str) and data[k].strip()
                                             for k in ("title", "canonical_paper_id")):
        raise ValueError("Expected one paper with title and canonical_paper_id")
    return data


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input", type=Path, help="Stage 4 batch folder, result folder or unified_documents.jsonl")
    p.add_argument("--projects", type=Path, help="Reviewed paper-to-repository mappings")
    p.add_argument("--paper", type=Path, help="Discover projects for one paper using its arXiv ID or DOI")
    p.add_argument("--verify-projects", action="store_true", help="Check About and README for candidate links")
    p.add_argument("--output-dir", type=Path)
    p.add_argument("--cache-root", type=Path, default=ROOT/"data/cache/community")
    source = p.add_mutually_exclusive_group()
    source.add_argument("--live", action="store_true", help="Allow public GitHub REST calls")
    source.add_argument("--snapshot", type=Path, help="Replay recorded GitHub repository responses")
    p.add_argument("--budget", type=int, default=10)
    p.add_argument("--refresh", action="store_true")
    args = p.parse_args(argv)
    if not args.input and not args.projects and not args.paper:
        p.error("Supply --input, --projects or --paper")
    if not 0 <= args.budget <= 100 or (args.refresh and not args.live):
        p.error("Budget must be 0..100 and --refresh requires --live")
    output = args.output_dir or ROOT/"data"/datetime.now().strftime("community_%Y%m%d_%H%M%S_%f")
    try:
        stats = generate(load_documents(args.input), read_list(args.projects), output,
                         SharedCache(args.cache_root, enabled=not args.snapshot), live=args.live,
                         budget=args.budget, refresh=args.refresh, paper=read_paper(args.paper),
                         verify_projects=args.verify_projects,
                         snapshot=read_list(args.snapshot) if args.snapshot else None)
    except (OSError, ValueError, KeyError) as error:
        p.error(str(error))
    print(json.dumps(stats))
    print("REPORT", (output/"community.html").resolve())
    return 0


if __name__ == "__main__":
    sys.exit(main())
