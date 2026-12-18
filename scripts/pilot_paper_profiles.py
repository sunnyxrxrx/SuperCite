"""Extract profiles for the local OpenAlex pilot. Reuse successful results."""
import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path

from openai import AsyncOpenAI

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from citationclaw.app.config_manager import ConfigManager
from citationclaw.core.http_utils import make_async_client
from citationclaw.core.paper_profiler import PROMPT, extract_profile, for_entity_matching

DATA = ROOT / "data/oa_pilot_ky"


async def run(limit):
    cfg = ConfigManager().get()
    model = cfg.openai_model
    targets = json.loads((DATA / "targets.json").read_text(encoding="utf8"))[:limit]
    cache = DATA / "profiles"
    cache.mkdir(exist_ok=True)
    sem = asyncio.Semaphore(3)
    async with AsyncOpenAI(api_key=cfg.openai_api_key, base_url=cfg.openai_base_url,
                           http_client=make_async_client(timeout=60), max_retries=1) as client:
        async def process(w):
            title = w["title"]
            idx = w.get("abstract_inverted_index") or {}
            abstract = " ".join(word for _, word in sorted(
                (i, word) for word, positions in idx.items() for i in positions))
            row = {"id": w["id"], "title": title}
            if not abstract.strip():
                return dict(row, status="no_abstract")
            fingerprint = hashlib.sha256(json.dumps(
                [PROMPT, model, title, abstract]).encode()).hexdigest()
            file = cache / (fingerprint + ".json")
            if file.exists():
                return json.loads(file.read_text(encoding="utf8"))
            async with sem:
                try:
                    profile, usage = await extract_profile(client, model, title, abstract)
                except Exception as exc:
                    print(title[:30], type(exc).__name__, getattr(exc, "status_code", ""))
                    return dict(row, status="error", error=type(exc).__name__)
                result = dict(row, model=model, status="ok", profile=profile,
                              output_tokens=usage.completion_tokens if usage else None)
                file.write_text(json.dumps(result, ensure_ascii=False), encoding="utf8")
                return result

        results = await asyncio.gather(*(process(t) for t in targets))
    for row in results:
        if row["status"] == "ok":
            row["profile"] = for_entity_matching(row["profile"])
    suffix = "" if limit is None else f"_{limit}"
    path = DATA / f"paper_profiles{suffix}.json"
    path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf8")
    for r in results:
        print(r.get("output_tokens"), r["title"][:16], r.get("profile", r["status"]))
    if any(r["status"] == "error" for r in results):
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int)
    asyncio.run(run(parser.parse_args().limit))
