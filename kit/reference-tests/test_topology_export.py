"""Deferred results must be bound to the last shared graph and the current sources."""
from copy import deepcopy
import json
import os

import pytest

import topology_export as export


def inventory():
    return dict(overall="g", config="c", leaves={"a": ["a","a1"], "b": ["b","b1"]},
                native={"policy": "old", "groups": {"a": "1"}})


def test_accumulate_deferred_changes_against_shared_base():
    base = inventory()
    new = deepcopy(base)
    new["leaves"]["a"][1] = "a2"
    assert export._changes(base, new) == ["a"]
    new["leaves"]["b"][1] = "b2"
    assert export._changes(base, new) == ["a", "b"]


@pytest.mark.parametrize("key", ["overall", "config", "native", "rename", "missing"])
def test_non_leaf_changes_cannot_promote(key):
    base = inventory()
    new = deepcopy(base)
    if key == "rename":
        new["leaves"]["a"][0] = "moved"
    elif key == "missing":
        del new["leaves"]["b"]
    else:
        new[key] = "tamper"
    with pytest.raises(ValueError):
        export._changes(base, new)


@pytest.mark.parametrize("cause", ["valid", "generation", "evidence", "coverage", "hyperedge", "stale"])
def test_only_complete_current_pending_generation_promotes(tmp_path, monkeypatch, cause):
    shared = inventory()
    current = inventory()
    current["leaves"]["a"][1] = "a2"
    evidence = {"graph": current}
    snap = dict(generation="new", files={"gap": {"digest": "unchanged"}},
                meta=dict(evidence=evidence, gaps=["gap"], empty_sources=[], hyperedges=False))
    for mod, key, value in [(export.analysis, "RECORD", dict(generation="new", evidence=evidence)),
                            (export.graph_state, "RECEIPT", shared),
                            (export.graph_state, "PENDING", dict(omitted={"gap": "unchanged"}))]:
        path = tmp_path / key
        path.write_text(json.dumps(value))
        monkeypatch.setattr(mod, key, path)
    monkeypatch.setattr(export, "refresh_in_progress", lambda: True)
    monkeypatch.setattr(export.analysis, "freshness", lambda: dict(state="stale" if cause=="stale" else "fresh"))
    monkeypatch.setattr(export.topology.store, "load", lambda path: snap)
    if cause == "generation":
        snap["generation"] = "old"
    if cause == "coverage":
        snap["files"]["gap"]["digest"] = "changed"
    if cause == "evidence":
        snap["meta"]["evidence"] = {}
    if cause == "hyperedge":
        snap["meta"]["hyperedges"] = True
    if cause == "valid":
        assert export._snapshot() == (snap, ["a"])
    else:
        with pytest.raises(ValueError):
            export._snapshot()


def test_interrupted_enrichment_or_naming_leaves_owned_graph_intact(tmp_path, monkeypatch):
    old = tmp_path / "graphify-out"
    old.mkdir()
    (old / "graph.json").write_text("last complete graph")
    stage = tmp_path / "staged"
    stage.mkdir()
    (stage / "graph.json").write_text("unverified")
    monkeypatch.setattr(export, "ROOT", tmp_path)

    def interrupt(folder, changed):
        assert folder == stage
        assert changed == ["a"]
        assert (old / "graph.json").read_text() == "last complete graph"
        raise RuntimeError("incomplete enrichment")

    monkeypatch.setattr(export, "_finish", interrupt)
    with pytest.raises(RuntimeError, match="incomplete enrichment"):
        export.publish(stage, ["a"], {})
    assert (old / "graph.json").read_text() == "last complete graph"


@pytest.fixture
def staged_graph(tmp_path, monkeypatch):
    old = tmp_path / "graphify-out"
    old.mkdir()
    (old / "graph.json").write_text("{}")
    stage = tmp_path / "staged"
    stage.mkdir()
    (stage / "graph.json").write_text('{"new":true}')
    monkeypatch.setattr(export, "ROOT", tmp_path)
    monkeypatch.setattr(export, "_finish", lambda *args: None)
    monkeypatch.setattr(export, "code_targets", lambda: [])
    monkeypatch.setattr(export.topology, "inventory", lambda *args: {})
    monkeypatch.setattr(export.analysis, "freshness", lambda: dict(state="fresh"))
    monkeypatch.setattr("graphify.export.backup_if_protected", lambda *args: None)
    return old, stage


@pytest.mark.parametrize("digest", ["same", "changed"])
def test_publication_rechecks_content_after_an_editor_replaces_a_file(staged_graph, monkeypatch, digest):
    old, stage = staged_graph
    files = {"a": dict(stamp="previous inode", digest="same")}
    current = {"a": dict(stamp="new inode", digest=digest)}
    monkeypatch.setattr(export.topology, "inventory", lambda *args: current)
    if digest == "changed":
        with pytest.raises(ValueError, match="inputs moved"):
            export.publish(stage, [], files)
        assert export.load_json(old / "graph.json") == {}
    else:
        export.publish(stage, [], files)
        assert export.load_json(old / "graph.json") == {"new": True}


def test_manifest_preserves_provider_hashes_across_path_conventions(tmp_path):
    rows = {r"pkg\first": {"ast_hash": "first"}, "pkg/other": {"ast_hash": "second"}}
    (tmp_path / "manifest.json").write_text(json.dumps(rows))
    assert export.graph_state.manifest(tmp_path) == {
        "pkg/first": {"ast_hash": "first"}, "pkg/other": {"ast_hash": "second"}}


def test_locked_graph_restores_previous_manifest_and_labels_before_retry(staged_graph, monkeypatch):
    out, stage = staged_graph
    old = {"graph.json": b"{}", "manifest.json": b"old hashes",
           ".graphify_labels.json": b"old labels", ".graphify_labels.json.sig": b"old signatures"}
    for name, content in old.items():
        (out / name).write_bytes(content)
        if name != "graph.json":
            (stage / name).write_bytes(content.replace(b"old", b"new"))
    (stage / "GRAPH_REPORT.md").write_bytes(b"new report")
    replace = os.replace

    def locked(src, dest):
        if dest == out / "graph.json":
            assert (out / "manifest.json").read_bytes() == b"new hashes"
            raise OSError("graph locked")
        return replace(src, dest)

    with monkeypatch.context() as m:
        m.setattr(os, "replace", locked)
        with pytest.raises(OSError, match="graph locked"):
            export.publish(stage, [], {})
    assert {p.name: p.read_bytes() for p in out.iterdir()} == old
    export.publish(stage, [], {})
    assert {p.name: p.read_bytes() for p in out.iterdir()} == {p.name: p.read_bytes() for p in stage.iterdir()}


def test_generated_import_endpoints_do_not_reenter_entity_matching():
    from graphify.build import build

    caller = dict(id="caller", label="Caller", file_type="code", source_file="unit.src",
                  source_location="L1", _origin="ast")
    imports = [dict(source="caller", target=target, relation="imports", source_file="unit.src",
                    _origin="ast", confidence="EXTRACTED")
               for target in ("dependency_imports_team_a", "dependency_imports_team_b")]
    original = build([dict(nodes=[caller], edges=deepcopy(imports))])
    nodes = [dict(id=key, **row) for key, row in original.nodes(data=True)]
    result = export._provider_graph(deepcopy(nodes), deepcopy(imports))
    assert len(result.nodes) == 3
    assert dict(result.nodes) == dict(original.nodes)
    assert set(result.edges) == set(original.edges)
    with pytest.raises(ValueError, match="external endpoints"):
        export._provider_graph(nodes, imports[:1])
