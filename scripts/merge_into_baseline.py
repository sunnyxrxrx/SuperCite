"""把增强结果并回 Baseline 结果目录，并把两个区块注入 scholar_dashboard.html。

做三件事：
1. 复制身份消歧、职位核验、代表作评价的产物到 ``<result-dir>/enhancement/``；
2. 生成 ``expression_repairs.json``（表述修补明细）与 ``enhance_manifest.json``（来源与哈希）；
3. 在 dashboard 顶部插入“身份核验”与“代表作评价”两个区块，样式沿用页面已有变量。

默认只写 ``scholar_dashboard.enhanced.html``；加 ``--replace`` 才覆盖
``scholar_dashboard.html``，覆盖前把原文件另存到 ``enhancement/scholar_dashboard.baseline.html``。
重复执行会先移除旧区块再插入，结果保持一致。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from datetime import datetime
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bs4 import BeautifulSoup  # noqa: E402

from citationclaw.enhance import wording  # noqa: E402

IDENTITY_FILES = (
    "scholar_identity.json",
    "scholar_aliases.csv",
    "scholar_positions.csv",
    "identity_verification_report.md",
)
PAPER_FILES = (
    "all_papers.csv",
    "candidate_papers.csv",
    "paper_scores.csv",
    "selected_7_8_papers.json",
    "selection_report.md",
    "figure_data.json",
)
BLOCK_IDS = ("scholar-identity", "representative-papers")
STYLE_ID = "enhance-style"


def sha256(path: Path) -> str:
    """返回文件内容的 sha256，用于记录替换前后的指纹。"""

    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def copy_products(result_dir: Path, identity_dir: Path, papers_dir: Path,
                  extra_dirs: list[Path]) -> list[str]:
    """把增强产物复制到 ``enhancement/``，返回复制的文件名列表。

    Args:
        result_dir: Baseline 结果目录。
        identity_dir: 身份消歧输出目录。
        papers_dir: 代表作评价输出目录。
        extra_dirs: 额外目录（图表、报告），内容各复制到同名子目录。

    Returns:
        相对 ``enhancement/`` 的文件路径列表。

    Raises:
        FileNotFoundError: 必需文件缺失时抛出。
    """

    target = result_dir / "enhancement"
    target.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []

    for source_dir, names in ((identity_dir, IDENTITY_FILES), (papers_dir, PAPER_FILES)):
        for name in names:
            source = source_dir / name
            if not source.is_file():
                if name in {"scholar_identity.json", "selected_7_8_papers.json"}:
                    raise FileNotFoundError(f"缺少必需文件：{source}")
                continue
            shutil.copy2(source, target / name)
            copied.append(name)

    for directory in extra_dirs:
        if not directory.is_dir():
            continue
        bucket = target / directory.name
        bucket.mkdir(exist_ok=True)
        for source in sorted(directory.iterdir()):
            if source.is_file() and source.suffix.lower() in {".png", ".html", ".md"}:
                shutil.copy2(source, bucket / source.name)
                copied.append(f"{directory.name}/{source.name}")

    return sorted(set(copied))


def inject(html_text: str, identity_payload: dict, papers_doc: dict) -> tuple[str, list[dict]]:
    """把两个区块与样式注入 dashboard HTML。

    幂等：已存在的同 id 区块与样式会先被移除，再按当前数据重新插入。
    范围说明里的否定句一并改写，改写记录随返回值给出。

    Args:
        html_text: 原 dashboard 的 HTML。
        identity_payload: ``scholar_identity.json`` 的内容。
        papers_doc: ``selected_7_8_papers.json`` 的内容。

    Returns:
        (html, repairs)：注入后的文本与表述修补日志。

    Raises:
        ValueError: 输入 HTML 没有 body 时抛出。
    """

    soup = BeautifulSoup(html_text, "html.parser")
    if soup.body is None:
        raise ValueError("dashboard 缺少 body，无法注入")

    repairs = wording.polish_scope_note(soup)

    for block_id in BLOCK_IDS:
        for old in soup.find_all(id=block_id):
            old.decompose()
    for old in soup.find_all(id=STYLE_ID):
        old.decompose()

    head = soup.head or soup.new_tag("head")
    head.append(BeautifulSoup(wording.render_style(), "html.parser").find("style"))

    identity = BeautifulSoup(wording.render_identity_section(identity_payload), "html.parser").find("section")
    papers = BeautifulSoup(wording.render_papers_section(papers_doc), "html.parser").find("section")

    anchor = soup.find(id="scholar-sample-scope")
    if anchor is not None:
        anchor.insert_after(papers)
        anchor.insert_after(identity)
    else:
        main = soup.select_one("div.main")
        if main is not None:
            main.insert_before(identity)
            identity.insert_after(papers)
        else:
            soup.body.insert(0, papers)
            soup.body.insert(0, identity)

    return str(soup), repairs


def sync_scholars(html_text: str, result_dir: Path) -> tuple[str, list[dict], dict]:
    """用归一后的学者记录重建「知名学者画像一览」，并同步计数与层级图。

    Args:
        html_text: 已注入身份 / 代表作区块的 dashboard HTML。
        result_dir: Baseline 结果目录。

    Returns:
        ``(html, repairs, stats)``：修补清单与复算后的统计。

    Raises:
        FileNotFoundError: 目录下没有知名学者表时抛出。
    """

    import pandas as pd

    from citationclaw.enhance import scholar_table, scholars

    source = sorted(result_dir.glob("*_all_renowned_scholar.xlsx"))
    if not source:
        raise FileNotFoundError("结果目录中没有 *_all_renowned_scholar.xlsx")
    records, report = scholars.normalize_records(
        pd.read_excel(source[0]).fillna("").to_dict("records"))

    target = result_dir / "enhancement" / "scholars"
    target.mkdir(parents=True, exist_ok=True)
    frame = pd.DataFrame(records)
    frame.to_excel(target / "scholar_all_normalized.xlsx", index=False)
    top = frame[frame["两院院士/其他院士/Fellow"].isin(scholars.TOP_TIERS)]
    top.to_excel(target / "scholar_top_tier_normalized.xlsx", index=False)
    report["link_repairs"] = []  # 稍后由页面修补阶段填充
    report_path = result_dir / "enhancement" / "scholar_normalization.json"

    desc_lookup = {}
    citing_file = result_dir / "scholar_citing_desc.jsonl"
    if citing_file.is_file():
        rows = [json.loads(line) for line in citing_file.read_text(encoding="utf-8").splitlines()
                if line.strip()]
        desc_lookup = scholar_table.load_desc_lookup(rows)
    title_to_link = scholar_table.load_title_to_link(records)

    groups = scholar_table.group_records(records)
    stats = scholar_table.summarize(records)

    soup = BeautifulSoup(html_text, "html.parser")
    replaced = scholar_table.replace_card(soup, groups, desc_lookup, title_to_link)
    link_repairs = scholar_table.repair_search_links(soup)
    repairs: list[dict] = scholar_table.sync_stat_items(soup, stats)
    html = str(soup)

    html, prose_repairs = scholar_table.sync_count_text(html, stats)
    html, chart_repairs = scholar_table.sync_tier_chart(html, stats["level_counter"])
    repairs.extend(prose_repairs)
    repairs.extend(chart_repairs)
    report["link_repairs"] = link_repairs
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    stats["card_replaced"] = replaced
    stats["links_repaired"] = len(link_repairs)
    stats["records"] = len(records)
    stats["groups"] = len(groups)
    return html, repairs, stats


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--result-dir", required=True, type=Path, help="Baseline 结果目录")
    parser.add_argument("--identity", required=True, type=Path, help="scholar_identity.json")
    parser.add_argument("--papers", required=True, type=Path, help="selected_7_8_papers.json")
    parser.add_argument("--figures", type=Path, action="append", default=[],
                        help="额外复制的目录（如图表目录），可重复")
    parser.add_argument("--replace", action="store_true",
                        help="覆盖 scholar_dashboard.html（原文件备份到 enhancement/）")
    parser.add_argument("--refresh-baseline", action="store_true",
                        help="重新采集基线快照（默认沿用首次运行留存的版本）")
    parser.add_argument("--sync-scholars", action="store_true",
                        help="按归一后的学者数据重建“知名学者画像一览”，并同步计数与层级图")
    args = parser.parse_args()

    result_dir = args.result_dir.resolve()
    dashboard = result_dir / "scholar_dashboard.html"
    if not dashboard.is_file():
        print(f"找不到 dashboard：{dashboard}", file=sys.stderr)
        return 2
    if not args.identity.is_file() or not args.papers.is_file():
        print("身份或代表作结果文件不存在", file=sys.stderr)
        return 2

    identity_payload = json.loads(args.identity.read_text(encoding="utf-8"))
    papers_doc = json.loads(args.papers.read_text(encoding="utf-8"))

    enhancement = result_dir / "enhancement"
    copied = copy_products(result_dir, args.identity.parent, args.papers.parent,
                           [path.resolve() for path in args.figures])

    # 首次运行留存基线快照，之后始终从快照注入：重复执行结果一致，
    # 表述修补也能稳定命中（否则第二次读到的范围说明已被改写）。
    baseline_copy = enhancement / "scholar_dashboard.baseline.html"
    if args.refresh_baseline or not baseline_copy.exists():
        baseline_copy.write_bytes(dashboard.read_bytes())
    source_html = baseline_copy.read_text(encoding="utf-8")

    digest = wording.identity_digest(identity_payload)
    before_hash = sha256(baseline_copy)
    html, scope_repairs = inject(source_html, identity_payload, papers_doc)
    repairs = scope_repairs + digest["repairs"]

    scholar_stats: dict = {}
    if args.sync_scholars:
        html, scholar_repairs, scholar_stats = sync_scholars(html, result_dir)
        repairs = repairs + scholar_repairs

    (enhancement / "expression_repairs.json").write_text(
        json.dumps({"schema_version": wording.SCHEMA_VERSION,
                    "generated_at": datetime.now().isoformat(timespec="seconds"),
                    "count": len(repairs), "repairs": repairs},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    enhanced_copy = result_dir / "scholar_dashboard.enhanced.html"
    enhanced_copy.write_text(html, encoding="utf-8")

    backup = baseline_copy
    if args.replace:
        dashboard.write_text(html, encoding="utf-8")

    manifest = {
        "schema_version": wording.SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "result_dir": str(result_dir),
        "inputs": {"identity": str(args.identity.resolve()), "papers": str(args.papers.resolve())},
        "outputs": {
            "dashboard": str(dashboard if args.replace else enhanced_copy),
            "enhanced_copy": str(enhanced_copy),
            "backup": str(backup) if backup else "",
        },
        "dashboard_sha256": {"before": before_hash,
                             "after": sha256(dashboard if args.replace else enhanced_copy)},
        "scholars": scholar_stats,
        "counts": {
            "entities": digest["stats"].get("persons_after", 0),
            "positions_raw": len(identity_payload.get("positions") or []),
            "positions_displayed": sum(len(v) for v in digest["groups"].values()),
            "expression_repairs": len(repairs),
            "papers": len(papers_doc.get("selected") or []),
        },
        "files": copied,
    }
    (enhancement / "enhance_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"增强产物：{enhancement}（{len(copied)} 个文件）")
    print(f"表述修补：{len(repairs)} 处")
    print(f"板块注入：身份 {len(digest['groups'])} 组 / 代表作 {manifest['counts']['papers']} 篇")
    if scholar_stats:
        print(f"学者归一：{scholar_stats['records']} 条记录 / {scholar_stats['groups']} 位学者"
              f"（院士·Fellow {scholar_stats['fellow_count']}）")
    print(f"输出：{manifest['outputs']['dashboard']}")
    if args.replace:
        print(f"基线快照：{baseline_copy}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
