import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest
from citationclaw.core.metadata_cache import MetadataCache


@pytest.mark.asyncio
async def test_cache_miss(tmp_path):
    cache = MetadataCache(cache_file=tmp_path / "test_cache.json")
    result = await cache.get(title="nonexistent")
    assert result is None
    assert cache.stats()["misses"] == 1


@pytest.mark.asyncio
async def test_cache_update_and_hit(tmp_path):
    cache = MetadataCache(cache_file=tmp_path / "test_cache.json")
    await cache.update("10.1234", "Test Paper", {"title": "Test", "source": "openalex"})
    await cache.flush()
    result = await cache.get(doi="10.1234")
    assert result is not None
    assert result["title"] == "Test"
    assert "fetched_at" in result
    assert cache.stats()["hits"] == 1


@pytest.mark.asyncio
async def test_cache_persistence(tmp_path):
    cache_file = tmp_path / "test_cache.json"
    cache1 = MetadataCache(cache_file=cache_file)
    await cache1.update("", "persistent paper", {"title": "P", "source": "s2"})
    await cache1.flush()
    # Reload from disk
    cache2 = MetadataCache(cache_file=cache_file)
    result = await cache2.get(title="persistent paper")
    assert result is not None
    assert result["source"] == "s2"


@pytest.mark.asyncio
async def test_cache_key_normalization(tmp_path):
    cache = MetadataCache(cache_file=tmp_path / "test_cache.json")
    await cache.update("", "My Paper Title", {"source": "openalex"})
    result = await cache.get(title="my paper title")
    assert result is not None
