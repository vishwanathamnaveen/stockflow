"""Enrichment must preserve identities and freshness when sharing batch work."""
import json
from functools import lru_cache
from types import SimpleNamespace

import common
import enrich_graph as eg


def test_ordered_prefixes_are_scoped_to_one_inspection(tmp_path, monkeypatch):
    paths = {"root": "", "first": "src/", "nested": "src/orders/"}
    calls = []
    monkeypatch.setattr(eg, "registry", lambda: paths)
    monkeypatch.setattr(eg, "service_prefix", lambda key: calls.append(key) or paths[key])
    monkeypatch.setattr(eg, "COMMON", tmp_path / "shared")
    monkeypatch.setattr(eg, "rel", lambda p: p.name)
    with common.inspection():
        for _ in range(10):
            assert eg._service_of("src/orders/read") == "first"
            assert eg._service_of("src2/other") == "root"
            assert eg._service_of("shared/other") == "common"
        assert calls == list(paths)
    del paths["first"], paths["root"]
    with common.inspection():
        assert eg._service_of("src/orders/read") == "nested"
        assert eg._service_of("src2/other") is None


def test_topic_digest_preserves_duplicates_but_symbol_topics_are_unique(tmp_path, monkeypatch):
    monkeypatch.setattr(eg, "GRAPHS", tmp_path)
    monkeypatch.setattr(eg, "service_dir", lambda _: tmp_path)
    monkeypatch.setattr(eg, "business_rules", lambda: [])
    monkeypatch.setattr(eg, "service_excludes", lambda _: [])
    monkeypatch.setattr(eg, "source_files", lambda *a, **kw: [])
    path = tmp_path / "service-graph.json"
    edges = [dict(type="publishes", source="shop", target="topic:" + t, symbol="logic.read")
             for t in ("z", "a", "z")]
    duplicates = sorted((e["target"], e["symbol"]) for e in edges)
    edges += [dict(edges[0], source="other"), dict(edges[0], type="rest"), dict(edges[0], symbol=None)]
    path.write_text(json.dumps({"edges": edges}), encoding="utf-8")
    original, reads = eg.load_json, []
    monkeypatch.setattr(eg, "load_json", lambda p: reads.append(p) or original(p))
    with common.inspection():
        assert eg._publications()[1]["shop", "logic.read"] == ["a", "z"]
        stamp = eg.enrichment_inputs("shop", include_local=False)
        assert stamp["publishes"] == common.data_digest(duplicates)
        assert eg.enrichment_inputs("other", include_local=False)["publishes"] != stamp["publishes"]
        assert reads == [path]
    path.write_text('{"edges":[]}', encoding="utf-8")
    with common.inspection():
        assert eg._publications() == ({}, {})


def test_service_and_overall_share_facts_but_not_rationale_or_stale_source(tmp_path, monkeypatch, capsys):
    root = tmp_path.resolve()
    shop = root / "shop"
    source = shop / "logic.py"
    for base, file, note in [(shop, "logic.py", "local"), (root, "shop\\logic.py", "global")]:
        folder = base / "graphify-out"
        folder.mkdir(parents=True)
        nodes = [dict(id=i, label="read", source_file=file, source_location=f"L{i}", file_type="code")
                 for i in (1, 2)]
        nodes.append(dict(id=3, label=note))
        graph = dict(nodes=nodes, links=[dict(source=3, target=1, relation="rationale_for")])
        (folder / "graph.json").write_text(json.dumps(graph), encoding="utf-8")
    source.write_text("first\nsecond\n", encoding="utf-8")

    @lru_cache
    def index(service):
        symbols = [common.Symbol(service, "shop/logic.py", "read", "function", i, i)
                   for i in (1, 2)]
        return SimpleNamespace(module_docs={}, texts={"shop/logic.py": source.read_text(encoding="utf-8")},
                               for_graph_node=lambda file, node: symbols[node["id"] - 1])

    for name, value in dict(ROOT=root, GRAPHS=root / "graphs", COMMON=None, PROGRESS_NODES=2,
                            code_targets=lambda: ["shop"], registry=lambda: {"shop": {}},
                            service_dir=lambda _: shop, service_prefix=lambda _: "shop/",
                            symbol_index=index, source_state=lambda: {"base_commit": "abc"},
                            handler_topics=lambda _: {"sale": "read", "item": "read"},
                            business_rules=lambda: [], build_config=lambda: {},
                            build_config_hash=lambda: "cfg", source_hashes=lambda _: {},
                            service_excludes=lambda _: [], source_files=lambda *a, **kw: []).items():
        monkeypatch.setattr(eg, name, value)
    monkeypatch.setattr(eg.sys, "argv", ["enrich_graph.py"])
    original, calls = eg.enrich_symbol, []
    monkeypatch.setattr(eg, "enrich_symbol", lambda sym, ctx: calls.append(sym.start) or original(sym, ctx))
    assert eg.main() == 0
    assert calls == [1, 2]
    report = capsys.readouterr().out
    assert "Indexing symbols" in report and "overall  mapping node 2/3" in report and "writing 3 nodes" in report
    for base, note in ((shop, "local"), (root, "global")):
        graph = json.loads((base / "graphify-out/graph.json").read_bytes())
        one, two, _ = graph["nodes"]
        assert one["docstring"] == note and one["handles"] == ["item", "sale"]
        assert one["embedding_text"].endswith("first") and two["embedding_text"].endswith("second")
        assert graph["graph"]["context_enrichment"]["commit"] == "abc"
    source.write_text("third\nsecond\n", encoding="utf-8")
    assert eg.main() == 0
    assert calls == [1, 2, 1, 2]
    current = json.loads((root / "graphify-out/graph.json").read_bytes())
    assert current["nodes"][0]["embedding_text"].endswith("third")
