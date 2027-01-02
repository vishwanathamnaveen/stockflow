"""Capture source ownership at the per-file boundary, before graph resolution."""
from collections import Counter
import hashlib

import graphify.extract as provider
import pytest

import topology_cache


@pytest.fixture
def project(tmp_path):
    root = tmp_path.resolve() / "app"
    state = root.parent / "state"
    state.mkdir()
    (root / "nested").mkdir(parents=True)
    sources = {
        "nested/first.py": "def first(): return 1",
        "nested/second.py": "def second(): return 2",
        "extra.ts": "export function item(){return 3}",
        "empty.no_parser_here": "",
    }
    for name, content in sources.items():
        (root / name).write_text(content, encoding="utf-8")
    files = {name: dict(digest=hashlib.sha256((root / name).read_bytes()).hexdigest())
             for name in sources}

    def prepare(observe, forced=()):
        wrapped, stats = topology_cache.wrap(provider.extract, root, state, files, {},
                                             set(forced), observe=observe)

        def run(names=sources):
            return wrapped([root / name for name in names], root=root, cache_root=state,
                           parallel=False, refresh_paths=[root / name for name in forced])

        return run, stats
    return prepare, sources, state


def test_mixed_capture_precedes_resolution(project, monkeypatch):
    prepare, sources, _ = project
    warm, _ = prepare(None)
    expected = warm()
    events = []
    observed = {}
    resolve = provider._disambiguate_colliding_node_ids
    parse = provider._safe_extract_with_xaml_root
    parsed = []

    def on_resolve(*args, **kwargs):
        events.append("resolve")
        return resolve(*args, **kwargs)

    def on_parse(extractor, path, anchor):
        parsed.append(path.name)
        return parse(extractor, path, anchor)

    def observe(name, row):
        events.append(name)
        observed[name] = len(row["nodes"])

    monkeypatch.setattr(provider, "_disambiguate_colliding_node_ids", on_resolve)
    monkeypatch.setattr(provider, "_safe_extract_with_xaml_root", on_parse)
    run, stats = prepare(observe, ["nested/second.py"])
    result = run()
    assert result["nodes"] == expected["nodes"] and result["edges"] == expected["edges"]
    assert events[-1] == "resolve" and Counter(events[:-1]) == Counter(sources.keys())
    assert parsed == ["second.py"] and stats["facts_reused"] == 1
    assert {name for name, count in observed.items() if not count} == {"empty.no_parser_here"}
    # An all-native pass has no sequential phase. Reusing the wrapper must
    # not suppress observations that belonged to the last invocation.
    events.clear()
    run(["nested/first.py"])
    assert events == ["nested/first.py", "resolve"]


def test_capture_keeps_negative_cache_and_handles_broken_cache(project, monkeypatch):
    prepare, _, state = project
    rows = []

    def missing(*args):
        return dict(nodes=[], edges=[], error="kit_capture_missing not installed")

    monkeypatch.setattr(provider, "_safe_extract_with_xaml_root", missing)
    run, stats = prepare(lambda name, row: rows.append((name, row["error"])))
    run(["extra.ts"])
    run(["extra.ts"])
    assert stats["failures_reused"] == 1
    (state / topology_cache.DB).write_bytes(b"broken")
    run(["extra.ts"])
    assert stats["cache_fallback"]
    assert rows == [("extra.ts", "kit_capture_missing not installed")] * 3


def test_observer_error_does_not_retry_or_install_global_hooks(project):
    prepare, _, _ = project
    seen = []
    hooks = (provider._get_extractor, provider.load_cached, provider._extract_sequential)

    def fail(name, row):
        seen.append(name)
        raise ValueError("observer failed")

    run, _ = prepare(fail)
    with pytest.raises(ValueError, match="observer failed"):
        run(["extra.ts"])
    assert seen == ["extra.ts"]
    assert hooks == (provider._get_extractor, provider.load_cached, provider._extract_sequential)


def test_incompatible_provider_cannot_claim_ownership(project, monkeypatch):
    prepare, _, _ = project
    monkeypatch.setattr(provider, "load_cached", None)
    _, stats = prepare(lambda *_: pytest.fail("incomplete capture"))
    assert stats["cache_fallback"] == "unsupported provider"
