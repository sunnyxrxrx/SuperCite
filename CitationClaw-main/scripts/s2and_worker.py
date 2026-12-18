"""S2AND subprocess in the shared Python 3.11 environment; no CitationClaw configuration or API calls."""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
try:
    import resource
except ImportError:  # Windows has no resource module.
    resource = None
import time


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


def run(args):
    started = time.monotonic()
    os.environ["S2AND_BACKEND"] = "python"
    for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[name] = str(args.threads)
    asset_dir = Path(__file__).resolve().parents[1] / "data/cache/s2and_assets"
    asset_manifest = asset_dir / "assets_manifest.json"
    if not asset_manifest.exists() or not (asset_dir / "path_config.json").exists():
        raise ValueError("Run scripts/setup_s2and_assets.py before model inference.")
    asset_info = json.loads(asset_manifest.read_text(encoding="utf-8"))
    for name in ("name_counts.pickle", "lid.176.bin"):
        path = asset_dir / name
        if not path.exists() or path.stat().st_size != asset_info[name]["size"]:
            raise ValueError(f"Incomplete S2AND resource: {name}")
        with path.open("rb") as source:
            actual_hash = hashlib.file_digest(source, "sha256").hexdigest()
        if actual_hash != asset_info[name]["sha256"]:
            raise ValueError(f"S2AND resource checksum changed: {name}")
    os.environ["S2AND_PATH_CONFIG"] = str(asset_dir / "path_config.json")
    import numpy as np
    from s2and.consts import CLUSTER_SEEDS_LOOKUP
    from s2and.data import ANDData
    from s2and.production_model import DEFAULT_PRODUCTION_MODEL_DIR, load_production_model

    version = importlib.metadata.version("s2and")
    if version != "0.51.2":
        raise ValueError(f"Expected s2and==0.51.2, found {version}")
    model_dir = Path(DEFAULT_PRODUCTION_MODEL_DIR)
    if not model_dir.is_dir() or model_dir.name != "production_model_v1.21":
        raise ValueError("The bundled native production_model_v1.21 directory is required.")
    model = load_production_model(model_dir)
    model.n_jobs = args.threads
    model.classifier.n_jobs = args.threads
    model.nameless_classifier.n_jobs = args.threads
    model.use_cache = False
    model_info = {
        "package_version": version, "model_version": model_dir.name,
        "manifest_sha256": hashlib.sha256((model_dir / "manifest.json").read_bytes()).hexdigest(),
        "backend": "python", "threads": args.threads, "eps": float(model.cluster_model.eps),
        "assets_sha256": {name: data["sha256"] for name, data in asset_info.items()},
        "memory_budget_gb": args.memory_gb,
    }
    if abs(model_info["eps"] - 0.65) > 1e-8:
        raise ValueError("Unexpected production clustering threshold.")
    payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
    cache_key = hashlib.sha256(json.dumps({
        "input": payload, "model": model_info,
    }, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    cache_file = Path(args.cache_dir) / (cache_key + ".json")
    expected = set(payload["signatures"])
    if cache_file.exists():
        result = json.loads(cache_file.read_text(encoding="utf-8"))
        result["cache_hit"] = True
    elif not expected:
        result = {"clusters": {}, "model": model_info, "cache_hit": False}
    else:
        supervision = {
            (pair["a"], pair["b"]): CLUSTER_SEEDS_LOOKUP[pair["relation"]]
            for pair in payload["constraints"]
        }
        dataset = ANDData(
            signatures=payload["signatures"], papers=payload["papers"],
            name="citationclaw_disambiguation", mode="inference",
            clusters=None, cluster_seeds=None,
            specter_embeddings={
                key: np.asarray(vector) for key, vector in payload["embeddings"].items()
            },
            n_jobs=args.threads, load_name_counts=True, compute_reference_features=False,
        )
        clusters, _ = model.predict(
            dataset.get_blocks(), dataset, backend="python", use_s2_clusters=False,
            partial_supervision=supervision,
            total_ram_bytes=args.memory_gb * 1024**3,
        )
        result = {
            "clusters": {str(key): sorted(ids) for key, ids in sorted(clusters.items())},
            "model": model_info, "cache_hit": False,
        }
    members = [key for ids in result["clusters"].values() for key in ids]
    if set(members) != expected or len(members) != len(expected):
        raise ValueError("S2AND output lost or duplicated signatures.")
    assignments = {key: group for group, ids in result["clusters"].items() for key in ids}
    for pair in payload["constraints"]:
        same = assignments[pair["a"]] == assignments[pair["b"]]
        if same != (pair["relation"] == "require"):
            raise ValueError("The predicted partition violates an explicit constraint.")
    result["elapsed_seconds"] = time.monotonic() - started
    result["peak_rss_kb"] = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss if resource else None)
    Path(args.cache_dir).mkdir(parents=True, exist_ok=True)
    if not result["cache_hit"]:
        write_json(cache_file, result)
    write_json(args.output, result)
    print(json.dumps({
        "signatures": len(expected), "clusters": len(result["clusters"]),
        "elapsed_seconds": result["elapsed_seconds"], "cache_hit": result["cache_hit"],
    }), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--cache-dir", required=True)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--memory-gb", type=int, default=8)
    args = parser.parse_args()
    if args.threads < 1 or args.memory_gb < 1:
        parser.error("threads and memory-gb must be positive")
    run(args)


if __name__ == "__main__":
    main()
