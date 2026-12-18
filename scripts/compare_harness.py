#!/usr/bin/env python3
"""Run and compare scholar-impact research harnesses.

The script deliberately uses only the Python standard library.  A harness can
be a local command (Codex CLI, another agent CLI, or a wrapper script) or an
OpenAI-compatible HTTP endpoint.  Every run is normalized into the same JSON
shape and the report renderer produces JSON, CSV, and a self-contained HTML
dashboard.

Example
-------
python scripts/compare_harness.py run \
  --task examples/harness/tasks/yu_kai.json \
  --harness examples/harness/harnesses.json \
  --out data/harness_compare/yu_kai

The command adapter receives a JSON task and an output-schema prompt on stdin.
Its stdout may be JSON, a JSON code block, or ordinary prose.  The HTTP
adapter posts the same payload to ``endpoint`` and accepts a JSON response.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import html
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


SCHEMA_VERSION = "1.0"
UNCERTAINTY_TERMS = (
    "unknown", "uncertain", "not verified", "insufficient", "未确认", "未知",
    "不确定", "无法证明", "尚无证据", "待定", "局限", "limitations",
)
TRACE_TERMS = ("source_url", "citation", "doi", "openalex", "location", "page", "页")
ADOPTION_TERMS = (
    "adopt", "use", "extend", "build on", "backbone", "采用", "使用", "扩展", "改造",
)


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        if default is not None:
            return default
        raise FileNotFoundError(path)
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def text_of(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def parse_json_output(raw: str) -> Any:
    """Parse the last useful JSON value from CLI output."""
    raw = raw.strip()
    candidates = [raw]
    candidates.extend(re.findall(r"```(?:json)?\s*(.*?)```", raw, flags=re.I | re.S))
    line_values = []
    for line in reversed(raw.splitlines()):
        if line.strip().startswith(("{", "[")):
            candidates.append(line.strip())
    for candidate in candidates:
        try:
            value = json.loads(candidate)
            if isinstance(value, dict) and not any(k in value for k in ("report", "evidence", "works", "claims", "findings")):
                for key in ("result", "output_text", "text", "content"):
                    nested = value.get(key)
                    if isinstance(nested, str) and nested.strip():
                        nested_value = parse_json_output(nested)
                        if not (isinstance(nested_value, dict) and nested_value.get("report") == nested):
                            return nested_value
                item = value.get("item")
                if isinstance(item, dict):
                    for key in ("text", "content", "output_text"):
                        if isinstance(item.get(key), str):
                            return parse_json_output(item[key])
            line_values.append(value)
            if isinstance(value, (dict, list)):
                return value
        except (json.JSONDecodeError, TypeError):
            continue
    if line_values:
        return line_values[-1]
    return {"report": raw}


def compact_task(task: dict[str, Any]) -> dict[str, Any]:
    """Keep the prompt bounded while preserving the evaluation contract."""
    out = dict(task)
    for key in ("reference_evidence", "reference_process"):
        value = out.get(key)
        if isinstance(value, list) and len(value) > 30:
            out[key] = value[:30]
    return out


def output_prompt(task: dict[str, Any]) -> str:
    return f"""You are one research harness in a controlled scholar-impact benchmark.
Research task:
{json.dumps(compact_task(task), ensure_ascii=False, indent=2)}

