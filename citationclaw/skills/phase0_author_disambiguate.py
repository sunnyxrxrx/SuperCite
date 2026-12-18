"""Resolve candidate author signatures before representative-work selection."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import sys
import time

from citationclaw.app.config_manager import DATA_DIR
from citationclaw.core.author_disambiguation import (
    PACKAGE_VERSION, MODEL_VERSION, build_model_input, constraints_for,
    enrich_features, fingerprint, load_candidates, profile_seeds, sample_records,
    summarize_clusters, write_json,
)
from citationclaw.core.s2_client import S2Client, PAPER_FIELDS
from citationclaw.core.scholar_selection import parse_author_id
from citationclaw.skills.base import SkillContext, SkillResult

ROOT = Path(__file__).resolve().parents[2]


async def run_worker(python, input_file, output_file, cache_dir, log_dir, ctx, timeout=900):
    if not Path(python).is_file():
        raise ValueError("Current Python executable is missing; activate the citationclaw Conda environment.")
    env = {
        key: value for key, value in os.environ.items()
        if "API_KEY" not in key and "ACCESS_TOKEN" not in key
    }
    env["S2AND_BACKEND"] = "python"
    process = await asyncio.create_subprocess_exec(
        str(python), str(ROOT / "scripts/s2and_worker.py"),
        "--input", str(input_file), "--output", str(output_file),
        "--cache-dir", str(cache_dir),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env=env, start_new_session=True,
    )
    communication = asyncio.create_task(process.communicate())
    started = time.monotonic()

    async def stop():
        if process.returncode is None:
            try:
                process.terminate() if os.name == "nt" else os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            try:
                await asyncio.wait_for(process.wait(), 5)
            except asyncio.TimeoutError:
                try:
                    process.kill() if os.name == "nt" else os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await process.wait()

    try:
        last_log = started
        while not communication.done():
            await asyncio.wait({communication}, timeout=0.5)
            if ctx.cancel_check and ctx.cancel_check():
                raise InterruptedError("S2AND worker cancelled.")
            now = time.monotonic()
            if now - started > timeout:
                raise TimeoutError("S2AND worker exceeded its time budget.")
            if now - last_log >= 30:
                ctx.log(f"[S2AND] worker running for {int(now - started)}s")
                last_log = now
        stdout, stderr = await communication
        if process.returncode:
            raise RuntimeError(f"S2AND worker failed (exit {process.returncode}); inspect worker.stderr.log.")
        if not Path(output_file).is_file():
            raise RuntimeError("S2AND worker returned without a prediction file.")
        return json.loads(Path(output_file).read_text(encoding="utf-8"))
    finally:
        await stop()
        stdout, stderr = await communication
        Path(log_dir / "worker.stdout.log").write_bytes(stdout)
        Path(log_dir / "worker.stderr.log").write_bytes(stderr)


class AuthorDisambiguateSkill:
    name = "phase0_author_disambiguate"

    async def run(self, ctx: SkillContext, **kwargs) -> SkillResult:
        out = Path(kwargs["output_dir"])
        if out.exists() and any(out.iterdir()):
            raise ValueError("Disambiguation output directory must be empty; use a new directory for each run.")
        out.mkdir(parents=True, exist_ok=True)
        mode = kwargs.get("mode", "cluster")
        if mode not in ("cluster", "guided"):
            raise ValueError("Disambiguation mode must be cluster or guided.")
        profile = kwargs.get("profile") or {}
        if mode == "guided" and (not isinstance(profile.get("name"), str) or not profile["name"].strip()):
            raise ValueError("guided mode requires a target profile with a name.")
        if mode == "cluster":
            profile = {}
        for key in ("affiliations", "name_variants", "research_directions"):
            value = profile.get(key, [])
            if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
                raise ValueError(f"Profile {key} must be a list of strings.")
        manifest = {
            "status": "started", "mode": mode,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "package_version": PACKAGE_VERSION, "model_version": MODEL_VERSION,
            "backend": "python", "seed": 42, "requires_human_confirmation": True,
        }
        write_json(out / "run_manifest.json", manifest)
        client = S2Client(api_key=ctx.config.s2_api_key or None, batch_rate_limit_cooldowns=1, log=ctx.log)
        try:
            if kwargs.get("candidate_file"):
                candidate_path = Path(kwargs["candidate_file"])
                data = json.loads(candidate_path.read_text(encoding="utf-8"))
                manifest["candidate_source"] = str(candidate_path.resolve())
                manifest["retrieval_backend"] = "saved_snapshot"
            elif kwargs.get("author_id"):
                author_id = parse_author_id(kwargs["author_id"])
                fields = "authorId,name,url,paperCount,papers.paperId," + ",".join(
                    "papers." + field for field in (PAPER_FIELDS + ",publicationTypes").split(",")
                )
                data = await client.get_author_batch([author_id], fields)
                manifest["candidate_source"] = author_id
                manifest["retrieval_backend"] = "s2_author_batch_snapshot"
                write_json(out / "author_batch.json", data)
            else:
                raise ValueError("Provide candidate_file or author_id.")
            source, all_records = load_candidates(
                data, kwargs.get("focus_author_id"),
                kwargs.get("name_variants") or profile.get("name_variants", []),
            )
            seeds = profile_seeds(profile, all_records)
            constraints = constraints_for(profile, seeds, all_records)
            records = sample_records(all_records, kwargs.get("limit", 100), seeds, constraints)
            manifest.update({
                "source": source, "all_candidate_signatures": len(all_records),
                "sampled_signatures": len(records), "seed_signatures": seeds,
            })
            write_json(out / "candidate_snapshot.json", records)
            write_json(out / "profile.json", profile)
            write_json(out / "pilot_candidates.json", {
                "author": source,
                "publications": list({r["paper_id"]: r["paper"] for r in records}.values()),
            })
            ctx.log(f"[S2AND] {len(records)}/{len(all_records)} candidate signatures selected")
            features = await enrich_features(
                records, client, DATA_DIR / "cache/s2and_paper_features",
                ctx.log, ctx.cancel_check,
            )
            write_json(out / "candidate_snapshot.json", records)
            write_json(out / "unresolved.json", [r for r in records if r.get("unresolved_reason")])
            coverage = {
                "candidate_papers": len({r["paper_id"] for r in records}),
                "usable_papers": len({r["paper_id"] for r in records if not r.get("unresolved_reason")}),
                "rate_limited_papers": len({r["paper_id"] for r in records
                                            if r.get("unresolved_reason") == "feature_fetch_rate_limited"}),
            }
            manifest["feature_coverage"] = coverage
            payload = build_model_input(records, features, constraints)
            payload["mode"] = mode
            write_json(out / "model_input.json", payload)
            manifest.update(
                modeled_signatures=0, ready_signatures=len(payload["signatures"]),
                unresolved_signatures=len(records) - len(payload["signatures"]),
            )
            if not payload["signatures"]:
                raise ValueError("No signatures have usable production-model features; see candidate_snapshot.json.")
            if kwargs.get("prepare_only"):
                manifest.update(
                    status="features_prepared",
                    modeled_signatures=0, ready_signatures=len(payload["signatures"]),
                    unresolved_signatures=len(records) - len(payload["signatures"]),
                )
                return SkillResult(name=self.name, data={
                    "output_file": str(out / "model_input.json"), **manifest,
                })
            prediction = await run_worker(
                sys.executable,
                out / "model_input.json", out / "worker_result.json",
                DATA_DIR / "cache/s2and_predictions", out, ctx,
                timeout=kwargs.get("worker_timeout", 900),
            )
            modeled_ids = [key for ids in prediction["clusters"].values() for key in ids]
            if set(modeled_ids) != set(payload["signatures"]) or len(modeled_ids) != len(payload["signatures"]):
                raise ValueError("Worker partition does not cover every modeled signature exactly once.")
            run_fingerprint = fingerprint({
                "input": payload, "records": records, "profile": profile, "model": prediction["model"],
            })
            result = {
                "run_fingerprint": run_fingerprint, "mode": mode, "source": source,
                "profile": profile, "records": records, "clusters": prediction["clusters"],
                "model": prediction["model"],
                "feature_coverage": coverage,
                "summaries": summarize_clusters(prediction["clusters"], records, profile, seeds),
                "unresolved": [r for r in records if r.get("unresolved_reason")],
                "requires_human_confirmation": True,
            }
            write_json(out / "result.json", result)
            write_json(out / "clusters.json", result["clusters"])
            write_json(out / "cluster_summaries.json", result["summaries"])
            write_json(out / "unresolved.json", result["unresolved"])
            write_json(out / "review.template.json", {
                "run_fingerprint": run_fingerprint, "accepted_cluster_ids": [],
                "accepted_paper_ids": [], "rejected_paper_ids": [],
                "accepted_signature_ids": [], "rejected_signature_ids": [],
            })
            manifest.update({
                "status": "awaiting_human_review", "run_fingerprint": run_fingerprint,
                "modeled_signatures": len(modeled_ids), "unresolved_signatures": len(result["unresolved"]),
                "cluster_count": len(result["clusters"]), "model": prediction["model"],
                "worker_elapsed_seconds": prediction["elapsed_seconds"],
                "worker_peak_rss_kb": prediction["peak_rss_kb"], "prediction_cache_hit": prediction["cache_hit"],
            })
            ctx.log(f"[S2AND] {len(result['clusters'])} clusters; review required before selection")
            return SkillResult(name=self.name, data={"output_file": str(out / "result.json"), **manifest})
        except (asyncio.CancelledError, InterruptedError):
            manifest["status"] = "cancelled"
            raise
        except Exception as error:
            manifest.update(status="failed", error=str(error))
            raise
        finally:
            await client.close()
            write_json(out / "run_manifest.json", manifest)
