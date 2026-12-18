"""离线测试：主 Agent 流程在首轮层级单一时自动触发定向补查。"""
import asyncio
from types import SimpleNamespace

from citationclaw.app.investigation_tools import InvestigationTools
from citationclaw.core import scholar_investigation as scholars


def _tools(tmp_path, profiles):
    tools = InvestigationTools.__new__(InvestigationTools)
    tools.folder = tmp_path / "agent"
    tools.cache = tmp_path / "cache"
    tools.ctx = SimpleNamespace()
    tools.log = lambda *a, **k: None
    tools.records = {"r1": {}}
    tools.rows = {"r1": {}}
    tools.profiles = dict(profiles)
    tools.extra_candidates = {}
    tools.expansion = {"triggered": False, "added_candidates": 0, "added_verified": 0,
                       "tiers_added": []}
    tools.audit = []
    return tools


def _profile(key, name, title):
    return dict(key=key, name=name, verification_status="verified", relations=["r1"],
                reasons=[], honors=[dict(title=title, status="verified", year=None,
                                         reason="ok", evidence=[dict(url="https://x.edu", title="x")])])


def test_expand_diversity_adds_profile_and_candidates(tmp_path, monkeypatch):
    fellow = _profile("k1", "Fellow One", "IEEE Fellow")
    tools = _tools(tmp_path, {"k1": fellow})
    base = dict(fellow, relations=["r1"])
    extra = dict(key="k2", name="Talent Two", relations=["r1"], reasons=[],
                 paper="P", affiliation="Nanjing University")
    talent = _profile("k2", "Talent Two", "国家杰出青年科学基金")
    monkeypatch.setattr(scholars, "select", lambda *a, **k: [base])
    calls = []

    def fake_select_expansion(records, rows, exclude, enabled, limit=12, min_h=20):
        calls.append((set(exclude), enabled, limit, min_h))
        return [extra]

    async def fake_investigate(candidates, ctx, out, cache, focus=None):
        calls.append(("investigate", [c["key"] for c in candidates], focus))
        out.mkdir(parents=True, exist_ok=True)
        (out / "search_evidence.jsonl").write_text("", encoding="utf8")
        return [talent], {"elapsed_seconds": 1.0}

    monkeypatch.setattr(scholars, "select_expansion", fake_select_expansion)
    monkeypatch.setattr(scholars, "investigate", fake_investigate)

    changed = asyncio.run(tools.expand_diversity(force=True))
    assert changed is True
    assert tools.expansion == {"triggered": True, "added_candidates": 1,
                               "added_verified": 1, "tiers_added": ["国家级人才"]}
    assert "k2" in tools.profiles and "k2" in tools.extra_candidates
    assert any(c["key"] == "k2" for c in tools.candidates())
    assert calls[0][0] == {"k1"}
    assert calls[1][0] == "investigate" and calls[1][2]


def test_expand_diversity_waits_until_current_candidates_investigated(tmp_path, monkeypatch):
    fellow = _profile("k1", "Fellow One", "IEEE Fellow")
    tools = _tools(tmp_path, {"k1": fellow})
    base = [dict(fellow, relations=["r1"]), dict(key="k2", name="Pending", relations=["r1"])]
    monkeypatch.setattr(scholars, "select", lambda *a, **k: base)

    def forbid_expansion(*a, **k):
        raise AssertionError("expansion should wait for pending candidates")

    monkeypatch.setattr(scholars, "select_expansion", forbid_expansion)
    assert asyncio.run(tools.expand_diversity()) is False
    assert tools.expansion["triggered"] is False
