"""Download the two official S2AND preprocessing resources with resumable ranges."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import shutil
import time
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://s3-us-west-2.amazonaws.com/ai2-s2-research-public/s2and-release/"


def sha256(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def download(name, directory, workers, chunk_size):
    url = BASE + name
    with urlopen(Request(url, method="HEAD"), timeout=30) as response:
        size = int(response.headers["Content-Length"])
        etag = response.headers["ETag"]
    destination = directory / name
    previous_path = directory / "assets_manifest.json"
    previous = json.loads(previous_path.read_text(encoding="utf-8")) if previous_path.exists() else {}
    old = previous.get(name, {})
    if (
        destination.exists() and destination.stat().st_size == size
        and old.get("etag") == etag and old.get("sha256") == sha256(destination)
    ):
        print(f"{name}: verified cached artifact", flush=True)
        return old
    parts = directory / (name + ".parts")
    parts.mkdir(exist_ok=True)
    version = {"url": url, "etag": etag, "size": size, "chunk_size": chunk_size}
    version_path = parts / "version.json"
    if version_path.exists() and json.loads(version_path.read_text(encoding="utf-8")) != version:
        raise ValueError(f"Remote resource changed; use a fresh asset directory for {name}.")
    version_path.write_text(json.dumps(version), encoding="utf-8")

    def fetch(start):
        end = min(start + chunk_size, size) - 1
        target = parts / str(start)
        if target.exists() and target.stat().st_size == end - start + 1:
            return
        for attempt in range(3):
            try:
                request = Request(url, headers={"Range": f"bytes={start}-{end}", "If-Match": etag})
                with urlopen(request, timeout=60) as response:
                    if response.status != 206 or response.headers.get("Content-Range") != f"bytes {start}-{end}/{size}":
                        raise ValueError("Server did not return the requested byte range.")
                    temporary = target.with_suffix(".tmp")
                    with temporary.open("wb") as output:
                        shutil.copyfileobj(response, output, length=1024 * 1024)
                if temporary.stat().st_size != end - start + 1:
                    raise ValueError("Incomplete artifact byte range.")
                temporary.replace(target)
                return
            except Exception:
                if attempt == 2:
                    raise
                time.sleep(attempt + 1)

    starts = list(range(0, size, chunk_size))
    print(f"{name}: {size} bytes, {len(starts)} ranges, {workers} connections", flush=True)
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(fetch, start) for start in starts]
        for count, future in enumerate(as_completed(futures), 1):
            future.result()
            if count % 20 == 0 or count == len(futures):
                print(f"{name}: {count}/{len(futures)} ranges ready", flush=True)
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    with temporary.open("wb") as output:
        for start in starts:
            with (parts / str(start)).open("rb") as source:
                shutil.copyfileobj(source, output)
    if temporary.stat().st_size != size:
        raise ValueError("Assembled artifact size mismatch.")
    temporary.replace(destination)
    result = {**version, "sha256": sha256(destination)}
    shutil.rmtree(parts)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=ROOT / "data/cache/s2and_assets")
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--chunk-mb", type=int, default=2)
    args = parser.parse_args()
    if not 1 <= args.workers <= 128 or args.chunk_mb < 1:
        parser.error("workers must be 1..128 and chunk-mb must be positive")
    directory = args.directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    manifest_path = directory / "assets_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    for name in ("name_counts.pickle", "lid.176.bin"):
        manifest[name] = download(name, directory, args.workers, args.chunk_mb * 1024**2)
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (directory / "path_config.json").write_text(
        json.dumps({"main_data_dir": os.fspath(directory)}, indent=2), encoding="utf-8",
    )
    print("S2AND resources ready.", flush=True)


if __name__ == "__main__":
    main()
