"""Publication using pre-merge contributors and provider edge origins."""
import pytest

import topology_store as store


STUB = dict(id="shared", label="shared value")
LINK = dict(source="first", target="shared", relation="uses", source_file="a")
INCOMING = dict(source="first", target="second", relation="connects", source_file="b")


@pytest.fixture
def db(tmp_path):
    return tmp_path.resolve() / "topology.db"


def graph(*edges, stub=False):
    nodes = [dict(id="first", source_file="a"), dict(id="second", source_file="b")]
    if stub:
        nodes.append(dict(STUB))
    return dict(files={p: dict(digest=p, owner="group") for p in "abc"},
                nodes=nodes, edges=list(edges), meta={})


def update(db, data, scope, contributors):
    before = store.load(db)
    assert before
    result = store.patch(db, data, set(scope), ownership=contributors, expected=before["generation"],
                         verify=lambda: True)
    after = store.load(db)
    assert after["generation"] == result["generation"] != before["generation"]
    assert result["node_count"] == len(after["nodes"])
    assert result["edge_count"] == len(after["edges"])
    return after


def test_last_edge_can_disappear_before_last_contributor(db):
    store.publish(db, graph(LINK, stub=True), expected=None, verify=lambda: True)
    first = update(db, graph(), "a", {"shared": {"b"}})
    assert first["edges"] == [] and STUB in first["nodes"]
    second = update(db, graph(), "b", {"shared": set()})
    assert second["nodes"] == graph()["nodes"]
    added = update(db, graph(stub=True), "a", {"shared": {"a"}})
    assert STUB in added["nodes"]


def test_references_outlive_local_stub_contributors(db):
    other = dict(LINK, source="second", source_file="b")
    store.publish(db, graph(LINK, other, stub=True), expected=None, verify=lambda: True)
    kept = update(db, graph(), "a", {"shared": set()})
    assert kept["edges"] == [other] and STUB in kept["nodes"]
    removed = update(db, graph(), "b", {"shared": set()})
    assert STUB not in removed["nodes"]


@pytest.mark.parametrize("bad", [{"shared": {"gone"}}, {"unknown": {"a"}}, {"first": {"a"}},
                                 {"second": {"a"}}, {"shared": "a"}])
def test_missing_or_invalid_contributor_evidence_cannot_commit(db, bad):
    store.publish(db, graph(LINK, stub=True), expected=None, verify=lambda: True)
    old = store.load(db)
    with pytest.raises(ValueError, match="contributor"):
        update(db, graph(), "a", bad)
    assert store.load(db) == old


def test_conflicting_stub_data_cannot_replace_unchanged_contributor(db):
    store.publish(db, graph(stub=True), expected=None, verify=lambda: True)
    old = store.load(db)
    delta = graph(stub=True)
    delta["nodes"][-1]["label"] = "conflict"
    with pytest.raises(ValueError, match="collision"):
        update(db, delta, "a", {"shared": {"a", "b"}})
    assert store.load(db) == old


def test_target_owned_relationship_can_be_added_updated_and_removed(db):
    store.publish(db, graph(), expected=None, verify=lambda: True)
    added = update(db, graph(INCOMING), "b", {})
    assert added["edges"] == [INCOMING]
    changed = dict(INCOMING, source_location="L9")
    updated = update(db, graph(changed), "b", {})
    assert updated["edges"] == [changed]
    assert store.region(db, {"b"}, expected=updated["generation"])["edges"] == [changed]
    assert update(db, graph(), "b", {})["edges"] == []


def test_read_only_foreign_origin_survives_source_edit(db):
    store.publish(db, graph(INCOMING), expected=None, verify=lambda: True)
    for delta in (graph(INCOMING), graph()):
        delta["nodes"][0]["label"] = "edit"
        assert update(db, delta, "a", {})["edges"] == [INCOMING]
    missing = graph()
    missing["nodes"].pop(0)
    with pytest.raises(ValueError, match="moved or deleted"):
        update(db, missing, "a", {})


@pytest.mark.parametrize("collision", [dict(INCOMING, relation="other"),
                                       dict(INCOMING, source_file="a"),
                                       dict(INCOMING, source="second", target="first", source_file="a")])
def test_foreign_projection_conflicts_force_wider_refresh(db, collision):
    store.publish(db, graph(INCOMING), expected=None, verify=lambda: True)
    old = store.load(db)
    with pytest.raises(ValueError, match="foreign"):
        update(db, graph(collision), "a", {})
    assert store.load(db) == old


def test_foreign_context_cannot_add_duplicates(db):
    store.publish(db, graph(INCOMING), expected=None, verify=lambda: True)
    old = store.load(db)
    with pytest.raises(ValueError, match="foreign"):
        update(db, graph(INCOMING, INCOMING), "a", {})
    assert store.load(db) == old


def test_third_party_origin_without_endpoint_authority_rejected(db):
    data = graph(dict(INCOMING, source_file="c"))
    store.publish(db, data, expected=None, verify=lambda: True)
    old = store.load(db)
    with pytest.raises(ValueError, match="mixed"):
        update(db, graph(), "c", {})
    assert store.load(db) == old


def test_failed_verification_restores_isolated_shared_node_and_origin(db):
    data = graph(INCOMING, stub=True)
    generation = store.publish(db, data, expected=None, verify=lambda: True)
    with pytest.raises(ValueError, match="inputs changed"):
        store.patch(db, graph(), {"b"}, ownership={"shared": set()},
                    expected=generation, verify=lambda: False)
    assert store.load(db) == dict(data, generation=generation)


def test_external_placeholder_can_be_replaced_and_restored_only_with_all_origins(db):
    original = graph(LINK, stub=True)
    original["nodes"][-1]["external"] = True
    store.publish(db, original, expected=None, verify=lambda: True)
    revised = graph(dict(LINK, relation="references"), stub=True)
    with pytest.raises(ValueError, match="collision"):
        update(db, revised, "a", {"shared": {"a", "b"}})
    assert update(db, revised, "a", {"shared": {"a"}})["nodes"] == revised["nodes"]
    assert update(db, original, "a", {"shared": set()})["nodes"] == original["nodes"]
