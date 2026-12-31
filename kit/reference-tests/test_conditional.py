"""Provider gating and traversal on language-independent source fixtures."""
import hashlib
import json

import focus
import providers
import retrieval


def fixture(root, docs, links):
    index = json.dumps({"occurrences": links}).encode()
    (root / "index").write_bytes(index)
    (root / "meta").write_text(json.dumps({
        "sha256": hashlib.sha256(index).hexdigest(), "toolchain": "1", "version": 1,
        "files": {p: hashlib.sha256(t.encode()).hexdigest() for p,t in docs.items()}
    }))
    return dict(kind="codegraph", path="index", metadata="meta", toolchain="1",
                activation="conditional")


def test_supplement_once_and_deactivate_on_next_task(tmp_path, monkeypatch):
    docs = {"a": "saveOrder()", "b": "saveOrder()"}
    cfg = fixture(tmp_path, docs, [["a",1,"pkg saveOrder().",True],["b",1,"pkg saveOrder().",False]])
    task = dict(intent="save order", surface="checkout",query="save order")
    calls = []
    def shortlist(snap, f, mode):
        assert not snap.provider.indexes
        calls.append(f)
        evidence = ["graph:saveOrder:in:calls"] if f.get("linked") else ["intent"]
        return [dict(file="a",line=1,via="saveOrder",evidence=evidence)],"semantic off"
    monkeypatch.setattr(focus,"shortlist",shortlist)
    with retrieval.snapshot(tmp_path, docs.items()) as snap:
        retrieval.configure(snap, tmp_path, [cfg])
        before = snap.epoch
        answer, hit = retrieval.evidence(snap,"one",task,"off",{})
        assert not hit and snap.epoch != before
        assert answer["activation"] == "missing dependency evidence"
        assert [r["file"] for r in answer["rows"]] == ["a","b"]
        assert retrieval.evidence(snap,"one",task,"off",{},lookup=True) == (answer,True)
        assert calls == [task]
        (tmp_path/"index").write_bytes(b"invalid")
        local, _ = retrieval.evidence(snap,"one",task,"off",{})
        assert local["activation"] == "unavailable" and len(local["rows"])==1
        assert snap.epoch == local["epoch"] == before
        def do_not_open(*args):
            raise AssertionError("strong local path must not open conditional index")
        monkeypatch.setattr(providers,"_read",do_not_open)
        result,_ = retrieval.evidence(snap,"two",dict(task,linked=True),"off",{})
        assert result["activation"]=="skipped" and snap.epoch == before
        assert not snap.provider.indexes


def test_same_display_name_does_not_join_different_identities(tmp_path):
    docs = dict(start="placeOrder()", shared="placeOrder()\nplaceOrder()", other="placeOrder()")
    cfg = fixture(tmp_path,docs,[
        ["start",1,"p placeOrder().",False],["shared",1,"p placeOrder().",True],
        ["shared",2,"q placeOrder().",False],["other",1,"q placeOrder().",True]])
    with retrieval.snapshot(tmp_path, docs.items()) as snap:
        providers.attach(snap,tmp_path,[cfg])
        paths = [p for p,*_ in focus.trace(snap,[dict(file="start",line=1)],{"order"})]
        assert paths == ["shared"]


def test_trace_bounds_and_typed_continuation():
    snap = focus.SourceSnapshot([(k,k+"()") for k in ["order","submit","save","third"]])
    snap.edges = {"order":[[1,"order","submit",1,"submit","out:calls"]],
                  "submit":[[1,"submit","order",1,"order","in:calls"],
                            [1,"submit","save",1,"save","out:dispatches_to"],
                            [1,"submit","third",1,"third","out:calls"]]}
    def paths(**kw):
        return [p for p,*_ in focus.trace(snap,[dict(file="order",line=1)],{"order"},**kw)]
    assert paths(max_edges=1)==["submit"]
    assert paths(max_files=2)==["submit","save"]
    assert paths()==["submit","save","third"]


def test_ambiguous_definition_triggers_with_local_links():
    snap=focus.SourceSnapshot([])
    snap.definitions={"key":{"a":1,"b":1}}
    assert retrieval._gap(snap,[dict(via="key",evidence=["graph:key:in:calls"])])=="ambiguous definition"
    assert retrieval._gap(snap,[]) is None


def test_nearby_namesake_cannot_connect_another_declaration(tmp_path):
    docs={"a":"submit()", "b":"submit()\nsubmit()", "c":"submit()"}
    snap=focus.SourceSnapshot(docs.items())
    snap.edges={"a":[[1,"submit","b",1,"submit","out:calls"]],
                "b":[[2,"submit","c",1,"submit","out:calls"]]}
    assert [p for p,*_ in focus.trace(snap,[dict(file="a",line=1)],{"submit"})]==["b"]
    nodes=[dict(id=str(n),source_file="b",qualname="submit",source_location=f"L{n}") for n in (1,2)]
    path=tmp_path/"graph.json"
    path.write_text(json.dumps(dict(nodes=nodes)))
    with retrieval.snapshot(tmp_path,docs.items(),[("",path)]) as snap:
        assert retrieval._gap(snap,[dict(via="submit",evidence=["graph:submit:out:calls"])])=="ambiguous definition"
