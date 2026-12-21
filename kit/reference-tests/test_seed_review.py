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
    monkeypatch.setattr(si, "settings", lambda: dict(si.DEFAULTS, review_strategy="experimental"))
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
    review = si.review_alternatives(hits, hit(0)["links"], set(), dict(si.DEFAULTS, review_strategy="experimental"), [])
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


def test_same_label_keeps_file_identity_and_never_expands_an_ambiguous_match(monkeypatch):
    docs = [hit(1), hit(2)]
    for folder, doc in zip(("users", "tasks"), docs):
        doc["links"][0].update(symbol="index.save", file=f"{folder}/index.ts", line=5)
    monkeypatch.setattr(si, "settings", lambda: si.DEFAULTS)
    monkeypatch.setattr(si, "search", lambda *a, **kw: docs)
    monkeypatch.setattr(si, "_loaded", lambda: (None, docs, {"model": "local"}, None))
    monkeypatch.setattr(si, "rel", lambda _: "graphs/semantic")
    candidates, _ = si.seed_search("save")
    assert [c["file"] for c in candidates] == ["users/index.ts", "tasks/index.ts"]
    syms = [common.Symbol("orders", c["file"], "save", "function", 5, 7) for c in candidates]
    index = type("Index", (), {"find": lambda self, label: syms})()
    assert manifest.candidate_symbols(index, candidates[1]) == syms[1:]
    assert not manifest.candidate_symbols(index, dict(candidates[0], line=12))
    assert not manifest.candidate_symbols(index, dict(candidates[0], file=None))


def test_ranked_file_family_needs_two_words_and_passes_admission():
    docs = [hit(i) for i in range(7)]
    for d, stem in zip(docs, ["OrderHistory", "OrderView", "OrderDetail", "OrderHistoryService",
                              "OrderHistoryRepo", "OrderHistoryHelper", "OrderHistoryMapper"]):
        d["links"][0]["file"] = stem + ".java"
    docs[3]["dense"] = 0.01
    result = si.review_alternatives(docs[2:], [d["links"][0] for d in docs[:2]], set(), dict(si.DEFAULTS, review_strategy="experimental"), [])
    assert [r["file"] for r in result] == ["OrderHistoryRepo.java", "OrderHistoryHelper.java", "OrderHistoryMapper.java"]


def test_graph_leads_use_exact_files_and_share_existing_budget():
    api = dict(id="a", service="api", location="Orders.java:13", operation_id="Orders.save", source="code")
    edge = dict(type="rest", source="ui", api="a", client="submit", location="ui/index.ts:6", evidence=["static"])
    row = dict(service="db", statement="org.OrderMapper.update", method_file="OrderMapper.java",
               location="OrderMapper.xml#update")
    g = dict(apis=[api], edges=[edge], mapper_statements=[row])
    client = dict(service="ui", file="ui/index.ts", symbol="index.submit")
    server = dict(service="api", file="Orders.java", symbol="Orders.save")
    mapper = dict(service="db", file="OrderMapper.java", symbol="OrderMapper.update")
    assert not manifest.linked_review(g, [dict(client, file="other/index.ts")], [], [])
    assert manifest.linked_review(g, [server], [], [])[0]["line"] == 6
    previous = [{"file": f"{i}.java"} for i in range(5)]
    result = manifest.linked_review(g, [client, mapper], [], previous)
    assert len(result) == 5 and [r["file"] for r in result[:2]] == ["Orders.java", "OrderMapper.xml"]
    assert not manifest.linked_review(g, [client, server], [], [])
    row["method_file"] = None
    edge["evidence"] = ["runtime"]
    assert not manifest.linked_review(g, [client, mapper], [], [])


def test_conflicting_phrase_blocks_only_uncorroborated_word_matches():
    seed = common.Symbol("web", "Catalog.java", "Catalog.list", "method", 1, 2)
    evidence = {"matched": "task word 'listing'"}
    seeds = dict(symbols=[seed], evidence=[evidence], identifiers=[], local_identifiers=[])
    hits = [dict(file=f"{i}.java", rank=i, symbol=f"OrderHistory.find{i}", via="code query")
            for i in range(3)]
    words = ["order", "history", "listing"]
    assert manifest.weak_seed_conflict(seeds, hits, words)
    assert not manifest.weak_seed_conflict(seeds, hits, ["history"])
    assert not manifest.weak_seed_conflict(seeds, [hits[0]] * 3, words)
    assert not manifest.weak_seed_conflict(seeds, hits + [dict(hits[0], file=seed.file)], words)
    assert not manifest.weak_seed_conflict(dict(seeds, identifiers=["list"]), hits, words)
    assert not manifest.weak_seed_conflict(dict(seeds, evidence=[{"matched": "task API /catalog"}]), hits, words)


def test_ranked_default_keeps_order_in_one_service_and_skips_call_scan(monkeypatch):
    docs = [hit(i) for i in range(10)]
    docs[2]["dense"] = 0.01
    monkeypatch.setattr(si, "settings", lambda: si.DEFAULTS)
    monkeypatch.setattr(si, "search", lambda *a, **kw: docs)
    monkeypatch.setattr(si, "_loaded", lambda: (None, docs, {"model": "test"}, None))
    monkeypatch.setattr(si, "rel", lambda _: "graphs/semantic")
    monkeypatch.setattr(si, "call_peers", lambda *a: 1 / 0)
    candidates, trace = si.seed_search("save", k=1)
    assert len(candidates) == 1
    assert [r["file"] for r in trace["review_only"]] == ["1.java", "3.java", "4.java", "5.java", "6.java"]


