"""
持久化引用描述缓存。

跨多次运行复用已搜索的 Citing_Description，避免对同一篇论文重复调用 LLM。

缓存文件：data/cache/citing_description_cache.json
缓存 key：citing_paper_link（无则用 citing_paper_title 小写）+ "||" + citing_paper（目标论文标题小写）
正文定位、初判提示词和核验结果分别检查版本。初判过期时可复用已定位原文。
"""
import json
import asyncio
import logging
import os
import tempfile
from pathlib import Path
from datetime import datetime
from typing import Optional

from citationclaw.app.config_manager import DATA_DIR

logger = logging.getLogger(__name__)

DEFAULT_CACHE_FILE = DATA_DIR / "cache" / "citing_description_cache.json"

# Sentinel values that should NOT be persisted in the cache
_NONE_SENTINELS = {"NONE"}


class CitingDescriptionCache:
    """跨运行持久化引用描述缓存。"""

    WRITE_EVERY = 10  # 每攒满 N 条更新才写盘，崩溃最多丢失 N-1 条

    def __init__(self, cache_file: Path = DEFAULT_CACHE_FILE):
        self.cache_file = cache_file
        self._data: dict = {}
        self._lock = None  # created lazily for Python 3.12+ compatibility
        self._hits = 0
        self._misses = 0
        self._updates = 0
        self._pending = 0     # 距上次写盘后的待写条数
        self._load()

    def _get_lock(self):
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    # ─── 内部 ────────────────────────────────────────────────────────────────

    def _load(self):
        """从磁盘加载缓存（同步，在初始化时调用一次）。"""
        if self.cache_file.exists():
            try:
                text = self.cache_file.read_text(encoding="utf-8")
                self._data = json.loads(text)
            except Exception as e:
                logger.warning("Failed to load citing description cache from %s: %s", self.cache_file, e)
                self._data = {}
        else:
            self._data = {}

    async def _save(self):
        """将内存数据写入磁盘（调用方须已持有 _lock）。使用原子写入。"""
        self.cache_file.parent.mkdir(parents=True, exist_ok=True)
        data_snapshot = self._data.copy()

        def _write():
            tmp_fd, tmp_path = tempfile.mkstemp(dir=str(self.cache_file.parent), suffix='.tmp')
            try:
                with os.fdopen(tmp_fd, 'w', encoding='utf-8') as f:
                    json.dump(data_snapshot, f, ensure_ascii=False, indent=2)
                os.replace(tmp_path, str(self.cache_file))
            except BaseException:
                os.unlink(tmp_path)
                raise

        await asyncio.to_thread(_write)

    # ─── 公共 API ─────────────────────────────────────────────────────────────

    @staticmethod
    def make_key(
        paper_link: str, paper_title: str, citing_paper: str,
        target_id: str = "", paper_id: str = "",
    ) -> str:
        """
        生成稳定的缓存键。

        格式：<citing_paper_id>||<target_paper_title_lower>
        citing_paper_id 优先使用论文链接，无链接时用标题小写。
        """
        if target_id and paper_id:
            return f"v2:{target_id}::{paper_id}"
        citing_id = (paper_link or "").strip()
        if not citing_id:
            citing_id = (paper_title or "").strip().lower()
        target = (citing_paper or "").strip().lower()
        return f"{citing_id}||{target}"

    def get(
        self, paper_link: str, paper_title: str, citing_paper: str,
        target_id: str = "", paper_id: str = "",
        *, required_source: Optional[str] = None,
    ) -> Optional[str]:
        """
        查询缓存。

        Returns:
            命中时返回 Citing_Description 字符串，未命中返回 None。
        """
        key = self.make_key(paper_link, paper_title, citing_paper, target_id, paper_id)
        entry = self._data.get(key)
        if entry is not None and (required_source is None or entry.get("source") == required_source):
            self._hits += 1
            return entry.get("Citing_Description")
        else:
            self._misses += 1
            return None

    async def update(
        self,
        paper_link: str,
        paper_title: str,
        citing_paper: str,
        description: str,
        source: Optional[str] = None,
        target_id: str = "",
        paper_id: str = "",
        evidence: Optional[list] = None,
        paragraphs: Optional[list] = None,
        classification_version: Optional[str] = None,
    ):
        """将新搜索到的引用描述写入缓存。Skips 'NONE' sentinel values.

        Args:
            source: Optional tag indicating how the description was obtained
                    (e.g. "pdf", "llm", "cache"). Stored alongside the entry.
        """
        if description in _NONE_SENTINELS:
            return
        key = self.make_key(paper_link, paper_title, citing_paper, target_id, paper_id)
        async with self._get_lock():
            entry = {
                "paper_title": paper_title,
                "citing_paper": citing_paper,
                "Citing_Description": description,
                "cached_at": datetime.now().isoformat(),
            }
            if source is not None:
                entry["source"] = source
            if classification_version is not None:
                entry["classification_version"] = classification_version
            if evidence is not None:
                entry["evidence"] = evidence
            if paragraphs is not None:
                entry["paragraphs"] = paragraphs
            self._data[key] = entry
            self._updates += 1
            self._pending += 1
            if self._pending >= self.WRITE_EVERY:
                await self._save()
                self._pending = 0

    def get_classification_version(
        self, paper_link: str, paper_title: str, citing_paper: str,
        target_id: str = "", paper_id: str = "",
    ) -> Optional[str]:
        key = self.make_key(paper_link, paper_title, citing_paper, target_id, paper_id)
        return self._data.get(key, {}).get("classification_version")

    def get_evidence(
        self, paper_link: str, paper_title: str, citing_paper: str,
        target_id: str = "", paper_id: str = "",
    ) -> Optional[list]:
        entry = self._data.get(
            self.make_key(paper_link, paper_title, citing_paper, target_id, paper_id), {}
        )
        return entry.get("evidence")

    def get_paragraphs(
        self, paper_link: str, paper_title: str, citing_paper: str,
        target_id: str = "", paper_id: str = "",
    ) -> Optional[list]:
        return self._data.get(
            self.make_key(paper_link, paper_title, citing_paper, target_id, paper_id), {}
        ).get("paragraphs")

    async def flush(self):
        """强制写盘（Phase 结束时调用，确保最后不足 WRITE_EVERY 条的数据也落盘）。"""
        async with self._get_lock():
            if self._pending > 0:
                await self._save()
                self._pending = 0

    def has_description(self, paper_link: str, paper_title: str, citing_paper: str) -> bool:
        """判断缓存中是否已有指定条目。"""
        key = self.make_key(paper_link, paper_title, citing_paper)
        entry = self._data.get(key)
        return bool(entry and entry.get("Citing_Description") is not None)

    def stats(self) -> dict:
        """返回本次运行的缓存统计信息。"""
        return {
            "total_entries": len(self._data),
            "hits": self._hits,
            "misses": self._misses,
            "updates": self._updates,
        }
