"""Offline invariants for adaptive search, cache invalidation and context isolation."""
import json
import pytest

import focus
import retrieval
import semantic_index


def test_cold_warm_and_changed_sources(tmp_path):
    docs = {"orders": "placeOrder(item)", "items": "placeOrder(count)"}
    with retrieval.snapshot(tmp_path, docs.items()) as snap:
        assert not snap.reused
        expected = snap.index.rank("place order")
        assert set(snap.references["placeOrder"]) == set(docs)
    with retrieval.snapshot(tmp_path, reversed(list(docs.items()))) as snap:
        assert snap.reused and snap.index.rank("place order") == expected
    docs["items"] = "placeOther(count)"
    with retrieval.snapshot(tmp_path, docs.items()) as snap:
        assert not snap.reused and "placeOrder" not in snap.references
    (tmp_path/"var/context/retrieval/index.sqlite").write_bytes(b"broken")
    with retrieval.snapshot(tmp_path, docs.items()) as snap:
        assert not snap.reused


def test_traverse_only_named_bounded_links(tmp_path):
    docs = {p: "placeOrder()" for p in ("front","contract","handler","unrelated")}
    graph = {"nodes": [dict(id=p, source_file=p, qualname="placeOrder", source_location="L1") for p in docs],
             "links": [dict(source="front", target="contract", relation="calls"),
                       dict(source="handler", target="contract", relation="implements"),
                       dict(source="handler", target="unrelated", relation="calls")]}
    file = tmp_path/"graph"
    file.write_text(json.dumps(graph))
    with retrieval.snapshot(tmp_path, docs.items(), [("",file)]) as snap:
        seeds = [{"file":"front","line":1}]
        assert {p for p,*_ in focus.trace(snap,seeds,{"order"})} == {"contract","front","handler"}
        assert not list(focus.trace(snap,seeds,{"shipping"}))
        assert set(snap.definitions["placeOrder"]) == set(docs)
    file.write_text("{}")
    with retrieval.snapshot(tmp_path, docs.items(), [("",file)]) as snap:
        assert not snap.reused and not list(focus.trace(snap,seeds,{"order"}))


def test_guidance_requires_confirmation_and_context(tmp_path):
    ledger = retrieval.Ledger(tmp_path,"agent-one","a")
    f = tmp_path/"guide"
    f.write_text("one\ntwo")
    first = ledger.read("guide",instruction=True)
    assert ledger.read("guide",instruction=True) == first
    ledger.read("guide",instruction=True,confirm=first["sha256"])
    assert retrieval.Ledger(tmp_path,"agent-one","b").read("guide",instruction=True)["unchanged"]
    assert retrieval.Ledger(tmp_path,"agent-two","a").read("guide",instruction=True) == first
    assert ledger.read("guide",instruction=True,force=True) == first
    f.write_text("new\ntwo")
    assert ledger.read("guide",instruction=True)["text"] == "new\ntwo"
    with pytest.raises(ValueError):
        ledger.read("guide",instruction=True,confirm=first["sha256"])
    with pytest.raises(ValueError):
        ledger.read(__file__)


def test_verified_ranges_are_task_specific(tmp_path):
    docs = {"a/cart":"item","b/cart":"item"}
    for f,t in docs.items():
        (tmp_path/f).parent.mkdir()
        (tmp_path/f).write_text(t)
    rows = [{"file":p,"line":1} for p in docs]
    ledger = retrieval.Ledger(tmp_path,"agent","one")
    assert len(focus.compact(rows,docs,"auto",ledger)["review"]) == 2
    ledger.read("a/cart",confirm=ledger.read("a/cart")["sha256"])
    assert focus.compact(rows,docs,"auto",ledger)["review"] == [["b/cart",1,1]]
    other = retrieval.Ledger(tmp_path,"agent","two")
    assert len(focus.compact(rows,docs,"auto",other)["review"]) == 2


def test_semantic_gating(monkeypatch):
    task = dict(intent="place order",surface="orders",query="place order")
    rich = focus.SourceSnapshot([("a","placeOrder()"),("b","placeOrder()")])
    rows, reason = focus.shortlist(rich,task,encoder_factory=lambda: pytest.fail("unnecessary load"))
    assert rows and reason == "lexical+links"
    sparse = focus.SourceSnapshot([("a","place order")])
    def missing():
        raise OSError("offline")
    assert focus.shortlist(sparse,task,encoder_factory=missing)[1]=="semantic unavailable"
    with pytest.raises(OSError):
        focus.shortlist(rich,task,"on",missing)
    assert focus.shortlist(sparse,task,"off",missing)[1]=="semantic off"
    monkeypatch.setattr(semantic_index,"seed_search",lambda *a,**kw: ([{"file":"a","line":1}],{}))
    rows,reason = focus.shortlist(focus.SourceSnapshot([("a","bill")]),task)
    assert rows and reason=="semantic index"


def test_incidental_constraint_word_cannot_displace_intent():
    snap = focus.SourceSnapshot([("billing","calculateInvoice()"),("report","return results"),("stats","return totals")])
    rows, _ = focus.shortlist(snap, dict(intent="calculate invoice",surface="billing",
                                       query="calculate invoice billing return totals"), "off")
    assert [r["file"] for r in rows] == ["billing"]