def test_method_and_literal_path_beat_template_and_honor_numeric_constraints():
    routes = [("one", ("DELETE", "/orders/{id:[0-9]+}")), ("all", ("DELETE", "/orders/all")),
              ("view", ("GET", "/orders/all")), ("other", ("DELETE", "/orders/{code}"))]
    assert manifest.route_matches(routes, "DELETE", "/orders/all") == ["all"]
    assert manifest.route_matches(routes, "DELETE", "/orders/code") == ["other"]
    assert manifest.route_matches(routes, "DELETE", "/orders/5") == ["one", "other"]
    assert manifest.route_matches(routes, "", "/orders/all") == ["all", "view"]


def test_shadow_decision_does_not_mutate_seeds_and_logs_thresholds():
    import pytest
    seed = common.Symbol("web", "Catalog.java", "Catalog.list", "method", 1, 2)
    seeds = dict(symbols=[seed], evidence=[{"matched": "task word 'listing'"}], identifiers=[], local_identifiers=[])
    hits = [dict(file=f"{i}.java", rank=i, symbol=f"OrderHistory.find{i}", via="code query") for i in range(3)]
    args = seeds, hits, ["order", "history", "listing"]
    assert manifest.guard_decision({}, *args) == dict(fired=True, mode="shadow", hits=3, files=2, terms=2)
    assert not manifest.guard_decision({"guard_hits": 4}, *args)["fired"]
    assert not manifest.guard_decision({"weak_seed_guard": "disabled"}, *args)["fired"]
    assert manifest.guard_decision({"weak_seed_guard": "block"}, *args)["mode"] == "block"
    assert seeds["symbols"] == [seed]
    for bad in ({"guard_terms": 1}, {"guard_hits": 2, "guard_files": 3}, {"weak_seed_guard": "ignore"}):
        with pytest.raises(ValueError):
            manifest.guard_decision(bad, *args)


def test_exact_standalone_route_or_qualified_name_precedes_fuzzy_ranking(monkeypatch):
    named = hit(2, score=0.01)
    named["links"][0]["symbol"] = "Orders.list"
    route = dict(named, type="api", title="orders:GET /orders")
    monkeypatch.setattr(si, "settings", lambda: si.DEFAULTS)
    monkeypatch.setattr(si, "_loaded", lambda: (None, [], {"model": "fake"}, None))
    monkeypatch.setattr(si, "rel", lambda _: "graphs/semantic")
    for q, h in [("GET /orders", route), ("Orders.list()", named)]:
        monkeypatch.setattr(si, "search", lambda *a, **kw: [hit(1), h])
        result, trace = si.seed_search(q, k=1)
        assert result[0]["symbol"] == "Orders.list" and result[0]["admitted_by"] == "exact"
        assert si.seed_search("change listing", k=1, expansions=[q])[0][0]["symbol"] == "process1"


def test_lookup_maps_preserve_overloads_nested_classes_and_line_endings(tmp_path, monkeypatch):
    source = "class Parent:\n    class Child:\n        def read(self): pass\n        def read(self, key): pass\n"
    (tmp_path / "left.py").write_bytes(source.replace("\n", "\r\n").encode())
    (tmp_path / "right.py").write_bytes(source.encode())
    monkeypatch.setattr(common, "ROOT", tmp_path)
    monkeypatch.setattr(common, "registry", lambda: {"svc": {"path": "."}})
    index = common.SymbolIndex("svc")
    assert index.texts["left.py"] == index.texts["right.py"] == source
    expected = [s for s in index.symbols if s.name == "read"]
    assert len(expected) == 4
    assert index.find("read()") == expected
    assert index.find("Parent.Child.read") == expected
    assert [s.start for s in index.find("left.Parent.Child.read")] == [3, 4]
    assert index.enclosing("left.py", 4).start == 4
    assert index.for_graph_node("left.py", {"label": "read", "source_location": "L4"}).start == 4


def test_inferred_path_is_visible_and_trial_only_limits_next_hop(monkeypatch, tmp_path):
    folder = tmp_path / "graphify-out"
    folder.mkdir()
    (folder / "graph.json").touch()
    symbols = {name: common.Symbol("s", name+".py", name, "function", 1, 2) for name in "abc"}
    links = [{"source":"b", "target":"a", "relation":"calls", "confidence":"INFERRED",
              "confidence_score":0.6, "_origin":"ast"},
             {"source":"c", "target":"b", "relation":"calls", "confidence":"EXTRACTED"}]
    monkeypatch.setattr(manifest, "service_dir", lambda _: tmp_path)
    monkeypatch.setattr(manifest, "mapped_graph", lambda *_: ({"links":links}, symbols))
    args = ("s", [symbols["a"]], 3)
    paths = manifest.graph_dependents(*args)
    assert len(paths) == 2 and "INFERRED 0.6 via ast" in paths[symbols["b"].key][2]
    assert list(manifest.graph_dependents(*args, trial_limit_weak=True)) == [symbols["b"].key]


def test_boundary_alone_cannot_establish_complete_consumers(tmp_path,monkeypatch):
    import json
    monkeypatch.setattr(manifest,"ROOT",tmp_path)
    p = tmp_path/"inventory.json"
    def check():
        p.write_text(json.dumps(doc))
        return manifest.external_catalog_state(p.name, ["api"], {"services":{"api":{}}}, ["api"])
    doc = {"boundary":"test"}
    assert check()["status"]=="not_verified"
    doc.update(owner="ops",complete=True,as_of="2019-01-01",expires="2999-01-01",consumers=[],
               channels=["api","event","configuration","native","third_party","data"])
    assert check()["status"]=="verified"
    doc["consumers"].append(dict(owner="mobile",critical=True,consumer="ios",provider="api",
                                 channel="native",evidence="catalog-42"))
    assert check()["gaps"][0]["critical"]
    doc["expires"]="2020-01-01"
    assert check()["status"]=="not_verified"
