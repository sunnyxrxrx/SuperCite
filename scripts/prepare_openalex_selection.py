"""Prepare a representative-work shortlist for OpenAlex citation retrieval."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import subprocess
import sys
from tempfile import mkdtemp

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from citationclaw.core.citation_identity import openalex_work_id
from citationclaw.app.token_meter import METER, install as install_meter
from citationclaw.core.byline_search import find_works, institution_id, screen
from citationclaw.core.openalex_client import OpenAlexClient, parse_openalex_author_id
from citationclaw.core.scholar_selection import validate_selection


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


async def prepare(author_id: str | None, top_n: int, *, name="", institution="", direction="",
                  auto: bool = False) -> int:
    from citationclaw.app.config_manager import ConfigManager, DATA_DIR

    config = ConfigManager().get()
    if top_n < 1:
        raise ValueError("--top-n 必须为正整数。")
    if not author_id and not config.openai_api_key:
        raise ValueError("请先配置主模型 API Key，以便筛选研究方向。")
    catalog = OpenAlexClient(api_key=config.openalex_api_key)
    try:
        if author_id:
            author, works = await catalog.get_author_work_candidates(author_id, top_n)
            name = author.get("display_name") or author_id
            identity = {"authorId": author_id, "name": name, "source": "openalex", "url": author["id"],
                        "orcid": author.get("orcid"), "identity_status": "openalex_candidates_for_investigation"}
        else:
            inst = await institution_id(catalog, institution)
            works = await find_works(catalog, name, inst)
            identity = {"name": name, "source": "openalex", "institution_id": inst,
                        "direction": direction, "identity_status": "byline_candidates"}
    finally:
        await catalog.close()

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    output = Path(mkdtemp(prefix="openalex-selection-", dir=DATA_DIR))
    write_json(output / "openalex_candidates.json", works)
    if not author_id and works:
        METER.reset()
        install_meter()
        try:
            await screen(works, direction, config, DATA_DIR / "cache" / "phase0_direction")
        finally:
            path = METER.write_json(output / "phase0_token_usage.json")
            print(METER.render_terminal())
            print(f"Phase 0 Token 明细：{path}")
        write_json(output / "openalex_candidates.json", works)
        counts = [sum(w["direction_label"] == i for w in works) for i in range(3)]
        print(f"相关 {counts[2]} 篇，待确认 {counts[1]} 篇，无关 {counts[0]} 篇。")
        print(f"全部筛选记录：{output / 'openalex_candidates.json'}")
        works = [w for w in works if w["direction_label"] != 0]
    print(f"OpenAlex：{name}，按被引量从 {len(works)} 篇中选取至多 {top_n} 篇。", flush=True)
    selected, seen = [], set()
    for rank, raw in enumerate(works, 1):
        work = catalog._parse_work(raw) if author_id else raw
        paper_id = openalex_work_id(work.get("openalex_id"))
        if not work.get("title") or not paper_id or paper_id in seen:
            continue
        seen.add(paper_id)
        selected.append({
            **work, "selection_rank": rank, "citation_index": "openalex",
            "selection_reason": f"OpenAlex 候选被引排名第 {rank}（{work['cited_by_count']} 次）。",
        })
        flag = "【方向待确认】" if work.get("direction_label") == 1 else ""
        print(f"{rank}. {flag}{work['title']}（OpenAlex 被引 {work['cited_by_count']} 次）", flush=True)
        if len(selected) == top_n:
            break
    if not selected:
        print(f"没有可选论文。查看：{output / 'openalex_candidates.json'}", file=sys.stderr)
        return 2
    selection = validate_selection({
        "schema_version": 1,
        "citation_source": "openalex",
        "author": identity,
        "filters": {"source": "openalex", "ranking": "openalex_cited_by_count", "top_n": top_n,
                    "candidate_count": len(works)},
        "selected_publications": selected,
    })
    path = output / "selected_publications.json"
    write_json(path, selection)
    if auto:
        print(f"已选入 {len(selected)}/{len(works)} 篇论文，使用清单继续生成报告：{path}", flush=True)
        return subprocess.run(
            [sys.executable, "-X", "utf8", str(ROOT / "scripts/run_scholar_pipeline.py"),
             "--selection-file", str(path.resolve())],
            cwd=ROOT,
        ).returncode
    print(f"已选入 {len(selected)}/{len(works)} 篇论文。请核对清单中的作品归属：{path}")
    print(f'核对后运行：python scripts/run_scholar_pipeline.py --selection-file "{path.as_posix()}" --per-paper-max 100')
    return 0


def main() -> int:
    from scripts.cli_stdio import configure_stdio
    configure_stdio()

    parser = argparse.ArgumentParser(description=__doc__)
    who = parser.add_mutually_exclusive_group(required=True)
    who.add_argument("author_id", nargs="?", help="OpenAlex author ID, e.g. A5043098653")
    who.add_argument("--name", type=str.strip)
    parser.add_argument("--institution", type=str.strip)
    parser.add_argument("--direction", type=str.strip)
    parser.add_argument("--top-n", type=int, default=30, help="Number of OpenAlex candidates to inspect (default: 30)")
    parser.add_argument("--auto", action="store_true", help="Continue from the candidate list to the final report")
    args = parser.parse_args()
    try:
        if args.author_id:
            if args.institution is not None or args.direction is not None:
                parser.error("--institution 和 --direction 仅用于 --name 路线。")
            return asyncio.run(prepare(parse_openalex_author_id(args.author_id), args.top_n, auto=args.auto))
        if not (args.name and args.institution and args.direction):
            parser.error("姓名检索需要 --name、--institution 和 --direction。")
        return asyncio.run(prepare(None, args.top_n, name=args.name,
                                   institution=args.institution, direction=args.direction, auto=args.auto))
    except (RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
