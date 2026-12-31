"""Incremental vs clean publication, interrupted windows, and pinned CI restores."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import zipfile

import numpy as np
import pytest

import index_baseline as baseline
import semantic_index as si
from embedding_batches import Batches

for parent in Path(__file__).resolve().parents:
    if (parent / "scripts/graphify_all.py").is_file():
        sys.path.insert(0, str(parent / "scripts"))
        break
import graphify_all as graphs


class Encoder:
    max_seq_length = 100
    tokenizer = SimpleNamespace(encode=lambda value, **kw: value.split())

    def __init__(self, stop_at=None):
        self.stop_at = stop_at
        self.ran = []

    def encode(self, windows, **kwargs):
        if self.stop_at is not None and len(self.ran) >= self.stop_at:
            raise InterruptedError()
        self.ran += windows
        data = np.array([[1, len(w), sum(w.encode()) % 29] for w in windows], dtype="float32")
        return data / np.linalg.norm(data, axis=1, keepdims=True)


@pytest.mark.parametrize("change,expected", [("same", 2), ("corrupt", 0), ("loader", 0), ("full", 0)])
def test_resume_batches_reject_damaged_or_foreign_state(tmp_path, change, expected):
    rows = ["one", "two", "three", "one", "four"]
    first = Batches(tmp_path, ["loader", "model"], 2, resume=True)
    with pytest.raises(InterruptedError):
        si.encode_texts(Encoder(stop_at=2), rows, batches=first)
    if change == "corrupt":
        next(first.folder.glob("*.batch")).write_bytes(b"bad")
    profile = ["other" if change == "loader" else "loader", "model"]
    batches = Batches(tmp_path, profile, 2, resume=change != "full")
    output, count = si.encode_texts(Encoder(), rows, batches=batches)
    clean, _ = si.encode_texts(Encoder(), rows)
    assert np.array_equal(clean, output)
    assert (count, batches.resumed, batches.encoded, batches.duplicates) == (5, expected, 4 - expected, 1)
    batches.clear()
    assert not list(first.folder.glob("*.batch"))


@pytest.fixture
def synthetic(tmp_path, monkeypatch, faiss_runtime):
    root = tmp_path
    graphs = root / "graphs"
    graphs.mkdir()
    sg = graphs / "service-graph.json"
    api = dict(id="A:GET /", service="A", method="GET", path="/", summary="records", operation_id="list")
    sg.write_text(json.dumps(dict(apis=[api], topics={}, edges=[])))
    for name in ("A", "B"):
        directory = root / name / "graphify-out"
        directory.mkdir(parents=True)
        (directory / "graph.json").write_text(json.dumps(dict(nodes=[
            dict(id=name, source_file="unit", qualname="do", start_line=1, embedding_text=name + " body")])))
    (root / "README.md").write_text("# Fixture\n" + "Standalone description " * 6)
    def files(name):
        return sorted((root / name).glob("*.properties"))
    for key, value in {
        "ROOT": root, "GRAPHS": graphs, "INDEX_DIR": graphs / "semantic",
        "rel": lambda p: p.relative_to(root).as_posix(),
        "registry": lambda: {"A": {}, "B": {}}, "code_targets": lambda: ["A", "B"],
        "source_hashes": lambda p: {f.name: f.read_text() for f in p.glob("*.unit")},
        "service_prefix": lambda name: name + "/", "service_dir": lambda name: root / name,
        "business_rule_files": lambda: [], "business_rules": lambda: [], "doc_paths": lambda: [],
        "config_files": files, "config_readers": lambda *a: [], "knowledge_excluded": lambda p: False,
        "is_business_rule_file": lambda p: False, "settings": lambda: dict(model="fixture", checkpoint_windows=2),
        "brownfield_config": dict, "build_config_hash": lambda: "cfg", "head_commit": lambda: "",
        "symbol_index": lambda name: SimpleNamespace(product_symbols=lambda: []),
        "source_state": dict, "encoder_profile": lambda name: dict(loader="1"), "model": lambda name: Encoder()
    }.items():
        monkeypatch.setattr(si, key, value)
    yield root
    si._loaded.cache_clear()


def test_selective_rebuild_and_cross_service_parity(synthetic):
    root = synthetic
    first = si.build()
    assert first["groups_regenerated"] > 0 and si.build()["groups_regenerated"] == 0
    p = root / "A/graphify-out/graph.json"
    graph = json.loads(p.read_text())
    node = graph["nodes"][0]
    node["source_file"] = "renamed"
    node["start_line"] = 17
    p.write_text(json.dumps(graph))
    assert si.freshness()["metadata_changed"] == 1
    moved = si.build()
    assert (moved["groups_regenerated"], moved["embedded_now"]) == (1, 0)
    assert moved["vectors_sha"] == first["vectors_sha"]
    sg = root / "graphs/service-graph.json"
    service = json.loads(sg.read_text())
    service["edges"].append(dict(type="rest", source="B", api=service["apis"][0]["id"]))
    sg.write_text(json.dumps(service))
    api = si.build()
    assert (api["groups_regenerated"], api["embedded_now"]) == (1, 1)
    assert "Called by B" in (si.INDEX_DIR / "docs.jsonl").read_text()
    config = root / "B/settings.properties"
    config.write_text("foo.bar=1")
    change = si.build()
    assert (change["groups_regenerated"], change["embedded_now"]) == (1, 1)
    config.rename(root / "B/other.properties")
    node["embedding_text"] += " update"
    p.write_text(json.dumps(graph))
    (root / "README.md").unlink()
    partial = si.build()
    assert (partial["groups_regenerated"], partial["embedded_now"], partial["removed"]) == (2, 2, 2)
    full = si.build(full=True)
    assert all(partial[key] == full[key] for key in ("docs_sha", "index_sha", "vectors_sha"))
    (si.INDEX_DIR / "sources.json").write_bytes(b"{")
    assert si.build()["groups_regenerated"] == full["groups_regenerated"]


def test_change_in_dependency_relinks_config(synthetic, monkeypatch):
    source = synthetic / "A/new.unit"
    (synthetic / "A/app.properties").write_text("foo.bar=2")
    def readers(service, key):
        if source.exists():
            return [SimpleNamespace(key="new", file="A/new.unit", label=lambda: "new", start=3)]
        return []
    monkeypatch.setattr(si, "config_readers", readers)
    si.build()
    source.write_text("reads foo.bar")
    assert si.freshness()["metadata_changed"] == 1
    assert si.build()["embedded_now"] == 0
    assert "A/new.unit" in (si.INDEX_DIR / "docs.jsonl").read_text()
    source.unlink()
    assert si.freshness()["metadata_changed"] == 1
    si.build()
    assert "A/new.unit" not in (si.INDEX_DIR / "docs.jsonl").read_text()


@pytest.fixture
def package(tmp_path, monkeypatch):
    app = tmp_path / "checkout"
    state = app / "var/context"
    state.mkdir(parents=True)
    monkeypatch.setattr(baseline, "ROOT", app)
    monkeypatch.setattr(baseline, "LOCAL_STATE", state)
    monkeypatch.setattr(baseline, "code_targets", lambda: ["svc"])
    monkeypatch.setattr(baseline, "service_dir", lambda name: app / name)
    monkeypatch.setattr(baseline, "identity", lambda project: project)
    monkeypatch.setattr(baseline, "_verify", lambda: None)
    for name in baseline._paths(False):
        path = app / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("valid")
    seed = tmp_path / "seed.zip"
    pin = baseline.export(seed, "org/a")["sha256"]
    current = app / "graphs/semantic/docs.jsonl"
    current.write_text("old")
    return seed, pin, current


def test_pinned_restore_and_private_copy(package):
    seed, pin, current = package
    baseline.restore(seed, "org/a", pin)
    assert current.read_text() == "valid"
    current.write_text("local")
    assert hashlib.sha256(seed.read_bytes()).hexdigest() == pin
    assert not (baseline.LOCAL_STATE / "snapshot.json").exists()


@pytest.mark.parametrize("change", ["tamper", "project", "extra", "failure", "race", "symlink"])
def test_rejected_restore_preserves_worktree(package, monkeypatch, change, make_test_link):
    seed, pin, current = package
    project = "org/a"
    if change == "tamper":
        seed.write_bytes(b"untrusted")
    if change == "project":
        project = "org/b"
    if change == "extra":
        with zipfile.ZipFile(seed, mode="a") as z:
            z.writestr("../unsafe", "bad")
        pin = hashlib.sha256(seed.read_bytes()).hexdigest()
    if change == "failure":
        def fail():
            raise ValueError("stale")
        monkeypatch.setattr(baseline, "_verify", fail)
    if change == "race":
        values = iter(["org/a", "changed"])
        monkeypatch.setattr(baseline, "identity", lambda project: next(values))
    if change == "symlink":
        sibling = current.with_name("vectors.npy")
        sibling.unlink()
        make_test_link(sibling, current)
    with pytest.raises(ValueError):
        baseline.restore(seed, project, pin)
    assert current.read_text() == "old"


@pytest.mark.parametrize("jobs", [1, 2, 4])
def test_parallel_graph_writers_obey_containment(tmp_path, jobs):
    from threading import Lock
    from time import sleep
    outputs = {name: tmp_path / name for name in ("left", "right", "left/sub", ".")}
    live, lock = set(), Lock()
    def run(name):
        path = outputs[name]
        with lock:
            assert all(not path.is_relative_to(p) and not p.is_relative_to(path) for p in live)
            live.add(path)
        sleep(.005)
        with lock:
            live.remove(path)
        return name != "right"
    assert graphs.run_targets(outputs, run, jobs) == ["right"]


def test_serial_fallback(monkeypatch):
    monkeypatch.setattr(graphs.os, "cpu_count", lambda: 1)
    assert graphs.slots(4) == 1


def test_unresolved_markdown_rechecks_only_changed_service(synthetic, monkeypatch):
    root = synthetic
    calls = []
    (root / "README.md").write_text("# Fixture\n" + "Standalone description " * 5 + "`lookup`")
    def resolve(service, ident):
        calls.append((service, ident))
        file = root / service / "new.unit"
        if file.is_file():
            return [dict(service=service, symbol=ident, line=1, file=f"{service}/new.unit")]
        return []
    monkeypatch.setattr(si, "_link", resolve)
    si.build()
    assert calls == [("A", "lookup"), ("B", "lookup")]
    calls.clear()
    (root / "B/new.unit").write_text("added")
    inc = si.build()
    assert calls == [("B", "lookup")]
    assert "B/new.unit" in (si.INDEX_DIR / "docs.jsonl").read_text()
    assert inc["embedded_now"] == 0 and inc["docs_sha"] == si.build(full=True)["docs_sha"]


def test_baseline_identity_binds_source_model_config_and_loader(synthetic, monkeypatch):
    root = synthetic
    monkeypatch.setattr(baseline, "ROOT", root)
    monkeypatch.setattr(baseline, "git", lambda *args: "")
    monkeypatch.setattr(baseline, "source_state_files", lambda: ["README.md"])
    monkeypatch.setattr(baseline.service_graph, "input_files", lambda: [])
    monkeypatch.setattr(baseline, "doc_paths", lambda: [])
    monkeypatch.setattr(baseline, "business_rule_files", lambda: [])
    monkeypatch.setattr(baseline, "registry", lambda: {})
    monkeypatch.setattr(baseline, "_version", lambda package: 1)
    monkeypatch.setattr(baseline, "build_config_hash", lambda: "a")
    profile = {"local": "model", "loader": "original"}
    monkeypatch.setattr(si, "encoder_profile", lambda name: profile)
    first = baseline.identity("org/app")
    assert first != baseline.identity("org/foreign")
    profile["loader"] = "other"
    assert first != baseline.identity("org/app")
    profile.update(loader="original", local="other")
    assert first != baseline.identity("org/app")
    profile["local"] = "model"
    monkeypatch.setattr(baseline, "build_config_hash", lambda: "b")
    assert first != baseline.identity("org/app")
    monkeypatch.setattr(baseline, "build_config_hash", lambda: "a")
    assert first == baseline.identity("org/app")
    (root / "README.md").write_text("changed")
    assert first != baseline.identity("org/app")


def test_portable_index_refuses_local_quality_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(baseline, "ROOT", tmp_path)
    reports = tmp_path / "var/quality"
    reports.mkdir(parents=True)
    (reports / "local-coverage.json").write_text("{}")
    with pytest.raises(ValueError, match="without local quality"):
        baseline.identity("org/app")


def test_check_does_not_repair_missing_source_map(synthetic):
    si.build()
    path = si.INDEX_DIR / "sources.json"
    path.unlink()
    assert si.freshness()["state"] == "fresh"
    assert not path.exists()
    si.build()
    assert path.is_file()


def test_scope_change_does_not_rewrite_vectors_or_invalidate_corpus(synthetic, monkeypatch):
    cfg = {"enabled_services": ["A"]}
    monkeypatch.setattr(si, "brownfield_config", lambda: cfg)
    si.build()
    cfg["enabled_services"] = ["B"]
    writes = []
    original = si.write_atomic
    def write(path, content):
        writes.append(path.name)
        original(path, content)
    monkeypatch.setattr(si, "write_atomic", write)
    result = si.build()
    assert result["groups_regenerated"] == result["embedded_now"] == 0
    assert not set(writes).intersection({"index.faiss", "docs.jsonl", "vectors.npy"})
    (si.INDEX_DIR / "index.faiss").write_bytes(b"bad")
    si.build()
    assert si.freshness()["state"] == "fresh"


def test_metadata_only_reuses_verified_index_without_native_loader(synthetic, monkeypatch):
    first = si.build()
    path = synthetic / "A/graphify-out/graph.json"
    value = json.loads(path.read_bytes())
    value["nodes"][0]["start_line"] = 17
    path.write_text(json.dumps(value))
    monkeypatch.setattr(si, "load_faiss", lambda: pytest.fail("imported native stack"))
    result = si.build()
    assert result["index_reused"] and result["index_sha"] == first["index_sha"]
    assert result["docs_sha"] != first["docs_sha"]
    assert si.freshness()["state"] == "fresh"


def test_registry_addition_relinks_doc_without_rebuilding_prior_code(synthetic, monkeypatch):
    (synthetic / "README.md").write_text("# Fixture\nAdded " + "operating guide " * 5)
    registry = {"A": {}, "B": {}}
    monkeypatch.setattr(si, "registry", lambda: registry)
    monkeypatch.setattr(si, "code_targets", lambda: list(registry))
    si.build()
    registry["Added"] = {}
    result = si.build()
    assert result["groups_reused"] >= 2
    doc = next(d for d in si.corpus() if d["type"] == "doc")
    assert doc["service"] == "Added"
    assert si.build(full=True)["docs_sha"] == result["docs_sha"]


def test_owner_change_only_updates_service_profile(synthetic, monkeypatch):
    registry = {"A": {"owner": "author"}, "B": {}}
    monkeypatch.setattr(si, "registry", lambda: registry)
    si.build()
    registry["A"]["owner"] = "reviewer"
    result = si.build()
    assert result["groups_regenerated"] == result["embedded_now"] == 1
    assert "Owner reviewer" in (si.INDEX_DIR / "docs.jsonl").read_text(encoding="utf-8")


@pytest.mark.parametrize("field", ["dim", "documents"])
def test_damaged_shape_is_repaired_without_reembedding(synthetic, field):
    original = si.build()
    (si.INDEX_DIR / "meta.json").write_text(json.dumps({**original, field: original[field] + 1}))
    assert si.freshness() == {"state": "stale", "damaged": "meta.json"}
    repaired = si.build()
    assert repaired[field] == original[field] and repaired["embedded_now"] == 0
    assert si.freshness()["state"] == "fresh"
