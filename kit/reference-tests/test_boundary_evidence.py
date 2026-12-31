"""Bounded cross-service evidence, using independent, synthetic operations."""
import json
from types import SimpleNamespace

import boundary_evidence
from common import Symbol
import evidence_review
import focus
import manifest
import retrieval


def test_retain_alternate_operations_once_without_scope_expansion(tmp_path):
    docs = {"job": "collect()\nrefund()\ncharge()\nflush()", "other": "dispatch()"}
    rows = [dict(file="job", line=i, via=name, evidence=["semantic"]) for i, name in
            [(1, "collect"), (2, "refund"), (3, "charge"), (3, "charge"), (4, "flush")]]
    rows.append(dict(file="other", line=1, via="dispatch", evidence=["semantic"]))
    packet = focus.packet({}, rows, 2)
    assert [r["file"] for r in packet["review"]] == ["job", "other"]
    assert [r["line"] for r in packet["review"][0]["alternates"]] == [2, 3]
    bundle = dict(rows=packet["review"], digest="d", epoch="e", search="semantic")
    m = dict(files=["job"], services=dict(primary="batch"), edit_candidates=["job"],
             dependencies=dict(direct=[dict(file="job", lines="2-2", symbol="refund")]))
    with retrieval.snapshot(tmp_path, docs.items()) as snap:
        kept = evidence_review.retain(m, bundle, dict(acceptance=["approve"]), snap.hashes)
        assert "L2 refund" in "\n".join(evidence_review.summary(kept))
        assert len(kept["candidates"]) == 2 and not kept["candidates"][1]["in_scope"]
        assert [r["line"] for r in retrieval.review(bundle, m["files"])["locations"]] == [1, 2, 3]
        assert len(focus.compact(packet["review"], snap.docs, "semantic")["review"]) == 4
    assert m["files"] == ["job"] and m["edit_candidates"] == ["job"]


def _graph(tmp_path, sites):
    graph = tmp_path / "g"
    graph.write_text(json.dumps(dict(nodes=[
        dict(id=str(i), source_file=path, qualname=name, source_location=f"L{n}")
        for i, (path, name, n) in enumerate(sites)])))
    return [("", graph)]


def test_same_file_overloads_visible_and_conditional(tmp_path):
    file = "invoice.py"
    docs = {file: "def refundOrder(a):\n    pass\n\ndef refundOrder(a,b):\n    pass"}
    graphs = _graph(tmp_path, [(file,"refundOrder",n) for n in (1,4)])
    with retrieval.snapshot(tmp_path, docs.items(), graphs) as snap:
        retrieval.configure(snap, tmp_path, [])
        assert snap.provider.resolve("refundOrder") == [(file,1), (file,4)]
        task = dict(intent="refund order", surface="invoice", query="refund order")
        rows, _ = focus.shortlist(snap, task, "off")
        assert [r["line"] for r in focus.locations(rows)] == [1, 4]
        assert retrieval._gap(snap, rows) == "ambiguous definition"
        source = retrieval.source_view(snap, rows, "refundOrder", 4096)
        assert [r["lines"] for r in source["source"]] == [[1,2],[4,5]]


def test_covered_implementations_and_test_doubles_skip_optional_index(tmp_path):
    docs = {p:"postParcel()" for p in ["front","worker","tests/double"]}
    graphs = _graph(tmp_path, [(p,"postParcel",1) for p in docs])
    rows = [dict(file=p, via="postParcel", line=1, evidence=["operation:postParcel"])
            for p in ("front", "worker")]
    with retrieval.snapshot(tmp_path, docs.items(), graphs) as snap:
        assert retrieval._gap(snap, rows) is None
        assert retrieval._gap(snap, rows[:1]) == "ambiguous definition"


