"""Offline retrieval pilot using the cached OpenAlex candidate lists."""
import csv
import json
import os
import time
from pathlib import Path

os.environ["HF_HUB_OFFLINE"] = "1"
import numpy as np
import torch
from adapters import AutoAdapterModel
from transformers import AutoTokenizer

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/oa_pilot_ky"
BASE = ROOT / "model/specter2_base"


def read(name):
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf8"))


def wid(work):
    return work["id"].rsplit("/", 1)[-1]


def abstract(work):
    index = work.get("abstract_inverted_index") or {}
    return " ".join(word for _, word in sorted(
        (position, word) for word, positions in index.items() for position in positions
    ))


@torch.inference_mode()
def encode(docs):
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(torch.__version__, torch.cuda.get_device_name() if device == "cuda" else device)
    tokenizer = AutoTokenizer.from_pretrained(BASE, local_files_only=True)
    model = AutoAdapterModel.from_pretrained(BASE, local_files_only=True)
    model.load_adapter(str(ROOT / "model/specter2"), load_as="specter2", set_active=True)
    assert "specter2" in model.active_adapters.flatten()
    model.eval().to(device)
    if device == "cuda":
        model.half()
    texts = [w["title"] + tokenizer.sep_token + abstract(w) for w in docs.values()]
    order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
    vectors = np.empty((len(texts), 768), dtype=np.float32)
    start = time.perf_counter()
    for i in range(0, len(order), 16):
        ids = order[i:i+16]
        batch = tokenizer([texts[j] for j in ids], padding=True, truncation=True,
                          max_length=512, return_tensors="pt").to(device)
        cls = model(**batch).last_hidden_state[:, 0, :].float()
        vectors[ids] = torch.nn.functional.normalize(cls, dim=1).cpu().numpy()
        if i % 512 == 0:
            print(i + len(ids), "/", len(texts), flush=True)
    assert np.allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-5)
    print(vectors.shape, "encoding seconds", round(time.perf_counter()-start, 2))
    np.savez(DATA / "specter2.npz", ids=list(docs), vectors=vectors)
    return dict(zip(docs, vectors))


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
