"""Cache for Phase 2 metadata results.

File: data/cache/metadata_cache.json
Key: DOI or paper_title.lower()
Value: {authors, affiliations, h_index, citations, source, fetched_at}
"""
import json
import os
import tempfile
import asyncio
from pathlib import Path
from datetime import datetime, timezone
from typing import Optional, Dict, Any

CACHE_FILE = Path("data/cache/metadata_cache.json")
WRITE_EVERY = 10


class MetadataCache:
    def __init__(self, cache_file: Optional[Path] = None, *, shared_cache=None, refresh=False):
        self._shared, self._refresh = shared_cache, refresh
        self._file = cache_file or CACHE_FILE
        self._data: Dict[str, Any] = {}
        self._pending = 0
        self._lock = None
        self._stats = {"hits": 0, "misses": 0, "updates": 0}
        if shared_cache is None:self._load()

    def _get_lock(self):
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    def _load(self):
        if self._file.exists():
            with open(self._file, encoding="utf-8") as f:
                self._data = json.load(f)

    def _make_key(self, doi: str, title: str) -> str:
        if doi:
            return doi.lower().strip()
        return title.lower().strip()

    async def get(self, doi: str = "", title: str = "", *, canonical_paper_id=None) -> Optional[dict]:
        if self._shared is not None:
            from citationclaw.core.document_schema import normalize_doi,stable_id
            canonical=canonical_paper_id or ('doi:'+normalize_doi(doi) if normalize_doi(doi) else None)
            if not canonical:
                self._stats['misses']+=1
                return None  # Never use a title-only legacy entry as a work identity.
            alias=self._shared.get('L1',stable_id('metadata_alias',canonical,'metadata_collector'),schema='metadata_alias_v1',refresh=self._refresh)
            if isinstance(alias,dict):canonical=alias['canonical_paper_id']
            value=self._shared.get('L1',stable_id('metadata',canonical,'metadata_collector'),schema='collector_metadata_v1',refresh=self._refresh)
            self._stats['hits' if value else 'misses']+=1
            return value
        async with self._get_lock():
            key = self._make_key(doi, title)
            entry = self._data.get(key)
            if entry:
                self._stats["hits"] += 1
                return entry
            self._stats["misses"] += 1
            return None

    async def update(self, doi: str, title: str, metadata: dict):
        if self._shared is not None:
            from citationclaw.core.document_schema import normalize_doi,stable_id
            from citationclaw.core.citation_identity import index_work_id
            canonical=('doi:'+normalize_doi(doi)) if normalize_doi(doi) else metadata.get('canonical_paper_id') or index_work_id(metadata)
            if canonical:
                self._shared.put('L1',stable_id('metadata',canonical,'metadata_collector'),metadata,schema='collector_metadata_v1',ttl=86400)
                alias=index_work_id(metadata)
                if alias and alias!=canonical:
                    self._shared.put('L1',stable_id('metadata_alias',alias,'metadata_collector'),{'canonical_paper_id':canonical},schema='metadata_alias_v1',ttl=86400)
                self._stats['updates']+=1
            return
        async with self._get_lock():
            key = self._make_key(doi, title)
            metadata["fetched_at"] = datetime.now(timezone.utc).isoformat()
            self._data[key] = metadata
            self._stats["updates"] += 1
            self._pending += 1
            if self._pending >= WRITE_EVERY:
                self._write()
                self._pending = 0

    async def flush(self):
        async with self._get_lock():
            if self._pending > 0:
                self._write()
                self._pending = 0

    def _write(self):
        self._file.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self._file.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self._file)
        except Exception:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    def stats(self) -> dict:
        return dict(self._stats)
