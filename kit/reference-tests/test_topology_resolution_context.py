"""Resolve a changed caller and a changed definition alongside a reused competitor."""
from collections import Counter

import pytest

import topology


@pytest.mark.parametrize("fresh,retained,expected", [
    ("pkg/edited.py", "pkg/stable.py", None),
    ("other/edited.py", "pkg/stable.py", "pkg/stable.py"),
    ("pkg/edited.py", "other/stable.py", "pkg/edited.py"),
])
def test_mixed_batch_proximity_matches_clean(tmp_path, fresh, retained, expected):
    root = tmp_path.resolve() / "checkout"
    state = root.parent / "state"
    (root / "pkg").mkdir(parents=True)
    (root / "other").mkdir()
    caller = root / "pkg/caller.py"
    caller.write_text("def start(): return 0\n", encoding="utf-8")
    (root / fresh).write_text("def helper(): return 1\n", encoding="utf-8")
    (root / retained).write_text("def helper(): return 2\n", encoding="utf-8")
    (root / "other/independent.py").write_text("def unrelated(): return 0\n", encoding="utf-8")
    topology.refresh(root, state)

    caller.write_text("def start(): return helper()\n", encoding="utf-8")
    (root / fresh).write_text("def helper(): return 3\n", encoding="utf-8")
    result = topology.refresh(root, state)
    assert result["metrics"]["mode"] == "scoped"
    assert all(p["requested"] == 2 for p in result["metrics"]["passes"])
    assert sum(p["parsed"] for p in result["metrics"]["passes"]) == 2
    graph = result["snapshot"]
    sources = {node["id"]: node["source_file"] for node in graph["nodes"]}
    calls = [sources[edge["target"]] for edge in graph["edges"] if edge["relation"] == "calls"]
    assert calls == ([expected] if expected else [])

    clean = topology.refresh(root, state, clean=True)["snapshot"]
    for group in ("nodes", "edges"):
        assert Counter(map(topology.store._json, graph[group])) == Counter(map(topology.store._json, clean[group]))


def test_provider_attributes_and_direction_survive_storage(tmp_path, monkeypatch):
    from graphify import build

    root = tmp_path.resolve() / "project"
    root.mkdir()
    state = root.parent / "store"
    (root / "module.py").write_text("def action(): return 1\n", encoding="utf-8")
    build_graph = build.build_from_json
    expected = {}

    def provider_graph(*args, **kwargs):
        graph = build_graph(*args, **kwargs)
        key, node = next(iter(graph.nodes(data=True)))
        node.update(type="file", properties={"feature": True})
        a, b, edge = next(iter(graph.edges(data=True)))
        edge.update(_src=b, _tgt=a, weight=0.5, confidence_score=0.875)
        expected.update(key=key, source=b, target=a)
        return graph

    monkeypatch.setattr(build, "build_from_json", provider_graph)
    topology.refresh(root, state)
    snapshot = topology.store.load(state / topology.DB)
    assert snapshot["meta"]["empty_sources"] == []
    assert snapshot["meta"]["hyperedges"] is False
    node = next(n for n in snapshot["nodes"] if n["id"] == expected["key"])
    assert node["type"] == "file" and node["properties"] == {"feature": True}
    edge, = snapshot["edges"]
    assert (edge["source"], edge["target"]) == (expected["source"], expected["target"])
    assert edge["weight"] == 0.5 and edge["confidence_score"] == 0.875
    assert "_src" not in edge and "_tgt" not in edge


@pytest.mark.parametrize("indexed", [False, True])
@pytest.mark.parametrize("competitor,refresh_definition,expected", [
    (True, True, "widget"),
    (True, False, "widget"),
    (False, False, "left_widget"),
])
def test_import_alias_uses_retained_candidates_without_publishing_context(
        tmp_path, monkeypatch, competitor, refresh_definition, expected, indexed):
    from graphify import extract

    paths = {"main/consumer.src", "left/widget.src", "other/unrelated.src"}
    if competitor:
        paths.add("right/widget.src")
    selected = {"main/consumer.src"}
    if refresh_definition:
        selected.add("left/widget.src")

    # Supply raw file facts only. Graphify resolves aliases and generates
    # external nodes in both builds, including the prior stored placeholder.
    def raw(inputs, **kwargs):
        rows = [dict(id=f"{p.parent.name}_{p.stem}", label=p.name, file_type="code",
                     source_file=p.relative_to(tmp_path).as_posix(), source_location="L1",
                     _origin="ast") for p in inputs]
        edge = dict(source="main_consumer", target="widget", relation="imports",
                    source_file="main/consumer.src", source_location="L2",
                    confidence="EXTRACTED", _origin="ast")
        return dict(nodes=rows, edges=[edge])

    monkeypatch.setattr(extract, "extract", raw)
    args = (tmp_path, tmp_path / "cache")
    prior, full_edges, _ = topology._extract(*args, paths, paths, {"passes": []})
    assert full_edges[0]["target"] == expected
    index = None
    if indexed:
        files = {}
        for name in paths:
            path = tmp_path / name
            path.parent.mkdir(exist_ok=True)
            path.write_text("source")
            files[name] = dict(code=True, digest=topology.digest(path))
        assert topology.refs.publish(*args, "previous", files, prior)
        index = topology.refs.load(args[1], "previous")
        assert index.alias_paths({"widget"}) == {p for p in paths if p.endswith("/widget.src")}
    nodes, edges, gaps = topology._extract(*args, selected, selected, {"passes": []},
                                          before=dict(nodes=prior, edges=full_edges), index=index)
    assert not gaps
    assert edges == full_edges
    assert {n["id"] for n in nodes} == {n["id"] for n in prior
                                        if n["source_file"] in selected or n["id"] == expected}
