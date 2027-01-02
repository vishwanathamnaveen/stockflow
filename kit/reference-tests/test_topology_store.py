"""Generation and dependency checks for the standalone topology cache."""
from contextlib import closing
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

import topology_store as store


def snapshot():
    files = {name: dict(owner="service", digest=str(i)) for i, name in enumerate(("u", "v", "w"))}
    nodes = [dict(id=key, source_file=key, label="item") for key in files]
    nodes.append(dict(id="external", label="unresolved"))
    edges = [dict(source=u, target=v, relation="calls")
             for u, v in (("u", "v"), ("v", "u"), ("v", "w"), ("v", "w"), ("w", "external"))]
    return dict(files=files, nodes=nodes, edges=edges, meta={"provider": "fixture", "missing": []})


@pytest.fixture
def path(tmp_path):
    return tmp_path.resolve() / "cache Ω #1" / "topology.db"


def publish(path, data, expected=None):
    return store.publish(path, data, expected=expected, verify=lambda: True)


def test_duplicate_edges_reverse_closure_and_path_changes(path):
    data = snapshot()
    assert store.load(path) is None and not path.parent.exists()
    generation = publish(path, data)
    saved = store.load(path)
    assert saved == dict(data, generation=generation)
    assert store.affected(saved, {"w"}) == {"u", "v", "w"}
    assert store.affected(saved, {"v"}) == {"u", "v"}
    assert store.affected(saved, {"new"}) == {"new"}
    modified = deepcopy(data["files"])
    modified["W"] = modified.pop("w")
    modified["v"]["owner"] = "other"
    assert store.changes(data["files"], modified) == {"w", "W", "v"}


def test_only_changed_rows_written_and_graph_order_preserved(path):
    data = snapshot()
    generation = publish(path, data)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE changes_log (event TEXT)")
        for table in ("files", "nodes", "edges"):
            for op in ("INSERT", "DELETE", "UPDATE"):
                db.execute(f"""CREATE TRIGGER log_{table}_{op} AFTER {op} ON {table}
                              BEGIN INSERT INTO changes_log VALUES('{table} {op}'); END""")
    data["files"]["u"]["digest"] = "updated"
    data["nodes"][0]["label"] = "new label"
    data["nodes"].reverse()
    data["edges"].pop(2)
    data["edges"].reverse()
    latest = publish(path, data, generation)
    assert latest != generation
    assert store.load(path) == dict(data, generation=latest)
    with closing(sqlite3.connect(path)) as db:
        assert sorted(r[0] for r in db.execute("SELECT event FROM changes_log")) == [
            "edges DELETE", "files UPDATE", "nodes UPDATE"]
        assert {i[1] for i in db.execute("PRAGMA index_list(edges)")} >= {"edges_source", "edges_target"}


def test_generation_conflict_verification_and_reader_isolation(path):
    initial = snapshot()
    old = publish(path, initial)
    edited = snapshot()
    edited["nodes"][0]["label"] = "edited"
    calls = []

    def moved():
        calls.append(store.load(path))
        return False

    with pytest.raises(ValueError, match="inputs changed"):
        store.publish(path, edited, expected=old, verify=moved)
    assert calls == [dict(initial, generation=old)]
    assert store.load(path) == calls[0]
    current = publish(path, edited, old)
    for stale in (old, None):
        with pytest.raises(ValueError, match="generation"):
            publish(path, initial, stale)
    assert store.load(path) == dict(edited, generation=current)


def test_interrupted_publish_recovers_last_generation(path):
    data = snapshot()
    current = publish(path, data)
    script = """
import os,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import topology_store as store
path=Path(sys.argv[2])
data=store.load(path)
data['edges'].clear()
store.publish(path, data, expected=data['generation'], verify=lambda: os._exit(19))
"""
    result = subprocess.run([sys.executable, "-c", script, str(Path(store.__file__).parent), str(path)],
                            timeout=30)
    assert result.returncode == 19
    # A read-only connection may decline until a writer recovers a hot journal.
    with closing(sqlite3.connect(path)) as db:
        db.execute("SELECT * FROM receipt").fetchall()
    assert store.load(path) == dict(data, generation=current)


