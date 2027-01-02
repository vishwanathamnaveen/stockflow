"""Deferred results must be bound to the last shared graph and the current sources."""
from copy import deepcopy
import json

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