Return JSON with these fields when possible:
{{
  "report": "reader-facing Chinese report",
  "selection_criteria": "how representative works were selected",
  "works": [{{"id": "OpenAlex ID", "title": "...", "reason": "..."}}],
  "evidence": [{{"target_work_id": "...", "citing_work_id": "...", "citing_title": "...", "quote": "verbatim quote", "source_url": "URL or DOI", "location": "page/section", "relation": "adoption|extension|evaluation|background|unknown", "reason": "judgment and limits"}}],
  "process": {{"coverage": "counts and sampling", "unknowns": ["..."], "steps": ["..."]}}
}}
Keep claims tied to quoted evidence. Distinguish adoption, extension, evaluation, background, and unknown. Do not infer endorsement from co-authorship or benchmark inclusion.
"""


def run_command(spec: dict[str, Any], payload: dict[str, Any], timeout: int) -> tuple[Any, dict[str, Any]]:
    command = spec.get("command")
    if not command:
        raise ValueError("command harness requires 'command'")
    args = shlex.split(command, posix=os.name != "nt")
    started = time.perf_counter()
    try:
        input_mode = spec.get("input_mode", "json")
        stdin_value = payload["prompt"] if input_mode == "prompt" else json.dumps(payload, ensure_ascii=False)
        proc = subprocess.run(
            args,
            input=stdin_value,
            text=True,
            capture_output=True,
            timeout=timeout,
            cwd=spec.get("cwd") or None,
            env={**os.environ, **spec.get("env", {})},
            check=False,
        )
        raw = proc.stdout or proc.stderr
        parsed = parse_json_output(raw)
        meta = {"exit_code": proc.returncode, "stderr": proc.stderr[-4000:], "duration_seconds": round(time.perf_counter() - started, 3)}
        return parsed, meta
    except subprocess.TimeoutExpired as exc:
        return {"report": (exc.stdout or "") if isinstance(exc.stdout, str) else "", "error": "timeout"}, {"exit_code": None, "stderr": "timeout", "duration_seconds": round(time.perf_counter() - started, 3)}


def run_http(spec: dict[str, Any], payload: dict[str, Any], timeout: int) -> tuple[Any, dict[str, Any]]:
    endpoint = spec.get("endpoint")
    if not endpoint:
        raise ValueError("http harness requires 'endpoint'")
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", **spec.get("headers", {})}
    started = time.perf_counter()
    request = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
            return parse_json_output(raw), {"status": response.status, "duration_seconds": round(time.perf_counter() - started, 3)}
    except (urllib.error.URLError, TimeoutError) as exc:
        return {"error": str(exc)}, {"status": None, "duration_seconds": round(time.perf_counter() - started, 3)}


def run_openai_responses(spec: dict[str, Any], payload: dict[str, Any], timeout: int) -> tuple[Any, dict[str, Any]]:
    """Call the OpenAI Responses API without adding an SDK dependency."""
    api_key = os.environ.get(spec.get("api_key_env", "OPENAI_API_KEY"))
    if not api_key:
        return {"error": "missing OpenAI API key"}, {"status": None, "duration_seconds": 0}
    endpoint = spec.get("endpoint", "https://api.openai.com/v1/responses")
    body = {"model": spec.get("model", "gpt-4.1"), "input": payload["prompt"]}
    if spec.get("max_output_tokens"):
        body["max_output_tokens"] = spec["max_output_tokens"]
    request = urllib.request.Request(endpoint, data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}, method="POST")
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response_body = json.loads(response.read().decode("utf-8", errors="replace"))
        text = response_body.get("output_text")
        if not text:
            chunks = []
            for item in response_body.get("output", []):
                for content in item.get("content", []):
                    if isinstance(content, dict) and content.get("text"):
                        chunks.append(content["text"])
            text = "\n".join(chunks)
        result = parse_json_output(text) if text else response_body
        return result, {"status": 200, "duration_seconds": round(time.perf_counter() - started, 3), "model": body["model"]}
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        detail = getattr(exc, "read", lambda: b"")()
        return {"error": (detail.decode("utf-8", errors="replace") if detail else str(exc))}, {"status": None, "duration_seconds": round(time.perf_counter() - started, 3), "model": body["model"]}


def evidence_rows(result: Any) -> list[dict[str, Any]]:
    if not isinstance(result, dict):
        return []
    for key in ("evidence", "findings", "claims", "items"):
        value = result.get(key)
        if isinstance(value, list):
            return [x for x in value if isinstance(x, dict)]
    return []


def result_text(result: Any) -> str:
    if isinstance(result, dict):
        return " ".join(text_of(result.get(k, "")) for k in ("report", "selection_criteria", "process", "unknowns"))
    return text_of(result)


def score_result(task: dict[str, Any], result: Any, meta: dict[str, Any]) -> dict[str, Any]:
    rows = evidence_rows(result)
    task_ids = {str(x) for x in task.get("representative_work_ids", [])}
    selected = result.get("works", []) if isinstance(result, dict) else []
    selected_ids = {str(x.get("id")) for x in selected if isinstance(x, dict) and x.get("id")}
    target_ids = {str(x.get("target_work_id")) for x in rows if x.get("target_work_id")}
    trace = sum(bool(any(row.get(k) for k in ("source_url", "doi", "citation", "location"))) for row in rows)
    quotes = sum(bool(str(row.get("quote", "")).strip()) for row in rows)
    classified = sum(bool(row.get("relation") or row.get("citation_type")) for row in rows)
    reasoned = sum(bool(str(row.get("reason", "")).strip()) for row in rows)
    adoption = sum(any(t in text_of(row).lower() for t in ADOPTION_TERMS) for row in rows)
    unknown = sum(any(t in text_of(row).lower() for t in UNCERTAINTY_TERMS) for row in rows)
    full_text = result_text(result)
    criteria = bool((result.get("selection_criteria") if isinstance(result, dict) else "") or "筛选" in full_text or "selection" in full_text.lower())
    coverage = bool((result.get("process", {}).get("coverage") if isinstance(result, dict) and isinstance(result.get("process"), dict) else "") or "覆盖" in full_text or "coverage" in full_text.lower())
    unknowns = unknown > 0 or "unknowns" in (result if isinstance(result, dict) else {})
    dimensions = {
        "selection": 1.0 if criteria else 0.0,
        "work_coverage": min(1.0, len(selected_ids & task_ids) / max(1, len(task_ids))) if task_ids else min(1.0, len(selected_ids) / 3),
        "evidence_traceability": (trace + quotes + classified) / max(1, len(rows) * 3),
        "reasoned_judgment": reasoned / max(1, len(rows)),
        "adoption_or_extension": min(1.0, adoption / max(1, len(rows) * 0.35)),
        "uncertainty": 1.0 if unknowns else 0.0,
        "coverage_reporting": 1.0 if coverage else 0.0,
        "format_completeness": 1.0 if isinstance(result, dict) and rows and (result.get("report") or result.get("process")) else 0.0,
    }
    weights = {"selection": .10, "work_coverage": .12, "evidence_traceability": .22, "reasoned_judgment": .16, "adoption_or_extension": .18, "uncertainty": .10, "coverage_reporting": .07, "format_completeness": .05}
    score = round(100 * sum(dimensions[k] * weights[k] for k in weights), 1)
    return {"score": score, "dimensions": {k: round(v, 3) for k, v in dimensions.items()}, "counts": {"evidence": len(rows), "traced": trace, "quoted": quotes, "classified": classified, "reasoned": reasoned, "adoption_or_extension": adoption, "uncertain": unknown, "selected_works": len(selected_ids), "target_works_covered": len(target_ids & task_ids)}, "meta": meta}


def load_reference_task(task: dict[str, Any]) -> dict[str, Any]:
    task = dict(task)
    study_dir = Path(task.get("study_dir", "")) if task.get("study_dir") else None
    if study_dir and study_dir.exists():
        selection = read_json(study_dir / "selection.json", {})
        task.setdefault("representative_work_ids", [x.get("openalex_id") for x in selection.get("selected_publications", []) if x.get("openalex_id")])
        task.setdefault("reference_evidence", read_json(study_dir / "evidence.json", []))
        task.setdefault("reference_process", read_json(study_dir / "agent_runs.json", []))
    return task


def reference_result(study_dir: Path) -> dict[str, Any]:
    evidence = read_json(study_dir / "evidence.json", [])
    selection = read_json(study_dir / "selection.json", {})
    return {"report": (study_dir / "reader.html").read_text(encoding="utf-8", errors="replace") if (study_dir / "reader.html").exists() else "", "selection_criteria": "按语音任务分组并核对作者及被引排名", "works": [{"id": x.get("openalex_id"), "title": x.get("title"), "reason": x.get("selection_reason")} for x in selection.get("selected_publications", [])], "evidence": evidence, "process": {"coverage": f"{len(evidence)} evidence rows", "unknowns": ["未取得全文或未判定关系保持未知"]}}


def write_csv(path: Path, runs: list[dict[str, Any]]) -> None:
    fields = ["harness", "score", "duration_seconds", "evidence", "traced", "quoted", "classified", "reasoned", "adoption_or_extension", "uncertain", "selected_works", "target_works_covered", *[f"dimension_{x}" for x in ("selection", "work_coverage", "evidence_traceability", "reasoned_judgment", "adoption_or_extension", "uncertainty", "coverage_reporting", "format_completeness")]]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for run in runs:
            score = run["evaluation"]
            row = {"harness": run["harness"], "score": score["score"], "duration_seconds": score["meta"].get("duration_seconds")}
            row.update(score["counts"])
            row.update({f"dimension_{k}": v for k, v in score["dimensions"].items()})
            writer.writerow(row)


def render_html(task: dict[str, Any], runs: list[dict[str, Any]]) -> str:
    colors = ["#2e7d74", "#c06b36", "#6b5ca5", "#4e7796", "#ad4f67"]
    labels = {"selection": "筛选依据", "work_coverage": "代表作覆盖", "evidence_traceability": "证据可追溯", "reasoned_judgment": "判读说明", "adoption_or_extension": "采用/扩展", "uncertainty": "未知事项", "coverage_reporting": "覆盖统计", "format_completeness": "输出完整"}
    cards = []
    panels = []
    for i, run in enumerate(sorted(runs, key=lambda x: x["evaluation"]["score"], reverse=True)):
        ev = run["evaluation"]; color = colors[i % len(colors)]
        bars = "".join(f'<div class="metric"><div><span>{html.escape(labels[k])}</span><b>{round(v*100)}%</b></div><div class="track"><i style="width:{v*100:.1f}%;background:{color}"></i></div></div>' for k, v in ev["dimensions"].items())
        cards.append(f'<div class="card"><div class="card-top"><h2>{html.escape(run["harness"])}</h2><strong style="color:{color}">{ev["score"]}/100</strong></div><p>{ev["counts"]["evidence"]} 条证据 · {ev["counts"]["target_works_covered"]} 篇代表作覆盖 · {ev["meta"].get("duration_seconds", "?")} 秒</p>{bars}</div>')
        raw = html.escape(json.dumps(run.get("result"), ensure_ascii=False, indent=2))
        rows = []
        for row in evidence_rows(run.get("result"))[:80]:
            target = html.escape(str(row.get("target_work_id", "")))
            citing = html.escape(str(row.get("citing_title", "")))
            relation = html.escape(str(row.get("relation", row.get("citation_type", ""))))
            location = html.escape(str(row.get("location", row.get("source_url", ""))))
            rows.append(f'<tr><td>{target}</td><td>{citing}</td><td>{relation}</td><td>{location}</td></tr>')
        panels.append(f'<section><details><summary><b>{html.escape(run["harness"])}</b> 的证据明细与原始输出</summary><div class="table-wrap"><table><thead><tr><th>目标作品</th><th>施引作品</th><th>关系</th><th>定位</th></tr></thead><tbody>{"".join(rows) or "<tr><td colspan=4>没有可解析的证据条目</td></tr>"}</tbody></table></div><pre>{raw}</pre></details></section>')
    title = task.get("title") or task.get("author") or "Scholar impact harness comparison"
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(str(title))} · Harness 对比</title><style>
:root{{--bg:#f3f6f4;--ink:#18333a;--muted:#5f7174;--card:#fff;--line:#d7e2df;--accent:#2e7d74}}*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif}}main{{max-width:1180px;margin:auto;padding:28px 18px 60px}}header{{background:linear-gradient(130deg,#183b42,#2e7d74);color:white;padding:28px;border-radius:18px;margin-bottom:20px}}header h1{{margin:0 0 8px;font-size:clamp(24px,4vw,38px)}}header p{{margin:5px 0;color:#d9efea}}.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px}}.card,section{{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px;margin:14px 0;box-shadow:0 6px 18px #173b4212}}.card-top{{display:flex;justify-content:space-between;align-items:baseline;gap:12px}}h2{{margin:0;font-size:20px}}.card-top strong{{font-size:30px}}.card p,.metric span{{color:var(--muted)}}.metric{{margin-top:10px}}.metric>div:first-child{{display:flex;justify-content:space-between;font-size:13px}}.metric b{{font-variant-numeric:tabular-nums;color:var(--ink)}}.track{{height:8px;background:#e6eeeb;border-radius:999px;overflow:hidden;margin-top:4px}}.track i{{display:block;height:100%;border-radius:999px}}summary{{cursor:pointer;font-size:17px}}.table-wrap{{overflow:auto;margin-top:16px}}table{{width:100%;border-collapse:collapse;min-width:680px}}th,td{{text-align:left;padding:8px;border-bottom:1px solid var(--line);vertical-align:top}}th{{color:var(--muted);font-weight:600}}pre{{white-space:pre-wrap;max-height:420px;overflow:auto;background:#f1f5f3;padding:12px;border-radius:8px;font-size:12px}}.note{{color:var(--muted);font-size:13px}}@media(max-width:560px){{main{{padding:15px 10px 40px}}.card,section,header{{padding:15px}}}}</style><main><header><h1>{html.escape(str(title))}</h1><p>通用 Agent harness 对比 · 评分聚焦可回查证据与过程透明度</p><p class="note">任务：{html.escape(str(task.get("objective", "学术影响力调查")))}</p></header><div class="grid">{"".join(cards)}</div><section><h2>评分口径</h2><p>总分由筛选依据、代表作覆盖、证据可追溯、判读说明、采用/扩展识别、未知事项、覆盖统计和输出完整性加权组成。分数用于同一任务下的相对比较，不能解释为事实准确率。</p><p class="note">每个 harness 的原始 JSON 和证据明细都保留在下方，可回看失败、未知和未定位的结果。</p></section>{"".join(panels)}</main></html>'''


def cmd_run(args: argparse.Namespace) -> int:
    task = load_reference_task(read_json(Path(args.task)))
    specs = read_json(Path(args.harness))
    if isinstance(specs, dict):
        specs = specs.get("harnesses", [])
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    payload = {"task": task, "prompt": output_prompt(task), "schema_version": SCHEMA_VERSION}
    runs = []
    if args.include_reference and task.get("study_dir"):
        reference = reference_result(Path(task["study_dir"]))
        runs.append({"harness": "citationclaw-reference", "result": reference, "evaluation": score_result(task, reference, {"duration_seconds": 0, "source": "archived study"})})
    for spec in specs:
        name = spec.get("name") or spec.get("command") or spec.get("endpoint")
        if spec.get("type") == "http":
            result, meta = run_http(spec, payload, args.timeout)
        elif spec.get("type") == "openai_responses":
            result, meta = run_openai_responses(spec, payload, args.timeout)
        else:
            result, meta = run_command(spec, payload, args.timeout)
        evaluation = score_result(task, result, meta)
        runs.append({"harness": name, "result": result, "evaluation": evaluation, "spec": {k: v for k, v in spec.items() if k not in ("headers", "env")}})
    bundle = {"schema_version": SCHEMA_VERSION, "created_at": dt.datetime.now(dt.timezone.utc).isoformat(), "task": task, "runs": runs}
    write_json(out / "comparison.json", bundle)
    write_csv(out / "comparison.csv", runs)
    (out / "comparison.html").write_text(render_html(task, runs), encoding="utf-8")
    print(json.dumps({"out": str(out), "harnesses": [r["harness"] for r in runs], "scores": {r["harness"]: r["evaluation"]["score"] for r in runs}}, ensure_ascii=False, indent=2))
    return 0


def cmd_score(args: argparse.Namespace) -> int:
    bundle = read_json(Path(args.input))
    runs = bundle.get("runs", [])
    out = Path(args.out or Path(args.input).with_suffix(""))
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out / "comparison.csv", runs)
    (out / "comparison.html").write_text(render_html(bundle.get("task", {}), runs), encoding="utf-8")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run harnesses and write JSON/CSV/HTML")
    run.add_argument("--task", required=True, help="task JSON")
    run.add_argument("--harness", required=True, help="harness spec JSON")
    run.add_argument("--out", required=True, help="output directory")
    run.add_argument("--timeout", type=int, default=900)
    run.add_argument("--include-reference", action="store_true", help="include an archived CitationClaw study as a baseline")
    run.set_defaults(func=cmd_run)
    score = sub.add_parser("score", help="rerender an existing comparison bundle")
    score.add_argument("--input", required=True)
    score.add_argument("--out")
    score.set_defaults(func=cmd_score)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
