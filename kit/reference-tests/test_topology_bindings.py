"""Structural scope follows possible bindings, including uses without a prior edge."""
from collections import Counter

import pytest

import topology


@pytest.fixture
def project(tmp_path):
    root = tmp_path.resolve() / "example"
    root.mkdir()
    (root / "other.py").write_text("def fetch(): return 1\n", encoding="utf-8")
    (root / "independent.py").write_text("def unrelated(): return 0\n", encoding="utf-8")
    return root, root.parent / "state"


def _facts(result):
    graph = result["snapshot"]
    nodes = {n["id"]: n for n in graph["nodes"]}
    links = Counter(tuple(e.get(k) for k in ("source", "target", "relation", "source_file", "source_location"))
                    for e in graph["edges"])
    return nodes, links


def _calls(result):
    graph = result["snapshot"]
    paths = {n["id"]: n.get("source_file") for n in graph["nodes"]}
    return {(paths[e["source"]], paths[e["target"]]) for e in graph["edges"] if e["relation"] == "calls"}


def test_comment_only_edit_uses_local_scope(project):
    root, state = project
    caller = root / "caller.py"
    caller.write_text("def run(): return 1\n", encoding="utf-8")
    topology.refresh(root, state)
    caller.write_text("def run(): return 1  # new documentation\n", encoding="utf-8")
    after = topology.refresh(root, state)
    assert after["metrics"]["mode"] == "scoped"
    assert max(p["requested"] for p in after["metrics"]["passes"]) == 1
    assert _facts(after) == _facts(topology.refresh(root, state, clean=True))


def test_previous_comment_becomes_a_call_with_the_same_identifier_sequence(project):
    root, state = project
    caller = root / "caller.py"
    original = "def run(): return 1  # fetch()\n"
    caller.write_text(original, encoding="utf-8")
    before = topology.refresh(root, state)
    assert not _calls(before)
    caller.write_text("def run(): return fetch()\n", encoding="utf-8")
    after = topology.refresh(root, state)
    assert _calls(after) == {("caller.py", "other.py")}
    assert _facts(after) == _facts(topology.refresh(root, state, clean=True))
    caller.write_text(original, encoding="utf-8")
    assert _facts(topology.refresh(root, state)) == _facts(before)


def test_ambiguous_use_becomes_unique_and_ambiguous_again(project):
    root, state = project
    (root / "caller.py").write_text("def run(): return fetch()\n", encoding="utf-8")
    shadow = root / "shadow.py"
    original = "def fetch(): return 2\n"
    shadow.write_text(original, encoding="utf-8")
    before = topology.refresh(root, state)
    assert not _calls(before)
    shadow.write_text("def renamed(): return 2\n", encoding="utf-8")
    after = topology.refresh(root, state)
    assert _calls(after) == {("caller.py", "other.py")}
    assert _facts(after) == _facts(topology.refresh(root, state, clean=True))
    shadow.write_text(original, encoding="utf-8")
    assert _facts(topology.refresh(root, state)) == _facts(before)


def test_unowned_provider_symbols_widen_without_reparsing_unrelated_inputs(project):
    root, state = project
    source = root / "Report.java"
    original = "import example.Account;\nclass Report { public Account find() { return new Account(); }}\n"
    source.write_text(original, encoding="utf-8")
    (root / "format.ts").write_text("export function show(){return 1}", encoding="utf-8")
    topology.refresh(root, state)
    source.write_text(original.replace("find()", "lookup()"), encoding="utf-8")
    result = topology.refresh(root, state)
    stats = result["metrics"]
    assert stats["repository_resolution"]
    assert sum(p["parsed"] for p in stats["passes"]) == 1
    assert stats["passes"][-1]["facts_reused"] == 1
    assert _facts(result) == _facts(topology.refresh(root, state, clean=True))


def test_verified_local_edit_never_loads_all_graph_rows(project, monkeypatch):
    root, state = project
    source = root / "caller.py"
    source.write_text("def run(): return 1\n", encoding="utf-8")
    topology.refresh(root, state)
    source.write_text("def run(): return 2\n", encoding="utf-8")

    def stop(*args, **kwargs):
        raise AssertionError("unexpected whole-graph read")

    with monkeypatch.context() as patch:
        patch.setattr(topology.store, "load", stop)
        result = topology.refresh(root, state, materialize=False)
    assert result["metrics"]["delta"]
    assert not result["metrics"]["repository_resolution"]
    assert result["metrics"]["indexed"]
    assert _facts({"snapshot": topology.store.load(state / topology.DB)}) == _facts(
        topology.refresh(root, state, clean=True))