@pytest.mark.parametrize("damage", ["file", "node", "edge", "receipt", "binary"])
def test_corruption_never_certifies_freshness_and_can_be_rebuilt(path, damage):
    data = snapshot()
    publish(path, data)
    with pytest.raises(ValueError, match="valid"):
        store.quarantine(path)
    if damage == "binary":
        path.write_bytes(b"this is not a database")
    else:
        with closing(sqlite3.connect(path)) as db, db:
            if damage == "receipt":
                db.execute("UPDATE receipt SET checksum=?", (b"damaged",))
            elif damage == "file":
                db.execute("UPDATE files SET owner='other'")
            elif damage == "node":
                db.execute("UPDATE nodes SET data=?", (json.dumps({"id": "unknown"}).encode(),))
            else:
                db.execute("DELETE FROM edges")
    assert store.load(path) is None
    backup = store.quarantine(path)
    assert backup.exists() and not path.exists()
    new = publish(path, data)
    assert store.load(path) == dict(data, generation=new)


@pytest.mark.parametrize("suffix", ["", "-wal", "-journal", "-shm"])
def test_linked_database_or_journal_refused(path, make_test_link, suffix):
    path.parent.mkdir()
    other = path.parent / "sensitive"
    other.write_bytes(b"unchanged")
    make_test_link(path.with_name(path.name + suffix), other)
    assert store.load(path) is None
    with pytest.raises(ValueError, match="unlinked"):
        publish(path, snapshot())
    with pytest.raises(ValueError, match="unlinked"):
        store.quarantine(path)
    assert other.read_bytes() == b"unchanged"


def test_no_generation_on_invalid_input(path):
    data = snapshot()
    data["nodes"].append(dict(data["nodes"][0]))
    with pytest.raises(ValueError, match="duplicate"):
        publish(path, data)
    data = snapshot()
    data["edges"][0]["target"] = "missing"
    with pytest.raises(ValueError, match="incomplete"):
        publish(path, data)
    data = snapshot()
    data["files"]["../outside"] = data["files"].pop("u")
    with pytest.raises(ValueError, match="file receipt"):
        publish(path, data)
    assert store.load(path) is None
    assert publish(path, snapshot())


def test_warm_publish_reuses_verified_flat_rows(path, monkeypatch):
    data = snapshot()
    data["edges"].pop(2)
    old = publish(path, data)
    previous = store.load(path)
    # Fresh provider output can arrive in a different order from the stored JSON.
    data["nodes"].reverse()
    data["edges"].reverse()
    original = store._json
    encoded = []

    def count(value):
        if isinstance(value, dict) and ("id" in value or "source" in value):
            encoded.append(value)
        return original(value)

    monkeypatch.setattr(store, "_json", count)
    data["edges"][0]["source_location"] = "L7"
    new = store.publish(path, data, expected=old, previous=previous, verify=lambda: True)
    assert encoded == [data["edges"][0]]
    assert store.load(path) == dict(data, generation=new)


def test_cache_never_masks_mutation_or_numeric_type_changes(path):
    data = snapshot()
    data["nodes"][0]["external"] = False
    data["nodes"][1]["metadata"] = {"aliases": ["old"]}
    old = publish(path, data)
    current = store.load(path)
    current["nodes"][0]["external"] = 0
    current["nodes"][1]["metadata"]["aliases"][0] = "new"
    current["nodes"][2]["label"] = "replacement"
    current["edges"].append(dict(current["edges"][2]))
    new = store.publish(path, current, expected=old, previous=current, verify=lambda: True)
    result = store.load(path)
    assert type(result["nodes"][0]["external"]) is int
    assert result == dict(current, generation=new)


def test_stale_optional_hint_does_not_reuse_prior_rows(path):
    data = snapshot()
    publish(path, data)
    stale = store.load(path)
    replacement = snapshot()
    replacement["edges"].clear()
    latest = publish(path, replacement, stale["generation"])
    new = store.publish(path, data, expected=latest, previous=stale, verify=lambda: True)
    assert store.load(path) == dict(data, generation=new)
