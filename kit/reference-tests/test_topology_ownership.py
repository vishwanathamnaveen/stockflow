"""Unchanged sources can gain or lose graph identities when another file changes."""
from collections import Counter
import json

import pytest

import topology


def _facts(snapshot):
    def rows(kind):
        return Counter(json.dumps(row, sort_keys=True) for row in snapshot[kind])
    return set(snapshot["files"]), rows("nodes"), rows("edges"), set(snapshot["meta"]["gaps"])


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "sample"
    state = root.parent / "state"
    unrelated = root / "unrelated"
    unrelated.mkdir(parents=True)
    for i in range(12):
        (unrelated / f"unit_{i}.py").write_text(f"def local_{i}(): return {i}\n", encoding="utf-8")

    def write(name, source):
        path = root / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(source, encoding="utf-8")
        return path

    def check(*, initial=False):
        requested = set()
        extract = topology._extract

        def record(root, cache, names, *args, **kwargs):
            requested.update(names)
            return extract(root, cache, names, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(topology, "_extract", record)
            result = topology.refresh(root, state)
        graph = result["snapshot"]
        assert _facts(graph) == _facts(topology.refresh(root, state, clean=True)["snapshot"])
        if not initial:
            stats = result["metrics"]
            assert stats["mode"] == "scoped" and stats["delta"], stats
            assert not stats["repository_resolution"]
            assert all(not name.startswith("unrelated/") for name in requested)
        return graph

    return write, check


@pytest.mark.parametrize("suffix,method", [
    pytest.param("java", "public Horizon finish() { return null; }", id="java"),
    pytest.param("swift", "func finish() -> Horizon { fatalError() }", id="swift"),
])
@pytest.mark.parametrize("create", [False, True], ids=["edit", "add"])
def test_shared_reference_changes_the_unchanged_file_identity(project, suffix, method, create):
    write, check = project
    write(f"Report.{suffix}", f"class Report {{ {method} }}\n")
    if not create:
        write(f"Ledger.{suffix}", "class Ledger {}\n")

    def anonymous(graph):
        return {n["id"] for n in graph["nodes"]
                if not n.get("source_file") and n["label"] == "Horizon"}

    base = check(initial=True)
    assert len(anonymous(base)) == 1
    for _ in range(2):
        peer = write(f"Ledger.{suffix}", f"class Ledger {{ {method} }}\n")
        changed = check()
        # The provider qualifies both copies when a second file owns the
        # same placeholder. The unchanged file's previous ID disappears.
        assert len(anonymous(changed)) == 2
        assert anonymous(base).isdisjoint(anonymous(changed))
        if create:
            peer.unlink()
        else:
            peer.write_text("class Ledger {}\n", encoding="utf-8")
        assert _facts(check()) == _facts(base)


def test_import_promotion_preserves_shared_placeholder_and_internal_target(project):
    write, check = project
    client = "client/Station.java"
    service = "service/Pricer.java"
    model = "model/Region.java"
    write(client, "package client;\nimport service.Pricer;\nimport vendor.Currency;\n"
                  "public class Station { public Pricer checkout(Currency input) { return null; } }\n")
    write(model, "package model;\npublic class Region { public int rate() { return 4; } }\n")

    def imports(graph):
        owners = {n["id"]: n.get("source_file") or n["label"] for n in graph["nodes"]}
        return {(e["source_file"], owners[e["target"]])
                for e in graph["edges"] if e["relation"] == "imports"}

    base = check(initial=True)
    assert imports(base) == {(client, "service.Pricer"), (client, "vendor.Currency")}
    for _ in range(2):
        added = write(service, "package service;\nimport model.Region;\nimport vendor.Currency;\n"
                      "public class Pricer { public Currency quote(Region input) { return null; } }\n")
        graph = check()
        assert imports(graph) == {(client, service), (client, "vendor.Currency"),
                                  (service, model), (service, "vendor.Currency")}
        added.unlink()
        assert _facts(check()) == _facts(base)


def test_unrelated_basename_keeps_qualified_label(project):
    write, check = project
    left = write("left/Report.java", "class Report { Unknown run() { return null; } }\n")
    write("right/Report.java", "class Report { }\n")
    start = check(initial=True)
    text = left.read_text(encoding="utf-8")
    left.write_text(text.replace("run()", "execute()"), encoding="utf-8")
    check()
    left.write_text(text, encoding="utf-8")
    assert _facts(check()) == _facts(start)


def test_raw_winner_identity_survives_provider_rename():
    from topology_ownership import Capture, CONTRIBUTOR, STUB, SURVIVOR
    capture = Capture()
    a = dict(id="original", origin_file="one")
    b = dict(id="original", origin_file="two")
    capture.observe("one", dict(nodes=[a]))
    capture.observe("two", dict(nodes=[b]))
    a["id"] = "canonical"
    capture.finish(dict(nodes=[a], edges=[]), None)
    assert capture.terms(STUB, {"one", "two"}) == {"original": {"one", "two"}}
    assert capture.terms(SURVIVOR, {"one", "two"}) == {"original": {"one"}}
    assert capture.terms(CONTRIBUTOR, {"one", "two"}) == {"canonical": {"one"}}


def test_basename_collision_relabels_the_untouched_holder(project):
    write, check = project
    text = "class Sample { Horizon get() { return null; } }\n"
    write("before/Sample.java", text)
    base = check(initial=True)
    second = write("after/Sample.java", text)
    check()
    second.unlink()
    assert _facts(check()) == _facts(base)


def test_unrelated_placeholder_does_not_hide_reverse_call(tmp_path):
    root = tmp_path.resolve() / "example"
    root.mkdir()
    state = root.parent / "state"
    a = root / "a.py"
    a.write_text("def first(): return second()\n", encoding="utf-8")
    (root / "b.py").write_text("def second(): return first()\n", encoding="utf-8")
    other = root / "Other.swift"
    other.write_text("class Other { func finish() -> Horizon { fatalError() } }\n", encoding="utf-8")
    (root / "c.py").write_text("def spare(): return 1\n", encoding="utf-8")
    topology.refresh(root, state)
    a.write_text("def first(): return 1\n", encoding="utf-8")
    other.write_text(other.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert _facts(topology.refresh(root, state)["snapshot"]) == _facts(
        topology.refresh(root, state, clean=True)["snapshot"])
