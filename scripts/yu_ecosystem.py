"""Independent Kai Yu project survey. Run alone or in a worker beside the citation pipeline."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import argparse
import csv
from itertools import chain
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

EXAMPLES = ROOT / "examples/community"


def models_for(index, repositories):
    """Join reviewed cards only to a curated upstream. Count a Hub repository once."""
    from citationclaw.core.document_schema import safe_url

    if index["repository"].lower() not in repositories or not safe_url(index["index"]):
        raise ValueError("Missing upstream repository or model index")
    seen = set()
    for item in index["items"]:
        model = item["model"]
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", model, re.ASCII) or any(
            part in {".", ".."} for part in model.split("/")
        ):
            raise ValueError("Invalid Hugging Face model ID")
        if model.lower() in seen:
            continue
        seen.add(model.lower())
        yield dict(
            item,
            url="https://huggingface.co/" + model,
            upstream=index["repository"],
            index=safe_url(index["index"]),
            observed_at=index["observed_at"],
            license_conflict=item["index_license"].casefold() != item["card_license"].casefold(),
        )


def survey(
    output,
    *,
    source=None,
    snapshot=None,
    budget=0,
    activity_budget=0,
    author_id=None,
    top_n=10,
    parent=None,
    refresh=False,
    space_limit=5,
):
    from citationclaw.core.yu_discovery import prepare
    from citationclaw.core.ecosystem_activity import collect_activity, reviewed
    from citationclaw.core.community_verification import LABELS
    from citationclaw.core.ecosystem_io import read_json

    if not 0 <= space_limit <= 30:
        raise ValueError("space_limit must be 0..30")
    from citationclaw.core.ecosystem_io import read_jsonl
    from citationclaw.core.document_schema import safe_url
    from citationclaw.core.shared_cache import SharedCache
    from citationclaw.core.community_report import generate, STATUS
    from scripts.run_community import load_documents, read_list

    if source and not Path(source).exists():
        raise FileNotFoundError(source)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    projects = read_list(EXAMPLES / "yu_projects.json")
    papers, abstracts, discovery = prepare(projects, source, top_n, author_id)
    cache = SharedCache(ROOT / "data/cache/community", enabled=bool(budget))
    docs = ()
    if source and (
        (source / "unified_documents.jsonl").exists() or any(source.glob("*/result/unified_documents.jsonl"))
    ):
        docs = load_documents(source)
    if not budget and snapshot is None:
        snapshot = EXAMPLES / "f5_snapshot.json"
    stats = generate(
        chain(docs, abstracts),
        projects,
        output / "github",
        cache,
        papers=papers,
        live=bool(budget),
        refresh=refresh,
        budget=budget,
        verify_projects=True,
        snapshot=read_list(snapshot) if snapshot else None,
    )
    rows = read_jsonl(output / "github/repositories.jsonl")
    curated = {p["paper_id"]: p for p in projects}
    focus = []
    for row in rows:
        if row["relation"] != "curated_project":
            continue
        p = curated[row["paper_id"]]
        g = row["github"]
        fallback = p.get("page_observation")
        if fallback and (fallback["source"] != row["repository_url"] or g["status"] == "ok"):
            fallback = None
        focus.append(
            dict(
                row,
                page_observation=fallback,
                paper_url=safe_url(p["paper_url"]),
                basis=p["basis"],
                kind=p["kind"],
                status_label=STATUS.get(g["status"], g["status"]),
            )
        )
    repos = {r["repository"].lower() for r in focus}
    models = list(models_for(read_json(EXAMPLES / "yu_models.json"), repos))
    mentions = {r["repository"].lower() for r in rows if r["relation"] == "mentioned"} - repos
    targets = {p["canonical_paper_id"] for p in papers}
    matches = [
        dict(r, label=LABELS[r["verification"]["status"]])
        for r in rows
        if r["paper_id"] in targets
        and (
            r["relation"] != "curated_project"
            or any(e["kind"] in {"search", "text", "hyperlink"} for e in r["evidence"])
        )
    ]
    verified = [r for r in matches if r["verification"]["status"] in {"official_claim", "cross_linked"}]
    discovery.update(papers=papers, searches=stats["project_searches"], matches=matches)
    sample = reviewed(read_json(EXAMPLES / "f5_activity.json"))
    selected = {r["repository"].lower(): r for r in [*focus, *verified]}
    activity = collect_activity(list(selected.values()), activity_budget, cache, space_limit=space_limit)
    summary = dict(
        status="ok",
        curated_repositories=len(repos),
        measured_projects=sum(r["github"]["status"] == "ok" or bool(r["page_observation"]) for r in focus),
        page_observations=sum(bool(r["page_observation"]) for r in focus),
        other_mentioned_repositories=len(mentions - set(selected)),
        models=len(models),
        languages=len({r["language"] for r in models}),
        license_conflicts=sum(m["license_conflict"] for m in models),
        github_requests=stats["http_requests"],
        search_papers=len(papers),
        selected_papers=discovery["selected"],
        matched_pairs=len(matches),
        confirmed_pairs=len(verified),
        reviewed_code_examples=len(sample["usage"]),
        activity_requests=activity["requests"],
        activity_status=(
            "offline"
            if not activity_budget
            else "partial"
            if any(i["status"] != "ok" and not i.get("resolved_by") for i in activity["log"])
            else "ok"
        ),
    )
    data = dict(
        summary=summary,
        projects=focus,
        models=models,
        discovery=discovery,
        reviewed_pages=sample,
        activity=activity,
    )
    publish_ecosystem(output, data, parent=parent)
    write_activity_csv(output,data)
    return summary


def write_activity_csv(output,data):
    from citationclaw.core.community_report import safe_cell
    sample,activity=data["reviewed_pages"],data["activity"]
    with (output / "activity.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["repository", "metric", "value", "period", "origin", "source"])

        def emit(name, key, value, period, origin, source_url):
            writer.writerow([safe_cell(v) for v in (name, key, value, period, origin, source_url)])

        repo = sample["repository"]
        for month, total in sample["commits"]["months"].items():
            emit(repo, "commits", total, month, "reviewed_pages", " | ".join(sample["commits"]["sources"]))
        for window in sample["star_windows"]:
            emit(
                repo, "stars_gained_30d", window["gained"], window["end"], window["origin"], window["source"]
            )
        for point in sample["stars"]:
            for metric in ("stars", "forks"):
                emit(repo, metric, point[metric], point["date"], "reviewed_snapshot", point["source"])
        for name in ("issues", "contributors", "model"):
            item = sample[name]
            for metric, value in item.items():
                if isinstance(value, int):
                    emit(
                        repo,
                        name + "." + metric,
                        value,
                        item.get("as_of", sample["checked_on"]),
                        "reviewed_pages",
                        item["source"],
                    )
        for name, points in activity["history"].items():
            for point in points:
                for metric in ("stars", "forks"):
                    emit(name, metric, point[metric], point["observed_at"], point["origin"], point["api_url"])
        for item in activity["github"]:
            for metric in ("commits_52w", "contributors", "created_30d", "closed_30d"):
                key = (
                    metric + "_lower_bound"
                    if metric == "contributors" and item.get("lower_bound")
                    else metric
                )
                emit(
                    item["repository"], key, item[metric], item["issue_end"], "api", "ecosystem.json#activity"
                )
        if activity["hub"]:
            for model in [dict(model=repo, **activity["hub"]), *activity["hub"]["derivatives"]]:
                emit(
                    model["model"],
                    "downloads_30d",
                    model["downloads_30d"],
                    activity["log"][0]["observed_at"],
                    "api",
                    "https://huggingface.co/api/models/" + model["model"],
                )


def publish_ecosystem(output, data, *, parent=None, replay=False):
    from citationclaw.core.ecosystem_io import ENV, read_json, save_json
    from citationclaw.core.yu_insights import enrich, export_tables

    enrich(data, read_json(EXAMPLES / "yu_followups.json"))
    export_tables(output, data)
    save_json(output / "ecosystem.json", data)
    (output / "index.html").write_text(
        ENV.get_template("ecosystem.html").render(**data, parent=parent, replay=replay),
        encoding="utf8",
    )


def rebuild(source, output, *, parent=None):
    """Render trusted survey artifacts without changing the source or requesting remote data."""
    from shutil import copyfile
    from citationclaw.core.ecosystem_io import read_json

    data = read_json(source / "ecosystem.json")
    if not data or "discovery" not in data or "activity" not in data:
        raise ValueError("Expected a complete Yu ecosystem result folder")
    files = [
        "activity.csv",
        "github/community.html",
        "github/manifest.json",
        "github/repositories.jsonl",
        "github/repositories.csv",
    ]
    if any(not (source / f).is_file() for f in files):
        raise ValueError("Incomplete result folder")
    output.mkdir(parents=True, exist_ok=False)
    (output / "github").mkdir()
    for name in files:
        copyfile(source / name, output / name)
    data["replay_info"] = dict(source=source.name, network_requests=0)
    publish_ecosystem(output, data, replay=True, parent=parent)
    return data["summary"]


def options(parser):
    parser.add_argument("--space-limit", type=int, default=5, choices=range(31), metavar="0..30")
    parser.add_argument(
        "--yu-ecosystem", action="store_true", help="Run Kai Yu's separate GitHub and model survey"
    )
    parser.add_argument(
        "--activity-budget",
        type=int,
        choices=range(101),
        default=0,
        metavar="0..100",
        help="Separate request cap for GitHub activity and Hugging Face",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--ecosystem-snapshot", type=Path)
    group.add_argument(
        "--ecosystem-budget",
        type=int,
        choices=range(1, 101),
        metavar="1..100",
        help="Allow this many GitHub metadata, README and search requests. Default uses snapshots.",
    )


def link_dashboard(output):
    dashboard = output / "scholar_dashboard.html"
    if not (output / "ecosystem/index.html").is_file() or not dashboard.is_file():
        return
    page = dashboard.read_text(encoding="utf8")
    if "ecosystem/index.html" in page:
        return
    link = '<nav style="padding:1em"><a href="ecosystem/index.html">俞凯 · 开源生态与核验记录 →</a></nav>'
    dashboard.write_text(re.sub(r"(?i)<body[^>]*>", lambda m: m[0]+link, page, count=1), encoding="utf8")


class ParallelSurvey:
    def __init__(self, args, output, source=None):
        self.pool = None
        self.result = None
        if getattr(args, "yu_ecosystem", False):
            self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="yu-ecosystem")
            if getattr(args, "ecosystem_replay", None):
                self.job = self.pool.submit(
                    rebuild, args.ecosystem_replay, output / "ecosystem", parent="scholar_dashboard.html"
                )
                return
            self.job = self.pool.submit(
                survey,
                output / "ecosystem",
                source=source
                or getattr(args, "target_metadata", None)
                or (
                    (output / "selected_publications.json")
                    if (output / "selected_publications.json").is_file()
                    else None
                ),
                parent="scholar_agent_report.html"
                if getattr(args, "agent_enabled", False)
                else "scholar_dashboard.html",
                activity_budget=getattr(args, "activity_budget", 0),
                space_limit=getattr(args, "space_limit", 5),
                snapshot=args.ecosystem_snapshot,
                budget=args.ecosystem_budget or 0,
            )

    def finish(self):
        if self.pool:
            try:
                self.result = self.job.result()
            except Exception as exc:
                self.result = dict(status="failed", error_type=type(exc).__name__)
            finally:
                self.pool.shutdown()
                self.pool = None
        return self.result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output-dir", type=Path, required=True)
    cli.add_argument("--input", type=Path)
    cli.add_argument("--space-limit", type=int, default=5, choices=range(31), metavar="0..30")
    cli.add_argument("--replay", type=Path, help="Render a saved Yu survey with no network calls")
    group = cli.add_mutually_exclusive_group()
    group.add_argument("--snapshot", type=Path)
    group.add_argument("--budget", type=int, default=0)
    cli.add_argument("--activity-budget", type=int, choices=range(101), default=0, metavar="0..100")
    cli.add_argument(
        "--author-id", choices=["A5043098653"], help="Fetch OpenAlex works before project lookup"
    )
    cli.add_argument("--top-n", type=int, default=10)
    cli.add_argument(
        "--refresh", action="store_true", help="Fetch fresh GitHub results, respecting cached rate limits"
    )
    args = cli.parse_args()
    if args.replay:
        if (
            args.input
            or args.snapshot
            or args.budget
            or args.activity_budget
            or args.author_id
            or args.refresh
        ):
            cli.error("--replay cannot be combined with collection options")
        print(rebuild(args.replay, args.output_dir))
        raise SystemExit(0)
    if args.refresh and args.budget <= 0:
        cli.error("--refresh requires --budget greater than zero")
    print(
        survey(
            args.output_dir,
            source=args.input,
            snapshot=args.snapshot,
            budget=args.budget,
            refresh=args.refresh,
            activity_budget=args.activity_budget,
            author_id=args.author_id,
            top_n=args.top_n,
            space_limit=args.space_limit,
        )
    )
