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
        # The inverse edge to the original seed cannot corroborate itself.
        assert {p for p,*_ in focus.trace(snap,seeds,{"order"})} == {"contract","handler"}
        assert not list(focus.trace(snap,seeds,{"shipping"}))
        assert set(snap.definitions["placeOrder"]) == set(docs)
    file.write_text("{}")
    with retrieval.snapshot(tmp_path, docs.items(), [("",file)]) as snap:
        assert not snap.reused and not list(focus.trace(snap,seeds,{"order"}))


def test_guidance_requires_confirmation_and_context(tmp_path):
    _guidance_roundtrip(tmp_path, "\n")


def test_guidance_preserves_crlf(tmp_path):
    _guidance_roundtrip(tmp_path, "\r\n")


def _guidance_roundtrip(tmp_path, newline):
    ledger = retrieval.Ledger(tmp_path,"agent-one","a")
    f = tmp_path/"guide"
    f.write_text("one\ntwo", encoding="utf-8", newline=newline)
    first = ledger.read("guide",instruction=True)
    assert ledger.read("guide",instruction=True) == first
    ledger.read("guide",instruction=True,confirm=first["sha256"])
    assert retrieval.Ledger(tmp_path,"agent-one","b").read("guide",instruction=True)["unchanged"]
    assert retrieval.Ledger(tmp_path,"agent-two","a").read("guide",instruction=True) == first
    assert ledger.read("guide",instruction=True,force=True) == first
    f.write_text("new\ntwo", encoding="utf-8", newline=newline)
    assert ledger.read("guide",instruction=True)["text"] == "new" + newline + "two"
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


