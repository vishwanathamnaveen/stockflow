"""Persistent provider postings and source-bound adjacency on portable fixtures."""

import hashlib
import json
import os
from pathlib import Path

import pytest

import providers
import retrieval


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _write(root, docs, rows, *, kind="codegraph", raw=None):
    cfg = dict(kind=kind, path="idx", metadata="meta", toolchain="builder-1")
    if raw is None:
        raw = json.dumps({"occurrences": rows}).encode()
    meta = dict(
        version=1, sha256=_sha(raw), toolchain=cfg["toolchain"],
        files={name: _sha(text.encode()) for name, text in docs.items()},
    )
    if kind == "scip":
        cfg["descriptor"] = "desc"
        meta["descriptor_sha256"] = _sha((root / "desc").read_bytes())
    (root / "idx").write_bytes(raw)
    (root / "meta").write_text(json.dumps(meta))
    return cfg


@pytest.mark.skipif(not os.getenv("SCIP_DESCRIPTOR"), reason="requires scip.proto descriptor")
def test_scip_decoded_once_across_checkouts_and_packet_hits(tmp_path, monkeypatch):
    from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

    schema = Path(os.environ["SCIP_DESCRIPTOR"]).read_bytes()
    (tmp_path / "desc").write_bytes(schema)
    pool = descriptor_pool.DescriptorPool()
    for item in descriptor_pb2.FileDescriptorSet.FromString(schema).file:
        pool.Add(item)
    index = message_factory.GetMessageClass(pool.FindMessageTypeByName("scip.Index"))()
    docs = {"left": "shipItems()", "right": "shipItems()"}
    for path in docs:
        doc = index.documents.add(relative_path=path)
        doc.occurrences.add(
            symbol="module shipItems().", symbol_roles=int(path == "left"), range=[0, 0, 9]
        )
    cfg = _write(tmp_path, docs, [], kind="scip", raw=index.SerializeToString())
    query = dict(query="ship items", intent="ship items", surface="delivery")
    with retrieval.snapshot(tmp_path, docs.items()) as snap:
        providers.attach(snap, tmp_path, [cfg])
        assert snap.provider.coverage[0]["cached"] is False
        first, hit = retrieval.evidence(snap, "t", query, "off", {})
        assert not hit

    def no_decode(*args):
        pytest.fail("unchanged provider index decoded twice")

    monkeypatch.setattr(providers, "_scip", no_decode)
    with retrieval.snapshot(tmp_path, docs.items()) as snap:
        writes = snap.db.total_changes
        providers.attach(snap, tmp_path, [cfg])
        assert snap.db.total_changes == writes
        assert snap.provider.coverage[0]["cached"] is True
        assert snap.provider.neighbors("left")[0].identity == ("scip", "", "module shipItems().")
        assert all(value is None for value in snap.docs.values())  # no source reads
        packet, hit = retrieval.evidence(snap, "t", query, "off", {})
        assert hit and packet == first
    (tmp_path / "desc").write_bytes(b"modified")
    with retrieval.snapshot(tmp_path, docs.items()) as snap:
        providers.attach(snap, tmp_path, [cfg])
        assert snap.provider.coverage[0]["unavailable"]
        assert not snap.provider.neighbors("left")


def test_incremental_endpoint_validation_across_edits_deletes_and_restores(tmp_path):
    docs = {"a": "create()", "b": "create()", "c": "read()", "d": "read()"}
    rows = [
        ["a", 1, "pkg create()", True], ["b", 1, "pkg create()", False],
        ["c", 1, "pkg read()", True], ["d", 1, "pkg read()", False],
    ]
    cfg = _write(tmp_path, docs, rows)
    key = ("codegraph", "", "pkg create()")
    changed = dict(docs, a="create(42)")
    moved = {**{p: t for p, t in docs.items() if p != "b"}, "e": docs["b"]}
    for current, dirty, active in [
        (docs, None, True), (changed, 1, False), (changed, 0, False),
        (docs, 1, True), (moved, 1, False), (docs, 1, True),
        (dict(docs, z="unrelated"), 0, True),
    ]:
        with retrieval.snapshot(tmp_path, current.items()) as snap:
            providers.attach(snap, tmp_path, [cfg])
            graph = snap.provider
            stats = graph.coverage[0]
            assert stats["cached"] == (dirty is not None)
            assert stats["revalidated_symbols"] == dirty
            assert stats["linked"] == 1 + int(active)
            assert stats["skipped"] == int(not active)
            assert bool(graph.neighbors("a")) == bool(graph.neighbors("b")) == active
            assert graph.resolve(key) == ([] if current == changed else [("a", 1)])
            assert graph.refs(key) == ([] if current == moved else [("b", 1)])
            assert graph.neighbors("c")[0][2] == "d"
            if dirty is not None:
                assert dict.get(snap.docs, "c") is None  # unaffected sources not hydrated


