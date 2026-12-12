"""Local SPECTER2 inference shared by the pilot and the scholar pipeline."""
from pathlib import Path
import numpy as np
import torch
from adapters import AutoAdapterModel
from transformers import AutoTokenizer

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "model/specter2_base"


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
    texts = [w["title"] + tokenizer.sep_token + (w.get("abstract") or "") for w in docs.values()]
    order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
    vectors = np.empty((len(texts), 768), dtype=np.float32)
    for i in range(0, len(order), 16):
        ids = order[i:i+16]
        batch = tokenizer([texts[j] for j in ids], padding=True, truncation=True,
                          max_length=512, return_tensors="pt").to(device)
        cls = model(**batch).last_hidden_state[:, 0, :].float()
        vectors[ids] = torch.nn.functional.normalize(cls, dim=1).cpu().numpy()
        if i % 512 == 0:
            print(i + len(ids), "/", len(texts), flush=True)
    assert np.allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-5)
    return dict(zip(docs, vectors))
