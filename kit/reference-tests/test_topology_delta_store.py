"""Incremental topology publication and selected reads, with no language assumptions."""
from contextlib import closing
from copy import deepcopy
import hashlib
import sqlite3

import pytest

import topology_store as store


def _data(count=12):
    files = {f"unit-{i}": dict(digest=str(i), owner="group") for i in range(count)}
    nodes = [dict(id=f"id-{i}", source_file=path, label="value") for i, path in enumerate(files)]
    edges = [dict(source=f"id-{i}", target=f"id-{i+1}", relation="uses") for i in range(count-1)]
    edges.append(dict(edges[0]))
    return dict(files=files, nodes=nodes, edges=edges, meta={"evidence": "current"})


@pytest.fixture
def db(tmp_path):
    return tmp_path.resolve() / "state #2" / "store.db"


def _initial(path, data):
    return store.publish(path, data, expected=None, verify=lambda: True)


def test_large_refresh_decodes_only_local_graph_records(db, monkeypatch):
    count = 1250
    data = _data(count)
    old = _initial(db, data)
    selected = {"unit-1"}
    decoded = set()
    decode = store._decode

    def track(value):
        row = decode(value)
        decoded.update(row[k] for k in ("id", "source", "target") if k in row)
        return row

    with monkeypatch.context() as mp:
        mp.setattr(store, "_decode", track)
        mp.setattr(store, "_read", lambda _: pytest.fail("unnecessary full validation"))
        prior = store.summary(db)
        assert prior["node_count"] == prior["edge_count"] == count
        assert prior["generation"] == old and prior["files"] == data["files"]
        assert store.reverse(db, selected, expected=old) == {"unit-0", "unit-1"}
        part = store.region(db, selected, expected=old)
        assert part["nodes"] == data["nodes"][:3]
        assert part["edges"] == data["edges"][:2] + [data["edges"][-1]]
        for graph in (part, data):
            graph["files"]["unit-1"]["digest"] = "edit"
            graph["nodes"][1]["label"] = "changed"
            graph["edges"][1]["source_location"] = "L8"
        saved = store.patch(db, part, selected, expected=old, verify=lambda: True)
        assert saved["generation"] != old
        assert saved["node_count"] == saved["edge_count"] == count
    assert decoded == {"id-0", "id-1", "id-2"}
    assert store.load(db) == dict(data, generation=saved["generation"])


def test_add_delete_multiple_blocks_and_multiedges(db):
    data = _data(515)
    old = _initial(db, data)
    part = store.region(db, {"unit-0"}, expected=old)
    part["edges"].append(dict(part["edges"][0]))
    part["nodes"].append(dict(id="extra", source_file="new", label="entry"))
    part["files"]["new"] = dict(digest="new", owner="other")
    part["edges"].append(dict(source="extra", target="id-0", relation="uses"))
    extra = store.patch(db, part, {"unit-0", "new"}, expected=old, verify=lambda: True)
    updated = store.load(db)
    assert updated["edges"][-2:] == part["edges"][-2:]
    assert updated["nodes"][-1] == part["nodes"][-1]
    assert store.reverse(db, {"unit-2"}, expected=extra["generation"]) == {
        "unit-2", "unit-1", "unit-0", "new"}
    restored = store.patch(db, data, {"unit-0", "new"}, expected=extra["generation"], verify=lambda: True)
    assert store.load(db) == dict(data, generation=restored["generation"])


def test_conflict_and_callback_rollback(db):
    data = _data()
    old = _initial(db, data)
    changed = deepcopy(data)
    changed["nodes"][0]["label"] = "new"

    def verify():
        assert store.load(db) == dict(data, generation=old)
        return False

    with pytest.raises(ValueError, match="inputs changed"):
        store.patch(db, changed, {"unit-0"}, expected=old, verify=verify)
    assert store.load(db) == dict(data, generation=old)
    for func in (store.region, store.reverse):
        with pytest.raises(ValueError, match="generation"):
            func(db, {"unit-0"}, expected="stale")
    with pytest.raises(ValueError, match="generation"):
        store.patch(db, changed, {"unit-0"}, expected="stale", verify=lambda: True)
    assert store.load(db) == dict(data, generation=old)


@pytest.mark.parametrize("bad", ["dangling", "incoming", "foreign", "outside", "duplicate", "partial"])
def test_unsound_graph_deltas_fail_closed(db, bad):
    data = _data()
    old = _initial(db, data)
    changed = deepcopy(data)
    if bad == "dangling":
        changed["edges"][1]["target"] = "missing"
    if bad == "incoming":
        del changed["nodes"][1]
        del changed["edges"][1]
    if bad == "foreign":
        changed["nodes"][1]["id"] = "id-2"
    if bad == "outside":
        changed["files"]["unit-4"]["digest"] = "changed"
    if bad == "duplicate":
        changed["nodes"].append(dict(changed["nodes"][1]))
    if bad == "partial":
        changed["edges"][2]["source_file"] = "unit-1"
    with pytest.raises(ValueError):
        store.patch(db, changed, {"unit-1"}, expected=old, verify=lambda: True)
    assert store.load(db) == dict(data, generation=old)


