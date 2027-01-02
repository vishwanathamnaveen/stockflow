"""Derived reference postings must never hide a possible new or ambiguous target."""
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3

import pytest

import topology_references as refs


def source(root, files, name, text):
    data = text.encode()
    (root / name).write_bytes(data)
    files[name] = dict(code=True, digest=hashlib.sha256(data).hexdigest())


@pytest.fixture
def project(tmp_path):
    root = tmp_path.resolve() / "workspace"
    root.mkdir()
    state = root.parent / "local cache Ω #1"
    files = {}
    source(root, files, "client", "invoke(missing, calculate, «café»)")
    source(root, files, "a", "calculate")
    source(root, files, "b", "calculate")
    files["ignore"] = dict(code=False)
    nodes = [dict(source_file=p, label=".calculate()", qualified_name=f"owner.{p}.calculate")
             for p in ("a", "b")]
    assert refs.publish(root, state, "first", files, nodes)
    index = refs.load(state, "first")
    assert index
    return root, state, files, index


def test_missing_ambiguous_and_normalized_lookups(project):
    _, _, _, index = project
    assert not index.definers({"missing"})
    assert index.users({"missing"}) == {"client"}
    assert index.definers({"calculate"}) == {"a", "b"}
    assert index.users({".calculate()"}) == {"a", "b", "client"}
    assert index.users({"CAFE\u0301"}) == {"client"}
    assert index.names({"a"}) == {"a", "calculate"}
    assert "missing" in index.words({"client"})
    assert "missing" not in index.names({"client"})
    assert not index.users(set())
    assert index.definers({f"other{i}" for i in range(1200)} | {"CALCULATE"}) == {"a", "b"}


def test_path_stems_avoid_searching_by_extension_or_parameter():
    assert refs.symbols([dict(label="worker.data", source_file="src/worker.data")]) == {"worker"}
    assert refs.symbols([dict(label=".invoke(parameter)", source_file="src/worker.data",
                              qualified_name="Module.Worker.invoke")]) == {"invoke"}
    assert refs.words(b"a a, b2") == [b"a", b"a", b"b2"]
    assert refs.tokens(b"a a, b2") == {"a", "b2"}


def test_delta_replaces_only_selected_inputs_and_retires_old_generation(project, monkeypatch):
    root, state, files, index = project
    (root / "a").unlink()
    files.pop("a")
    source(root, files, "worker", "missing")
    nodes = [dict(source_file="worker", label="missing")]
    reads = []
    read_bytes = Path.read_bytes

    def track(path):
        if path.parent == root:
            reads.append(path.name)
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", track)
    assert refs.publish(root, state, "second", files, nodes, previous=index, changed={"a", "worker"})
    assert reads == ["worker"]
    assert refs.load(state, "first") is None
    with pytest.raises(ValueError):
        index.users({"calculate"})
    latest = refs.load(state, "second")
    assert latest.definers({"calculate"}) == {"b"}
    assert latest.definers({"missing"}) == {"worker"}
    assert latest.users({"missing"}) == {"client", "worker"}
    assert not latest.names({"a"}) and not latest.words({"a"})
    assert not refs.publish(root, state, "stale", files, [], previous=index, changed=set())
    assert refs.load(state, "second")


def test_digest_mismatch_rolls_back_reference_patch(project):
    root, state, files, index = project
    (root / "b").write_text("moved", encoding="utf-8")
    assert not refs.publish(root, state, "second", files, [], previous=index, changed={"a", "b"})
    assert refs.load(state, "second") is None
    assert refs.load(state, "first").definers({"calculate"}) == {"a", "b"}


def test_deleted_posting_forces_full_rebuild(project):
    root, state, files, index = project
    with closing(sqlite3.connect(index.path)) as db, db:
        db.execute("DELETE FROM postings WHERE term='missing'")
    assert refs.load(state, "first") is None
    assert not refs.publish(root, state, "second", files, [], previous=index, changed={"a"})
    assert refs.publish(root, state, "second", files, [])
    assert refs.load(state, "second").users({"missing"}) == {"client"}


def test_local_only_reference_cache(tmp_path, make_test_link):
    root = tmp_path.resolve()
    state = root / "work"
    other = root / "isolated"
    other.mkdir()
    make_test_link(state, other)
    assert not refs.publish(root, state, "generation", {}, [])
    assert not list(other.iterdir())
