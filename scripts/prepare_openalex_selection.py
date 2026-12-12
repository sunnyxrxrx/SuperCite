"""Prepare a representative-work shortlist for OpenAlex citation retrieval."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys
from tempfile import mkdtemp

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from citationclaw.core.citation_identity import openalex_work_id
from citationclaw.core.openalex_client import OpenAlexClient, parse_openalex_author_id
from citationclaw.core.scholar_selection import validate_selection


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


async def prepare(author_id: str, top_n: int) -> int:
    from citationclaw.app.config_manager import ConfigManager, DATA_DIR

    catalog = OpenAlexClient(api_key=ConfigManager().get().openalex_api_key)
    try:
        author, works = await catalog.get_author_work_candidates(author_id, top_n)
    finally:
        await catalog.close()

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    output = Path(mkdtemp(prefix="openalex-selection-", dir=DATA_DIR))
    write_json(output / "openalex_candidates.json", works)
    name = author.get("display_name") or author_id
    print(f"OpenAlex：{name}（{author_id}），本轮检查被引量排名靠前的 {len(works)} 篇候选。", flush=True)
    selected, seen = [], set()
    for rank, raw in enumerate(works, 1):
        work = catalog._parse_work(raw)
        paper_id = openalex_work_id(work.get("openalex_id"))
        if not work.get("title") or not paper_id or paper_id in seen:
            continue
        seen.add(paper_id)
        selected.append({
            **work, "selection_rank": rank, "citation_index": "openalex",
            "selection_reason": f"OpenAlex 候选被引排名第 {rank}（{work['cited_by_count']} 次）。",
        })
        print(f"{rank}. {work['title']}（OpenAlex 被引 {work['cited_by_count']} 次）", flush=True)
    if not selected:
        print(f"没有可选论文。查看：{output / 'openalex_candidates.json'}", file=sys.stderr)
        return 2
    selection = validate_selection({
        "schema_version": 1,
        "citation_source": "openalex",
        "author": {"authorId": author_id, "name": name, "source": "openalex", "url": author["id"],
                   "orcid": author.get("orcid"), "identity_status": "openalex_candidates_for_investigation"},
        "filters": {"source": "openalex", "ranking": "openalex_cited_by_count", "top_n": top_n,
                    "candidate_count": len(works)},
        "selected_publications": selected,
    })
    path = output / "selected_publications.json"
    write_json(path, selection)
    print(f"已选入 {len(selected)}/{len(works)} 篇论文。请核对清单中的作品归属：{path}")
    print(f'核对后运行：python scripts/run_scholar_pipeline.py --selection-file "{path.as_posix()}" --per-paper-max 100')
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("author_id", help="OpenAlex author ID, e.g. A5043098653")
    parser.add_argument("--top-n", type=int, default=30, help="Number of OpenAlex candidates to inspect (default: 30)")
    args = parser.parse_args()
    try:
        return asyncio.run(prepare(parse_openalex_author_id(args.author_id), args.top_n))
    except (RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
