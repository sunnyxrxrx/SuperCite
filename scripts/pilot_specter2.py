"""Offline retrieval pilot using the cached OpenAlex candidate lists."""
import csv
import json
import os
import sys
from pathlib import Path

os.environ["HF_HUB_OFFLINE"] = "1"
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/oa_pilot_ky"
sys.path.insert(0, str(ROOT))
from citationclaw.core.specter_encoder import encode as encode_works


def read(name):
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf8"))


def wid(work):
    return work["id"].rsplit("/", 1)[-1]


def abstract(work):
    index = work.get("abstract_inverted_index") or {}
    return " ".join(word for _, word in sorted(
        (position, word) for word, positions in index.items() for position in positions
    ))


def encode(docs):
    features = encode_works({k: {"title": w["title"], "abstract": abstract(w)} for k,w in docs.items()})
    np.savez(DATA / "specter2.npz", ids=list(docs), vectors=np.stack(list(features.values())))
    return features


def main():
    targets = read("targets")
    candidates = {wid(t): read(wid(t)) for t in targets}
    docs = {wid(c): c for cs in candidates.values() for c in cs}
    docs.update({wid(t): t for t in targets})
    vectors = encode(docs)
    with (DATA / "specter2_rankings.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["target_id", "target_title", "citing_id", "citing_title",
                         "rank", "original_rank", "cosine", "target_has_abstract",
                         "citing_has_abstract"])
        for t in targets:
            k = wid(t)
            ranked = sorted(enumerate(candidates[k], 1),
                            key=lambda pair: -float(vectors[k] @ vectors[wid(pair[1])]))
            for rank, (original, c) in enumerate(ranked, 1):
                score = float(vectors[k] @ vectors[wid(c)])
                writer.writerow([k, t["title"], wid(c), c["title"], rank, original,
                                 round(score, 6), bool(abstract(t)), bool(abstract(c))])
                if t == targets[0] and rank <= 3:
                    print(rank, round(score, 4), c["title"])


if __name__ == "__main__":
    main()