def test_exchange_requires_source_backed_sibling_and_unique_definition(tmp_path):
    docs = {"front": "handle(DelayedBillingNotice)",
            "DelayedBillingNotice": "DelayedBillingNotice",
            "DelayedBillingNoticeSender": "send(DelayedBillingNotice)",
            "DelayedBillingNoticeLogger": "unrelated()"}
    task = dict(intent="delayed billing notice", surface="front")
    def peers(snap):
        return {p for p, _, _, _ in focus._crossings(snap, task, ["front"], {"front": (1,1,"")},
                                                     {"front": {"query"}})}
    key = "DelayedBillingNotice"
    graph = _graph(tmp_path, [(key,key,1)])
    with retrieval.snapshot(tmp_path, docs.items(), graph) as snap:
        assert peers(snap) == {key, key+"Sender"}
    docs["rival"] = key
    graph = _graph(tmp_path, [(key,key,1), ("rival",key,1)])
    with retrieval.snapshot(tmp_path, docs.items(), graph) as snap:
        assert not peers(snap)


def test_named_import_alias_and_wrapper_skip_unused_and_shadowed():
    file = "lib/cart/index.ts"
    index = SimpleNamespace(texts={
        file: "export function placeCart() {\n return send()\n}",
        "views/wrap.ts": "import {\n placeCart as submit\n} from '../lib/cart'\nexport function post() { submit() }",
        "views/page.ts": "import {post} from './wrap'\npost()",
        "views/comment.ts": "import {placeCart} from '../lib/cart'\n// placeCart()",
        "views/test.ts": "import {placeCart} from '../lib/cart'\nconst debug = 'placeCart()'",
        "views/other.ts": "import {placeCart} from '../lib/cart'\nfunction f(placeCart: any){placeCart()}",
    }, enclosing=lambda p,n: SimpleNamespace(name="placeCart" if p==file else "post", kind="function"))
    matches = list(boundary_evidence.consumers(index, file, 2))
    assert [(r["file"],r["line"],r["depth"]) for r in matches] == [("views/wrap.ts",4,1), ("views/page.ts",2,2)]
    index.texts["lib/cart.ts"] = "export function placeCart() {}"
    assert not list(manifest.client_importers(index, file, 2))


def test_bound_imports_across_adapters():
    file = "billing/client.py"
    idx = SimpleNamespace(texts={file: "def charge(): pass",
        "shop/checkout.py": "from billing.client import charge as submit\nsubmit()",
        "shop/report.py": "from billing.client import charge\n# charge()",
        "shop/unrelated.py": "from another.client import charge\ncharge()",
        "shop/masked.py": "from billing.client import charge\ndef run(charge): charge()"},
        enclosing=lambda *args: SimpleNamespace(name="charge",kind="function"))
    assert list(manifest.client_importers(idx,file,1)) == ["shop/checkout.py"]


def test_route_storage_rejects_ambiguous_and_wrong_scope(monkeypatch):
    route = Symbol("checkout","api","submit","function",1,4,route=("POST","/cart"))
    store = Symbol("checkout","storage","persist","function",7,10)
    sql = dict(symbol=store.label(), relation="writes_table", object="sales.cart", location="storage:9")
    uses = [sql, dict(sql, location="storage:11"), dict(sql, location="another/storage:9")]
    monkeypatch.setattr(manifest, "call_chain", lambda *args: {"store": (store,1,route.label())})
    check = manifest.check_entry_links({"edges":[]},route,2,uses)
    assert len(check["storage_paths"]) == 1
    path = check["storage_paths"][0]
    assert path["route"] == "checkout:POST /cart" and path["source"] == "storage:9"
    assert path["object"] == "sales.cart"
    assert not boundary_evidence.storage_paths(path["route"], [store,store], [], [], uses)


def test_storage_preserves_qualified_binding_and_uncertainty():
    service = Symbol("orders","core","apply","function",3,5)
    row = dict(service="store",statement="store.Writer.commit",method_file="writer",
               location="mapped#commit",writes=["sales.cart"],issues=["dynamic column"])
    link = dict(row,caller=service.label())
    def run(*statements):
        return boundary_evidence.storage_paths("checkout:POST /cart",[service],statements,[link],[])
    paths=run(row)
    assert len(paths) == 1 and paths[0]["issues"] == ["dynamic column"]
    assert paths[0]["source"] == "core:3" and paths[0]["object"] == "sales.cart"
    assert not run(row,row) and not run(dict(row,service="another"))
    assert not run(dict(row,method_file="other"))