def test_file_owned_link_from_synthetic_node_and_last_stub_removal(db):
    data = _data()
    data["nodes"].append(dict(id="stub"))
    data["edges"].append(dict(source="stub", target="id-8", relation="includes", source_file="unit-0"))
    old = _initial(db, data)
    part = store.region(db, {"unit-0"}, expected=old)
    assert part["edges"][-1] == data["edges"][-1]
    part["edges"].pop()
    saved = store.patch(db, part, {"unit-0"}, expected=old, verify=lambda: True)
    assert store.load(db) == dict(_data(), generation=saved["generation"])
    restored = store.patch(db, data, {"unit-0"}, expected=saved["generation"], verify=lambda: True)
    assert store.load(db) == dict(data, generation=restored["generation"])


def test_shared_stub_survives_until_last_caller_leaves(db):
    data = _data()
    data["nodes"].append(dict(id="stub", label="unknown"))
    data["edges"].extend(dict(source=f"id-{i}", target="stub", relation="calls") for i in (0, 2))
    old = _initial(db, data)
    first = store.patch(db, _data(), {"unit-0"}, expected=old, verify=lambda: True)
    loaded = store.load(db)
    assert loaded["nodes"][-1]["id"] == loaded["edges"][-1]["target"] == "stub"
    assert loaded["edges"][-1]["source"] == "id-2"
    second = store.patch(db, _data(), {"unit-2"}, expected=first["generation"], verify=lambda: True)
    assert store.load(db) == dict(_data(), generation=second["generation"])


def test_new_stub_cannot_replace_existing_definition(db):
    data = _data()
    old = _initial(db, data)
    part = store.region(db, {"unit-0"}, expected=old)
    part["nodes"].append(dict(id="id-7"))
    part["edges"].append(dict(source="id-0", target="id-7", relation="calls"))
    with pytest.raises(ValueError, match="collision"):
        store.patch(db, part, {"unit-0"}, expected=old, verify=lambda: True)
    assert store.load(db) == dict(data, generation=old)


def test_damaged_sibling_stamp_cannot_be_certified(db):
    data = _data()
    old = _initial(db, data)
    with closing(sqlite3.connect(db)) as c, c:
        c.execute("UPDATE nodes SET stamp=? WHERE key='id-7'", (b"damaged",))
    data["nodes"][1]["label"] = "changed"
    with pytest.raises(ValueError, match="damaged"):
        store.patch(db, data, {"unit-1"}, expected=old, verify=lambda: True)
    assert store.load(db) is None


def test_flat_receipt_still_loads_and_upgrades_on_publish(db):
    data = _data()
    old = _initial(db, data)
    with closing(sqlite3.connect(db)) as c, c:
        header, _ = store._head(c)
        del header["blocks"], header["provenance"]
        hash_ = hashlib.sha256()
        for table in ("files", "nodes", "edges"):
            for idx in header[table]:
                hash_.update(c.execute(f"SELECT stamp FROM {table} WHERE id=?", (idx,)).fetchone()[0])
        blob = store._json(header)
        hash_.update(blob)
        c.execute("UPDATE receipt SET data=?,checksum=?", (blob, hash_.digest()))
    assert store.summary(db)["generation"] == old
    assert store.load(db) == dict(data, generation=old)
    with pytest.raises(ValueError, match="upgrade"):
        store.region(db, {"unit-0"}, expected=old)
    new = store.publish(db, data, expected=old, verify=lambda: True)
    assert store.region(db, {"unit-0"}, expected=new)["generation"] == new


def test_stale_foreign_owner_cannot_lose_its_links(db):
    data = _data()
    data["edges"][2]["source_file"] = "unit-1"
    old = _initial(db, data)
    with pytest.raises(ValueError, match="mixed"):
        store.patch(db, _data(), {"unit-1"}, expected=old, verify=lambda: True)
    assert store.load(db) == dict(data, generation=old)


def test_moved_definition_cannot_retain_an_unchecked_foreign_caller(db):
    data = _data()
    old = _initial(db, data)
    changed = deepcopy(data)
    changed["nodes"][1]["source_file"] = "unit-2"
    with pytest.raises(ValueError, match="moved"):
        store.patch(db, changed, {"unit-1", "unit-2"}, expected=old, verify=lambda: True)
    assert store.load(db) == dict(data, generation=old)


def test_cycles_and_synthetic_callers_match_prior_reverse_walk(db):
    data = _data()
    data["nodes"].append(dict(id="external"))
    data["edges"].append(dict(source="external", target="id-2", relation="uses", source_file="unit-9"))
    data["edges"].append(dict(source="id-4", target="id-1", relation="uses"))
    old = _initial(db, data)
    assert store.reverse(db, {"unit-1"}, expected=old) == store.affected(data, {"unit-1"})