def test_incremental_rename_delete_and_same_mtime(tmp_path,monkeypatch):
    import os
    first = tmp_path/"first"
    second = tmp_path/"second"
    first.write_text("oldValue")
    second.write_text("secondValue")
    paths = ["first","second"]
    with retrieval.snapshot(tmp_path,(),paths=paths) as snap:
        original = snap.epoch
    with retrieval.snapshot(tmp_path,(),paths=paths) as snap:
        assert snap.reused and snap.index.rank("old")[0]["file"]=="first"
    stamp=first.stat()
    first.write_text("newValue")
    os.utime(first, ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
    with retrieval.snapshot(tmp_path,(),paths=paths) as snap:
        assert snap.changed==["first"] and snap.epoch!=original
        assert not snap.index.rank("old")
        assert snap.index.rank("new")[0]["file"]=="first"
    first.rename(tmp_path/"moved")
    second.unlink()
    with retrieval.snapshot(tmp_path,(),paths=["moved"]) as snap:
        assert set(snap.docs)=={"moved"}
        assert snap.index.rank("new")[0]["file"]=="moved"
        assert not snap.index.rank("second")


def test_rollback_and_packet_isolation(tmp_path):
    task=dict(intent="billing",surface="invoice",query="billing invoice")
    docs={"receipt":"billing invoice"}
    with retrieval.snapshot(tmp_path,docs.items()) as snap:
        packet,hit=retrieval.evidence(snap,"a",task,"off",{})
        assert not hit
        assert not retrieval.review(packet,[])["locations"]
        assert retrieval.review(packet,["receipt"])["locations"]
    with pytest.raises(RuntimeError):
        with retrieval.snapshot(tmp_path,{"other":"wrong"}.items()) as snap:
            raise RuntimeError("simulated interruption")
    with retrieval.snapshot(tmp_path,docs.items()) as snap:
        assert snap.reused
        assert retrieval.evidence(snap,"a",task,"off",{},lookup=True)==(packet,True)
        for ident,config in [("b",{}),("a",{"version":2})]:
            assert retrieval.evidence(snap,ident,task,"off",config,lookup=True)==(None,False)
    with retrieval.snapshot(tmp_path,docs.items(),revision="next") as snap:
        assert retrieval.evidence(snap,"a",task,"off",{},lookup=True)==(None,False)


def test_budget_and_overlapping_receipts(tmp_path):
    code="def total():\n    cost = 1\n    tax = 2\n    return cost + tax\n"
    (tmp_path/"bill.py").write_text(code)
    rows=[dict(file="bill.py",line=2,via="total")]
    ledger=retrieval.Ledger(tmp_path,"x","y")
    with retrieval.snapshot(tmp_path,(),paths=["bill.py"]) as snap:
        small=retrieval.source_view(snap,rows,"total",256)
        assert len(retrieval.render(small).encode())+1<=256 and small["omitted"]
        result=retrieval.source_view(snap,rows,"total",2048)
        assert result["source"][0]["text"]==code.rstrip()
        for start,end in [(1,2),(2,3)]:
            ledger.read("bill.py",start,end,confirm=snap.hashes["bill.py"])
        remainder=retrieval.source_view(snap,rows,"total",2048,ledger)
        assert [r["lines"] for r in remainder["source"]]==[[4,4]]


def test_mid_query_edit_rejected(tmp_path):
    file = tmp_path/"code"
    file.write_text("before")
    with pytest.raises(RuntimeError,match="source changed"):
        with retrieval.snapshot(tmp_path, (), paths=["code"]):
            file.write_text("after")
    with retrieval.snapshot(tmp_path, (), paths=["code"]) as snap:
        assert snap.docs["code"] == "after"


def test_instruction_stdout_in_legacy_encoding(tmp_path):
    import os
    from pathlib import Path
    import subprocess
    import sys

    text = "Plan → Act → Observe"
    (tmp_path / "guide").write_text(text, encoding="utf-8")
    # Exercise the real CLI entry point with its state isolated from the kit.
    code = ("from pathlib import Path; import common, retrieval; "
            "common.ROOT=Path.cwd(); retrieval.main()")
    result = subprocess.run([sys.executable, "-c", code, "--task", "one", "--session", "A",
                             "--instruction", "guide"], cwd=tmp_path, capture_output=True, check=True,
                            env=dict(os.environ, PYTHONIOENCODING="cp1252",
                                     PYTHONPATH=str(Path(retrieval.__file__).parent)))
    assert result.stdout.decode("utf-8").splitlines()[-1] == text


def test_windows_stamp_validates_record_and_closes_handle(monkeypatch):
    import struct

    closed = []
    record = [60, 2, 33, 42]

    def read(handle, code, arg, arglen, data, capacity, count, overlapped):
        assert code == 0x900EB
        struct.pack_into("<IH2xQ8xq", data, 0, *record)
        count._obj.value = 60
        return True

    monkeypatch.setattr(retrieval, "_windows_journal_api", lambda: (lambda *a: 7, read, closed.append))
    assert retrieval._windows_usn("file", 33) == 42
    assert retrieval._windows_usn("file", 34) is None
    for record in [(60, 2, 33, 0), (80, 3, 33, 42), (61, 2, 33, 42), (12, 2, 33, 42)]:
        assert retrieval._windows_usn("file", 33) is None
    assert closed == [7] * 6


def test_windows_warm_cache_strict_and_missing_journal(tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace

    monkeypatch.setattr(retrieval, "os", SimpleNamespace(name="nt"))
    names = [f"unit{i}" for i in range(10)]
    usns = {name: 100 + i for i, name in enumerate(names)}
    for name in names:
        (tmp_path / name).write_text("before")
    monkeypatch.setattr(retrieval, "_windows_usn", lambda p, ino: usns.get(p.name))
    reads, corpus = [], focus.corpus

    def record(root, paths):
        reads.extend(paths)
        return corpus(root, paths)

    def check(strict=False):
        reads.clear()
        with retrieval.snapshot(tmp_path, (), paths=names, strict=strict) as snap:
            return sorted(reads), snap.changed

    monkeypatch.setattr(focus, "corpus", record)
    assert check() == (names, names)
    assert check() == ([], [])
    assert check(strict=True) == (names, [])
    file = tmp_path / names[0]
    old = file.stat()
    file.write_text("edited")
    os.utime(file, ns=(old.st_atime_ns, old.st_mtime_ns))
    usns[file.name] += 1
    assert check() == ([file.name], [file.name])
    usns.clear()
    assert check() == (names, [])
    assert check() == (names, [])
    with pytest.raises(RuntimeError, match="source changed"):
        with retrieval.snapshot(tmp_path, (), paths=names):
            file.write_text("before")
            os.utime(file, ns=(old.st_atime_ns, old.st_mtime_ns))


def test_missing_journal_rechecks_graph(tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(retrieval, "os", SimpleNamespace(name="nt"))

    def denied(*args):
        raise OSError("unavailable")

    monkeypatch.setattr(retrieval, "_windows_usn", denied)
    path = tmp_path / "edges"
    path.write_bytes(b"{}")
    with retrieval.snapshot(tmp_path, (), graphs=[("", path)]) as snap:
        assert not snap.reused
    with pytest.raises(RuntimeError, match="graph changed"):
        with retrieval.snapshot(tmp_path, (), graphs=[("", path)]) as snap:
            assert snap.reused
            path.write_bytes(b" { }")


def test_host_warm_and_strict_source_reads(tmp_path, monkeypatch, capsys):
    names = [f"item{i}" for i in range(10)]
    for name in names:
        (tmp_path / name).write_text("original", encoding="utf-8")
    corpus, reads = focus.corpus, []

    def record(root, paths):
        reads.extend(paths)
        return corpus(root, paths)

    def snapshot(strict=False):
        reads.clear()
        with retrieval.snapshot(tmp_path, (), paths=names, strict=strict) as snap:
            return sorted(reads), snap.changed

    monkeypatch.setattr(focus, "corpus", record)
    assert snapshot() == (names, names)
    fallback = [p for p in names if not retrieval._stamp(tmp_path / p)]
    warm, changes = snapshot()
    assert warm == fallback and not changes
    strict, changes = snapshot(strict=True)
    assert strict == names and not changes
    with capsys.disabled():
        print(f"\nRetrieval source scans: warm {len(warm)}/10, strict {len(strict)}/10, "
              f"without change metadata {len(fallback)}/10", flush=True)
    # Replacing a file under the same name must invalidate the old observation.
    replacement = tmp_path / "incoming"
    replacement.write_text("replaced", encoding="utf-8")
    replacement.replace(tmp_path / names[0])
    assert snapshot()[1] == [names[0]]


def test_graph_direction_and_removal(tmp_path):
    graph = tmp_path/"edges.json"
    graph.write_text(json.dumps({"nodes":[dict(id=p,source_file=p,qualname="buildCart",source_location="L1")
                                          for p in ("a","b")],
                                  "links":[dict(source="a",target="b",relation="calls")]}))
    docs = {"a":"buildCart()", "b":"buildCart()"}
    with retrieval.snapshot(tmp_path,docs.items(),[("",graph)]) as snap:
        assert snap.edges["a"][0][-1] == "out:calls"
        assert snap.edges["b"][0][-1] == "in:calls"
    with retrieval.snapshot(tmp_path,docs.items()) as snap:
        assert not snap.edges["a"] and not snap.definitions["buildCart"]
