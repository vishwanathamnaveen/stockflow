"""Offline regressions for Graphify lookup, candidate review and service disagreements."""
import common
import manifest
import semantic_index as si


def hit(i, service="orders", score=0.8, call=".normalize()"):
    return {"id": str(i), "title": f"{service}:process{i}", "type": "code", "service": service,
            "dense": score, "bm25": 1, "fused": 1, "text": f"method process{i}\nCode: x{call}",
            "links": [{"service": service, "symbol": f"process{i}", "file": f"{i}.java",
                       "line": i + 1, "graph_node": str(i)}]}


def test_review_does_not_consume_another_query_or_promote_peers(monkeypatch):
    docs = [hit(0), hit(1, "billing", score=0.1), hit(2, "delivery", call=".other()")]
    calls = []
    monkeypatch.setattr(si, "settings", lambda: si.DEFAULTS)
    monkeypatch.setattr(si, "search", lambda *a, **kw: calls.append(kw) or [docs[0], docs[2]])
    monkeypatch.setattr(si, "_loaded", lambda: (None, docs, {"model": "fake"}, None))
    monkeypatch.setattr(si, "rel", lambda _: "graphs/semantic")
    candidates, trace = si.seed_search("normalize reference", k=1)
    assert len(calls) == 1
    assert [c["symbol"] for c in candidates] == ["process0"]
    assert candidates[0]["line"] == 1
    assert [c["symbol"] for c in trace["review_only"]] == ["process1", "process2"]
    assert trace["review_only"][0]["call"] == ".normalize()"
    assert "text" not in str(trace["review_only"])
    assert len(trace["hits"]) == 1


def test_call_peers_ignore_class_summaries_same_file_and_common_calls():
    docs = [hit(i) for i in range(7)]
    assert si.call_peers(docs, "0", {"0.java"}) == []
    docs[1]["text"] = "class X\nCode: x.normalize()"
    docs[2]["links"][0]["file"] = "0.java"
    assert [p["file"] for p in si.call_peers(docs, "0", {"0.java"})] == ["3.java", "4.java", "5.java"]
    assert si.call_peers(docs, "missing", set()) == []


def test_fused_alternatives_are_bounded_and_obey_admission():
    hits = [hit(1, score=0.01), dict(hit(2), type="config"), hit(3), hit(3), hit(4)]
    hits += [hit(i, str(i)) for i in range(5, 15)]
    review = si.review_alternatives(hits, hit(0)["links"], set(), si.DEFAULTS, [])
    assert [c["file"] for c in review] == ["3.java", "5.java", "6.java", "7.java", "8.java"]


def test_service_conflict_needs_weak_names_and_three_independent_code_hits():
    weak = {"identifiers": [], "evidence": [{"matched": "task word 'parsing'"}]}
    top = [dict(service="datasource", rank=i, file=f"{i}.java", via="code datasource:X") for i in range(3)]
    assert manifest.competing_service("shared", weak, top) == "datasource"
    assert not manifest.competing_service("datasource", weak, top)
    assert not manifest.competing_service("shared", dict(weak, identifiers=["parse"]), top)
    assert not manifest.competing_service("shared", dict(weak, evidence=[{"matched": "exact"}]), top)
    assert not manifest.competing_service("shared", weak, [top[0]] * 3)
    assert not manifest.competing_service("shared", weak, top[:2] + [dict(top[2], via="rule X")])
    assert not manifest.competing_service("shared", weak, top[:2] + [dict(top[2], service="third")])


def test_graph_lookup_preserves_same_name_line_resolution(monkeypatch, tmp_path):
    (tmp_path / "sample.py").write_text("class A:\n    def read(self): pass\nclass B:\n    def read(self): pass\n")
    monkeypatch.setattr(common, "ROOT", tmp_path)
    monkeypatch.setattr(common, "registry", lambda: {"svc": {"path": "."}})
    index = common.SymbolIndex("svc")
    assert index.for_graph_node("sample.py", {"label": "read()"}).qualname == "A.read"
    assert index.for_graph_node("sample.py", {"label": "read()", "source_location": "L4"}).qualname == "B.read"
    assert not index.for_graph_node("other.py", {"label": "read()"})
