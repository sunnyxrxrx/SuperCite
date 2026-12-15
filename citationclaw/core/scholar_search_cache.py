"""Persistent cache for Phase 3 scholar search results.

Avoids re-querying the search LLM for papers already analyzed.
Cache key: paper_title (lowercased, stripped).
Cache value: list of scholar dicts [{name, tier, honors, affiliation, country, position}].
"""
import json
import asyncio
import tempfile
from pathlib import Path
from typing import Optional, List
from datetime import datetime, timezone


class ScholarSearchCache:
    """File-based cache for scholar search results."""

    def __init__(self, cache_file: Path = Path("data/cache/scholar_search_cache.json"), *, shared_cache=None, analysis_version=''):
        self._shared,self._analysis_version=shared_cache,analysis_version
        self.cache_file = cache_file
        self.cache_file.parent.mkdir(parents=True, exist_ok=True)
        self._data: dict = self._load() if shared_cache is None else {}
        self._lock = asyncio.Lock()
        self._dirty = 0
        self._hits = 0
        self._misses = 0

    def _load(self) -> dict:
        if self.cache_file.exists():
            try:
                with open(self.cache_file, encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                return {}
        return {}

    def _save(self):
        """Atomic write to disk."""
        tmp = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", dir=self.cache_file.parent,
            delete=False, encoding="utf-8"
        )
        try:
            json.dump(self._data, tmp, ensure_ascii=False, indent=2)
            tmp.close()
            Path(tmp.name).replace(self.cache_file)
        except Exception:
            tmp.close()
            Path(tmp.name).unlink(missing_ok=True)
            raise

    @staticmethod
    def _make_key(paper_title: str) -> str:
        return paper_title.strip().lower()

    def get(self, paper_title: str) -> Optional[List[dict]]:
        """Get cached scholar results for a paper. Returns None on miss."""
        entry = self.get_outcome(paper_title)
        return entry["scholars"] if entry else None

    def get_outcome(self, paper_title: str, *, canonical_paper_id=None) -> Optional[dict]:
        """Legacy entries lack proof of a successful investigation; re-query them."""
        if self._shared is not None:
            from citationclaw.core.document_schema import stable_id
            entry=self._shared.get('L1',stable_id('scholar_investigation',canonical_paper_id,self._analysis_version),schema='scholar_outcome_v2') if canonical_paper_id else None
        else:
            key = self._make_key(paper_title)
            entry = self._data.get(key)
        if (isinstance(entry, dict) and entry.get("schema_version") == 2
                and entry.get("status") in {"ok_found", "ok_empty"}
                and isinstance(entry.get("scholars"), list)
                and (entry["status"] == "ok_found") == bool(entry["scholars"])):
            self._hits += 1
            return dict(entry)
        self._misses += 1
        return None

    async def update(self, paper_title: str, scholars: List[dict], *, status=None, checked_at=None,canonical_paper_id=None):
        """Only explicit successful outcomes enter the semantic cache.

        Old callers remain callable, but an untyped list is not evidence of success.
        """
        if status not in {"ok_found", "ok_empty"}:
            return False
        if not isinstance(scholars, list) or (status == "ok_found") != bool(scholars):
            raise ValueError("Scholar cache status/content mismatch")
        if self._shared is not None:
            if not canonical_paper_id:return False
            from citationclaw.core.document_schema import stable_id
            self._shared.put('L1',stable_id('scholar_investigation',canonical_paper_id,self._analysis_version),
                {'schema_version':2,'status':status,'scholars':scholars,'checked_at':checked_at or datetime.now(timezone.utc).isoformat()},
                schema='scholar_outcome_v2',ttl=7*86400)
            return True
        key = self._make_key(paper_title)
        async with self._lock:
            self._data[key] = {
                "schema_version": 2, "status": status,
                "scholars": scholars,
                "checked_at": checked_at or datetime.now(timezone.utc).isoformat(),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            self._dirty += 1
            if self._dirty >= 5:
                self._save()
                self._dirty = 0
        return True

    async def flush(self):
        """Force write to disk."""
        async with self._lock:
            if self._dirty > 0:
                self._save()
                self._dirty = 0

    def stats(self) -> dict:
        return {
            "total_entries": len(self._data) if self._shared is None else None,
            "hits": self._hits,
            "misses": self._misses,
        }