def test_provenance_failure_and_atomic_replacement(tmp_path):
    docs = {"a": "launch()", "b": "launch()", "c": "launch()"}
    rows = [["a", 1, "pkg launch()", True], ["b", 1, "pkg launch()", False]]
    cfg = _write(tmp_path, docs, rows)
    with retrieval.snapshot(tmp_path, docs.items()) as snap:
        providers.attach(snap, tmp_path, [cfg])
        original = snap.epoch
        assert snap.provider.neighbors("a")[0][2] == "b"
        providers.attach(snap, tmp_path, [])
        assert not snap.provider.neighbors("a") and snap.epoch != original
        providers.attach(snap, tmp_path, [cfg])
        assert snap.epoch == original
    for invalid in ("index", "toolchain", "location"):
        cfg = _write(tmp_path, docs, rows)
        if invalid == "index":
            (tmp_path / "idx").write_bytes(b"bad")
        elif invalid == "toolchain":
            cfg["toolchain"] = "builder-2"
        else:
            cfg = _write(tmp_path, docs, rows + [["a", 99, "pkg late()", True]])
        with retrieval.snapshot(tmp_path, docs.items()) as snap:
            providers.attach(snap, tmp_path, [cfg])
            assert snap.provider.coverage[0]["unavailable"]
            assert not snap.provider.neighbors("a")
    cfg = _write(tmp_path, docs, rows)
    with retrieval.snapshot(tmp_path, docs.items()) as snap:
        providers.attach(snap, tmp_path, [cfg])
        assert snap.provider.coverage[0]["cached"]
        assert snap.epoch == original
    rows[1][0] = "c"
    cfg = _write(tmp_path, docs, rows)
    with retrieval.snapshot(tmp_path, docs.items()) as snap:
        providers.attach(snap, tmp_path, [cfg])
        assert not snap.provider.coverage[0]["cached"]
        assert snap.epoch != original
        assert snap.provider.neighbors("a")[0][2] == "c"
        assert not snap.provider.neighbors("b")


def test_budget_distinct_peers_same_name_and_repeated_locations(tmp_path):
    docs = {"a": "send()", "b": "send()\n" * 70, "c": "send()", "d": "send()"}
    symbol = "first send()"
    cfg = _write(tmp_path, docs, [
        ["a", 1, symbol, True], ["a", 1, symbol, False],
        *[["b", n, symbol, False] for n in range(1, 71)],
        ["c", 1, symbol, False],
        ["d", 1, "other send()", True], ["b", 1, "other send()", False],
    ])
    with retrieval.snapshot(tmp_path, docs.items()) as snap:
        providers.attach(snap, tmp_path, [cfg])
        graph = snap.provider
        edges = graph.neighbors("a", budget=2)
        assert {edge[2] for edge in edges} == {"b", "c"}
        assert all(len(edge) == 6 for edge in edges)
        assert len(graph.neighbors("a")) == 2
        assert len(graph.refs(("codegraph", "", symbol))) == 72
        assert graph.neighbors("b", line=66, radius=2)[0][0] == 66
        assert graph.neighbors("b", direction="out", line=66, radius=2)[0][0] == 66
        assert not graph.neighbors("b", direction="in")
        assert not graph.neighbors("a", kinds=["calls"])
        store = graph.indexes["codegraph"]
        assert len(list(store.edges("a", budget=1))) == 1
        assert not graph.neighbors("b", line=75, radius=0)
        assert {edge.identity[2] for edge in graph.neighbors("b")} == {symbol, "other send()"}
        assert graph.coverage[0]["same_file"] == 1
        assert graph.coverage[0]["unresolved"] == 0
