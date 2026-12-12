"""把 Token 用量板块注入 scholar_dashboard.html。

默认读 ``<result-dir>/token_usage.json`` 写回 ``<result-dir>/scholar_dashboard.html``；
也可用 ``--usage`` / ``--dashboard`` 单独指定。``--demo`` 生成一份示例用量并注入到
指定的看板副本，用于先看效果，不代表真实运行数据。
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import random
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from citationclaw.app.token_panel import inject, relabel  # noqa: E402


DEMO_STAGES = [
    ("施引分析与描述抽取", "citationclaw.app.task_executor", "gemini-3-flash-preview-nothinking", 430, 9800, 780),
    ("知名学者检索", "citationclaw.core.scholar_search_agent", "gemini-3-flash-preview-nothinking", 96, 7400, 620),
    ("看板洞察与问答语料", "citationclaw.core.dashboard_generator", "deepseek-flash", 24, 12400, 1650),
    ("论文画像", "citationclaw.core.paper_profiler", "deepseek-flash", 40, 5200, 540),
    ("PDF 作者抽取", "citationclaw.core.pdf_author_extractor", "gemini-3-flash-preview-nothinking", 58, 3100, 260),
]


def build_demo() -> dict:
    """构造一份结构真实的示例用量（固定随机种子，可重复）。"""

    rng = random.Random(20261212)
    records = []
    clock = 0.0
    for stage, module, model, calls, prompt_base, completion_base in DEMO_STAGES:
        for _ in range(calls):
            clock += rng.uniform(1.2, 6.4)
            prompt = max(200, int(rng.gauss(prompt_base, prompt_base * 0.18)))
            completion = max(20, int(rng.gauss(completion_base, completion_base * 0.25)))
            records.append({
                "t": round(clock, 2),
                "model": model,
                "stage": stage,
                "module": module,
                "prompt_tokens": prompt,
                "completion_tokens": completion,
                "total_tokens": prompt + completion,
                "elapsed": round(rng.uniform(0.8, 5.5), 3),
            })
    by_stage, by_model = {}, {}
    for record in records:
        for key, bucket in (("stage", by_stage), ("model", by_model)):
            item = bucket.setdefault(record[key], {
                key: record[key], "calls": 0, "prompt_tokens": 0,
                "completion_tokens": 0, "total_tokens": 0, "elapsed": 0.0,
            })
            item["calls"] += 1
            item["prompt_tokens"] += record["prompt_tokens"]
            item["completion_tokens"] += record["completion_tokens"]
            item["total_tokens"] += record["total_tokens"]
            item["elapsed"] = round(item["elapsed"] + record["elapsed"], 3)
    prompt_total = sum(r["prompt_tokens"] for r in records)
    completion_total = sum(r["completion_tokens"] for r in records)
    totals = {
        "calls": len(records),
        "metered_calls": len(records),
        "unmetered_calls": 0,
        "prompt_tokens": prompt_total,
        "completion_tokens": completion_total,
        "total_tokens": prompt_total + completion_total,
    }
    totals["average_tokens"] = round(totals["total_tokens"] / len(records), 1)
    return {
        "schema_version": 1,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "duration_seconds": round(clock, 1),
        "totals": totals,
        "by_stage": sorted(by_stage.values(), key=lambda i: -i["total_tokens"]),
        "by_model": sorted(by_model.values(), key=lambda i: -i["total_tokens"]),
        "unmetered": [],
        "records": records,
        "notes": ["示例数据：结构与本工具输出一致，数值由固定种子生成，不代表真实调用。"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result-dir", type=Path, help="结果目录，默认读取其中的 token_usage.json")
    parser.add_argument("--usage", type=Path, help="token_usage.json 路径")
    parser.add_argument("--dashboard", type=Path, help="scholar_dashboard.html 路径")
    parser.add_argument("--demo", action="store_true", help="生成示例用量（用于预览板块效果）")
    parser.add_argument("--out-usage", type=Path, help="--demo 时把示例用量写到这里")
    parser.add_argument("--relabel", action="append", default=[], metavar="OLD=NEW",
                        help="按显式映射改写阶段名，可重复；只用于有独立日志可核对的旧数据")
    args = parser.parse_args()

    usage_path = args.usage
    dashboard = args.dashboard
    if args.result_dir:
        usage_path = usage_path or (args.result_dir / "token_usage.json")
        dashboard = dashboard or (args.result_dir / "scholar_dashboard.html")
    if dashboard is None:
        parser.error("需要 --result-dir 或 --dashboard。")

    if args.demo:
        summary = build_demo()
        if args.out_usage:
            args.out_usage.parent.mkdir(parents=True, exist_ok=True)
            args.out_usage.write_text(
                json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
            )
            print(f"示例用量：{args.out_usage}")
    else:
        if usage_path is None or not usage_path.is_file():
            parser.error(f"找不到用量文件：{usage_path}")
        summary = json.loads(usage_path.read_text(encoding="utf-8"))

    if not dashboard.is_file():
        parser.error(f"找不到看板：{dashboard}")
    mapping = {}
    for pair in args.relabel:
        if "=" not in pair:
            parser.error(f"--relabel 需要 OLD=NEW 形式：{pair}")
        old, new = pair.split("=", 1)
        mapping[old.strip()] = new.strip()
    if mapping:
        summary = relabel(summary, mapping)
        if usage_path and not args.demo:
            raw = usage_path.with_suffix(".raw.json")
            if not raw.exists():
                raw.write_text(usage_path.read_text(encoding="utf-8"), encoding="utf-8")
                print(f"原始用量已备份：{raw}")
            usage_path.write_text(
                json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
            )
            print(f"已改写阶段名并回写：{usage_path}")
    result = inject(dashboard, summary)
    print(f"已注入 Token 板块：{result['dashboard']}（合计 {result['total_tokens']:,} token）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
