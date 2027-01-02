"""Exercise the real provider's per-file boundary and final resolution."""
from contextlib import closing
import hashlib
import sqlite3

import graphify.extract as provider
import pytest

import topology_cache as cache


@pytest.fixture
def sample(tmp_path, monkeypatch):
    root, state = tmp_path.resolve() / "app", tmp_path.resolve() / "state"
    root.mkdir()
    state.mkdir()
    (root / "a.ts").write_text('import { b } from "./b"; export function a(){return b()}')
    (root / "b.ts").write_text('export function b(){return 1}')
    (root / "c.py").write_text('def other(): return 3')
    parsed = []
    original = provider._safe_extract_with_xaml_root

    def record(extractor, path, anchor):
        parsed.append(path.name)
        return original(extractor, path, anchor)

    monkeypatch.setattr(provider, "_safe_extract_with_xaml_root", record)

    def run(*forced, version=1, policy="stable"):
        parsed.clear()
        paths = sorted(root.iterdir())
        files = {p.name: dict(digest=hashlib.sha256(p.read_bytes()).hexdigest()) for p in paths}
        files["config"] = dict(resolution=True, digest=policy)
        wrapped, stats = cache.wrap(provider.extract, root, state, files, {"provider": version}, set(forced))
        result = wrapped(paths, root=root, cache_root=state, parallel=False,
                         refresh_paths=[root / name for name in forced])
        return stats, result

    return run, parsed, root, state


def test_only_skipped_results_are_retained(sample):
    run, parsed, _, state = sample
    phase = provider._extract_sequential
    _, first = run()
    assert parsed == ["a.ts", "b.ts", "c.py"]
    stats, second = run()
    assert parsed == [] and stats["facts_reused"] == 2
    assert first["nodes"] == second["nodes"] and first["edges"] == second["edges"]
    with closing(sqlite3.connect(state / cache.DB)) as db:
        assert {row[0] for row in db.execute("SELECT name FROM facts")} == {"a.ts", "b.ts"}
    counts = {"parsed": 2, "reused": 1}
    cache.adjust(counts, stats)
    assert (counts["provider_queued"], counts["parsed"], counts["reused"]) == (2, 0, 3)
    run("a.ts")
    assert parsed == ["a.ts"] and provider._extract_sequential is phase


def test_dependency_content_and_configuration_are_bound(sample):
    run, parsed, root, _ = sample
    run()
    (root / "b.ts").write_text("export function c(){ return 1 }")
    run()
    assert parsed == ["a.ts", "b.ts"]
    run(version=2)
    assert parsed == ["a.ts", "b.ts"]
    run(version=2, policy="new")
    assert parsed == ["a.ts", "b.ts"]
    (root / "b.ts").unlink()
    run(version=2, policy="new")
    assert parsed == ["a.ts"]


def test_only_missing_dependency_failures_are_cached(sample, monkeypatch):
    run, _, root, _ = sample
    original = provider._safe_extract_with_xaml_root
    calls = []

    def fail(extractor, path, anchor):
        if path.name == "a.ts":
            calls.append(path.name)
            return dict(error="kit_absent_demo_grammar not installed", nodes=[], edges=[])
        return original(extractor, path, anchor)

    monkeypatch.setattr(provider, "_safe_extract_with_xaml_root", fail)
    run()
    stats, result = run()
    assert stats["failures_reused"] == 1 and calls == ["a.ts"]
    assert result["failed_sources"] == [str(root / "a.ts")]
    run(version=2)
    assert len(calls) == 2
    (root / "a.ts").write_text("export function next() {}")
    run(version=2)
    assert len(calls) == 3
    monkeypatch.setattr(provider, "_safe_extract_with_xaml_root", original)
    # Simulate a previously missing parser becoming importable.
    import sys
    from types import SimpleNamespace
    monkeypatch.setitem(sys.modules, "kit_absent_demo_grammar", SimpleNamespace(__spec__=object()))
    stats, result = run(version=2)
    assert stats["failures_reused"] == 0 and not result.get("failed_sources")


@pytest.mark.parametrize("message", ["read temporarily unavailable", "extra failed to load"])
def test_transient_errors_retry(sample, monkeypatch, message):
    run, _, _, _ = sample
    calls = []

    def fail(extractor, path, anchor):
        calls.append(path.name)
        return dict(error=message, nodes=[], edges=[])

    monkeypatch.setattr(provider, "_safe_extract_with_xaml_root", fail)
    run()
    stats, _ = run()
    assert stats["failures_reused"] == 0 and calls.count("a.ts") == 2


def test_invalid_record_and_unreadable_sidecar_fall_back(sample):
    run, parsed, _, state = sample
    run()
    with closing(sqlite3.connect(state / cache.DB)) as db, db:
        db.execute("UPDATE facts SET data = ? WHERE name='b.ts'", (b'{"nodes":[],"edges":[]}',))
    run()
    assert parsed == ["b.ts"]
    (state / cache.DB).write_bytes(b"incomplete")
    stats, _ = run()
    assert stats["cache_fallback"] and parsed == ["a.ts", "b.ts"]


def test_unknown_adapter_falls_back():
    def unsupported():
        pass
    same, stats = cache.wrap(unsupported, None, None, None, None, None)
    assert same is unsupported and stats["cache_fallback"]


def test_tuples_and_untracked_asset_receipts(tmp_path):
    root = tmp_path.resolve()
    target = root / "dependency.data"
    target.write_text("first")
    row = dict(nodes=[{"span": (1, 3)}], edges=[dict(target_file=str(target))])
    policy = (str(root), "settings")
    files = {"unit": {"digest": "source"}}
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE facts(name TEXT PRIMARY KEY, data BLOB, stamp BLOB)")
        cache._save(db, "unit", policy, files, row)
        assert cache._read(db, "unit", policy, files, None) == row
        target.write_text("other")
        assert cache._read(db, "unit", policy, files, None) is None


def test_parser_exception_does_not_leak_hooks_or_retry(sample, monkeypatch):
    run, _, _, _ = sample
    phase, save = provider._extract_sequential, provider.save_cached
    calls = []

    def fail(*args):
        calls.append(1)
        raise ValueError("provider failed")

    monkeypatch.setattr(provider, "_safe_extract_with_xaml_root", fail)
    with pytest.raises(ValueError, match="provider failed"):
        run()
    assert calls == [1]
    assert (provider._extract_sequential, provider.save_cached) == (phase, save)
