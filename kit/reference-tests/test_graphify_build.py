"""Graph builds through graphify: incremental updates, the [sql] grammar, graphify's wiki export, .sql freshness."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve()
for _scripts in (_HERE.parents[1] / "scripts", _HERE.parents[3] / "scripts"):   # kit source / installed app
    if (_scripts / "graphify_all.py").exists():
        sys.path.insert(0, str(_scripts))
        break

import common  # noqa: E402
import graphify_all  # noqa: E402


def stamp_graph(directory: Path, version) -> None:
    out = directory / "graphify-out"
    out.mkdir(parents=True, exist_ok=True)
    enrichment = {} if version is None else {"context_enrichment": {"version": version}}
    (out / "graph.json").write_text(json.dumps({"graph": enrichment, "nodes": [], "links": []}), encoding="utf-8")


def commands(steps):
    return [cmd[1:3] for cmd in steps]


def test_g1_incremental_only_for_a_graph_built_by_this_engine_version(tmp_path):
    assert not graphify_all.incremental(tmp_path, full=False)                       # no graph: first build
    stamp_graph(tmp_path, common.CONTEXT_ENGINE_VERSION - 1)
    assert not graphify_all.incremental(tmp_path, full=False)                       # engine upgrade: full
    stamp_graph(tmp_path, common.CONTEXT_ENGINE_VERSION)
    assert graphify_all.incremental(tmp_path, full=False)
    assert not graphify_all.incremental(tmp_path, full=True)                        # --full / --label
    (tmp_path / "graphify-out" / "graph.json").write_text("{not json", encoding="utf-8")
    assert not graphify_all.incremental(tmp_path, full=False)                       # unreadable: full


def test_g2_update_replaces_extract_and_clustering():
    steps, optional = graphify_all.steps_for("graphify", "orders", update=True, label=False, backend="claude-cli")
    assert steps[0] == ["graphify", "update", ".", "--force"]
    assert ["extract", "."] not in commands(steps) and ["cluster-only", "."] not in commands(steps)
    full, _ = graphify_all.steps_for("graphify", "orders", update=False, label=False, backend="claude-cli")
    assert commands(full)[:2] == [["extract", "."], ["cluster-only", "."]]
    assert "--no-label" in full[1]                                                  # never an LLM unless --label
    # `update` reads Markdown headings that `extract --code-only` skips: the extraction records these excludes and
    # every later update re-applies them, so incremental and full builds hold the same nodes
    assert all(f"--exclude {p}" in " ".join(full[0]) for p in ("*.md", "*.mdx", "*.qmd", "*.skill"))
    labelled, _ = graphify_all.steps_for("graphify", "orders", update=False, label=True, backend="claude-cli")
    assert "--backend=claude-cli" in labelled[1]


def test_g3_enrichment_and_names_are_required_viewers_and_wiki_are_optional():
    steps, optional = graphify_all.steps_for("graphify", "orders", update=True, label=False, backend="claude-cli")
    required = [cmd for i, cmd in enumerate(steps) if i not in optional]
    assert [Path(c[1]).name for c in required if c[0] == sys.executable] == ["enrich_graph.py", "community_names.py"]
    wiki = [cmd for cmd in steps if cmd[1:3] == ["export", "wiki"]]
    assert len(wiki) == 1 and steps.index(wiki[0]) in optional
    assert "--labels" in wiki[0]                                                   # the kit's community names
    assert steps.index(wiki[0]) > max(i for i, c in enumerate(steps) if i not in optional)


def test_g4_sql_files_count_for_graph_freshness(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "code_targets", lambda: [])
    (tmp_path / "db").mkdir()
    (tmp_path / "db" / "V1__orders.sql").write_text("CREATE TABLE orders (id BIGINT PRIMARY KEY);", encoding="utf-8")
    (tmp_path / "App.java").write_text("class App {}", encoding="utf-8")
    hashes = common.source_hashes(tmp_path)
    assert set(hashes) == {"db/V1__orders.sql", "App.java"}
    assert [p.name for p in common.source_files(tmp_path)] == ["App.java"]        # adapters never parse SQL
    before = hashes["db/V1__orders.sql"]
    (tmp_path / "db" / "V1__orders.sql").write_text("CREATE TABLE orders (id BIGINT, note TEXT);", encoding="utf-8")
    assert common.source_hashes(tmp_path)["db/V1__orders.sql"] != before         # a schema edit makes the graph stale


def test_g5_missing_sql_grammar_is_reported_not_silent(tmp_path, monkeypatch):
    (tmp_path / "db").mkdir()
    (tmp_path / "db" / "schema.sql").write_text("CREATE TABLE t (id INT);", encoding="utf-8")
    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    (tmp_path / "node_modules" / "pkg" / "seed.sql").write_text("SELECT 1;", encoding="utf-8")
    monkeypatch.setattr(graphify_all.importlib.util, "find_spec", lambda name: None)
    assert graphify_all.sql_files_without_grammar(tmp_path) == 1                   # node_modules is never walked
    monkeypatch.setattr(graphify_all.importlib.util, "find_spec", lambda name: object())
    assert graphify_all.sql_files_without_grammar(tmp_path) == 0


@pytest.mark.skipif(not __import__("importlib").util.find_spec("tree_sitter_sql"), reason="tree-sitter-sql not installed")
def test_g6_graphify_sql_extractor_yields_tables_foreign_keys_and_reads(tmp_path):
    from graphify.extractors.sql import extract_sql
    path = tmp_path / "V1__schema.sql"
    path.write_text("CREATE TABLE customer (id BIGINT PRIMARY KEY);\n"
                    "CREATE TABLE orders (id BIGINT PRIMARY KEY, customer_id BIGINT REFERENCES customer(id));\n"
                    "CREATE VIEW big_orders AS SELECT o.id FROM orders o;\n", encoding="utf-8")
    out = extract_sql(path)
    label = {n["id"]: n["label"] for n in out["nodes"]}
    edges = {(label[e["source"]], e["relation"], label[e["target"]]) for e in out["edges"] if e["relation"] != "contains"}
    assert ("orders", "references", "customer") in edges
    assert ("big_orders", "reads_from", "orders") in edges


@pytest.mark.skipif(not __import__("importlib").util.find_spec("tree_sitter_sql"), reason="tree-sitter-sql not installed")
def test_g7_graphify_links_tsql_procedures_and_triggers_to_tables(tmp_path):
    from graphify.extractors.sql import extract_sql
    path = tmp_path / "close_order.sql"
    path.write_text("CREATE PROCEDURE [dbo].[usp_CloseOrder] @OrderId BIGINT\nAS\nBEGIN\n"
                    "  UPDATE orders SET status = 'CLOSED' WHERE id = @OrderId;\n"
                    "  INSERT INTO order_audit (order_id) SELECT id FROM orders WHERE id = @OrderId;\nEND\nGO\n"
                    "CREATE TRIGGER trg_line_audit ON order_line AFTER INSERT AS BEGIN SELECT 1 END\nGO\n",
                    encoding="utf-8")
    out = extract_sql(path)
    label = {n["id"]: n["label"] for n in out["nodes"]}
    edges = {(label.get(e["source"]), e["relation"], label.get(e["target"], e["target"])) for e in out["edges"]
             if e["relation"] != "contains"}
    relations = {(a, r) for a, r, _ in edges}
    assert ("dbo.usp_CloseOrder()", "writes_to") in relations                      # graphify >= 0.9.130
    assert ("trg_line_audit", "triggers") in relations


def write_graph(directory: Path, nodes, links) -> None:
    out = directory / "graphify-out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "graph.json").write_text(json.dumps({"graph": {}, "nodes": nodes, "links": links}), encoding="utf-8")


def sql_node(node_id, label, file, line):
    return {"id": node_id, "label": label, "source_file": file, "source_location": f"L{line}" if line else None}


def test_g8_sql_catalog_joins_tables_to_the_sql_that_uses_them(tmp_path, monkeypatch):
    # the shape graphify 0.9.130 writes: SQL objects are plain nodes (no kind), the relation tells them apart
    service = tmp_path / "orders"
    write_graph(service, [sql_node("f", "V1__schema.sql", "db/V1__schema.sql", None),
                          sql_node("t1", "orders", "db/V1__schema.sql", 1),
                          sql_node("t2", "order_line", "db/V1__schema.sql", 5),
                          sql_node("v", "open_orders", "db/V1__schema.sql", 9),
                          sql_node("i", "idx_orders_status", "db/V1__schema.sql", 11),
                          sql_node("p", "dbo.usp_CloseOrder()", "db/procs.sql", 1),
                          sql_node("g", "trg_line_audit", "db/procs.sql", 8),
                          sql_node("j", "OrderEntity", "src/OrderEntity.java", 3)],
                [{"source": "f", "target": "t1", "relation": "contains"},
                 {"source": "t2", "target": "t1", "relation": "references"},
                 {"source": "v", "target": "t1", "relation": "reads_from"},
                 {"source": "i", "target": "t1", "relation": "indexes"},
                 {"source": "p", "target": "t1", "relation": "writes_to"},
                 {"source": "g", "target": "t2", "relation": "triggers"},
                 {"source": "j", "target": "t1", "relation": "references"}])           # not SQL: ignored
    write_graph(tmp_path, [sql_node("t1", "orders", "orders/db/V1__schema.sql", 1)], [])   # overall graph: same table
    monkeypatch.setattr(common, "ROOT", tmp_path)
    monkeypatch.setattr(common, "code_targets", lambda: ["orders"])
    monkeypatch.setattr(common, "service_dir", lambda name: service)
    common.sql_catalog.cache_clear()
    try:
        catalog = common.sql_catalog()
        assert {k: [o["kind"] for o in v] for k, v in catalog.items()} == {
            "orders": ["table"], "order_line": ["table"], "open_orders": ["view"], "idx_orders_status": ["index"],
            "usp_closeorder": ["routine"], "trg_line_audit": ["trigger"]}                 # one entry per definition
        assert common.sql_table("[dbo].[ORDERS]") == {                                  # case, brackets, schema
            "defined_in": ["orders/db/V1__schema.sql:1"],
            "sql_used_by": ["dbo.usp_CloseOrder() writes_to", "idx_orders_status indexes", "open_orders reads_from",
                            "order_line references"]}
        assert common.sql_table("order_line")["sql_used_by"] == ["trg_line_audit triggers"]
        assert common.sql_table("customer") == {"defined_in": [], "sql_used_by": []}   # DDL not in the repo: unknown
    finally:
        common.sql_catalog.cache_clear()


class _Index:
    """Stand-in for SymbolIndex: file texts, and every line belongs to one method named after the file."""
    def __init__(self, texts):
        self.texts = texts

    def enclosing(self, file, line):
        return type("Sym", (), {"label": lambda self: f"{Path(file).stem}.run"})()


def test_g9_code_naming_sql_objects_links_to_procedures_and_tables(monkeypatch):
    catalog = {"orders": [{"name": "orders", "kind": "table", "location": "db/V1.sql:1",
                           "used_by": [("dbo.usp_CloseOrder()", "writes_to")]}],
               "usp_closeorder": [{"name": "dbo.usp_CloseOrder()", "kind": "routine", "location": "db/p.sql:1",
                                   "used_by": []}]}
    texts = {
        "src/OrderDao.java": 'class OrderDao { void run() {\n'
                             '  jdbc.update("UPDATE orders SET status = \'X\' WHERE id = ?");\n'
                             '  String q = """\n    SELECT o.id\n    FROM orders o\n    """;\n'
                             '  log.info("update orders failed");\n'                       # a message, not SQL
                             '  jdbc.query("select * from customers");\n'                  # not defined in the repo
                             '} }\n',
        "src/OrderRepo.cs": 'cmd.CommandText = "dbo.usp_CloseOrder"; cmd.CommandType = CommandType.StoredProcedure;\n',
        "src/orders_dao.py": 'cur.execute("{call usp_CloseOrder(%s)}", [order_id])\nfrom orders import model\n',
        "src/test/OrderDaoTest.java": 'jdbc.update("DELETE FROM orders");\n',                  # tests are not product code
    }
    monkeypatch.setattr(common, "sql_catalog", lambda: catalog)
    monkeypatch.setattr(common, "symbol_index", lambda service: _Index(texts))
    monkeypatch.setattr(common, "is_test_path", lambda path: "/test/" in path)
    common.sql_uses.cache_clear()
    try:
        uses = {(u["symbol"], u["relation"], u["object"], u["location"]) for u in common.sql_uses("orders")}
    finally:
        common.sql_uses.cache_clear()
    assert uses == {("OrderDao.run", "writes_table", "orders", "src/OrderDao.java:2"),
                    ("OrderDao.run", "reads_table", "orders", "src/OrderDao.java:3"),
                    ("OrderRepo.run", "calls_procedure", "dbo.usp_CloseOrder()", "src/OrderRepo.cs:1"),
                    ("orders_dao.run", "calls_procedure", "dbo.usp_CloseOrder()", "src/orders_dao.py:1")}
    assert common.sql_reach("dbo.usp_CloseOrder") == ["orders (writes_to)"]


def test_absent_registered_folder_fails_without_launching_graphify(tmp_path, capsys):
    assert not graphify_all.build("unused", "removed", tmp_path / "absent", False, "unused", False)
    assert "missing target" in capsys.readouterr().out


def test_graph_worker_limits_include_environment(monkeypatch, capsys):
    monkeypatch.setattr(graphify_all, "targets", lambda: {})
    monkeypatch.setattr(graphify_all, "_graphify", lambda: "unused")
    for value in ("0", "19", "-1", "", "invalid"):
        monkeypatch.setenv("BROWNFIELD_GRAPH_JOBS", value)
        monkeypatch.setattr(sys, "argv", ["graphify_all.py"])
        with pytest.raises(SystemExit) as error:
            graphify_all.main()
        assert error.value.code == 2
        assert "BROWNFIELD_GRAPH_JOBS" in capsys.readouterr().err
    monkeypatch.setattr(graphify_all, "slots", lambda n: n)
    monkeypatch.setattr(sys, "argv", ["graphify_all.py", "--jobs", "2"])
    assert graphify_all.main() == 0
    assert "2 requested" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["graphify_all.py"])
    monkeypatch.setenv("BROWNFIELD_GRAPH_JOBS", "4")
    assert graphify_all.main() == 0
    assert "4 requested" in capsys.readouterr().out


def test_windows_memory_cap_and_probe_failure(monkeypatch, capsys):
    from types import SimpleNamespace
    monkeypatch.setattr(graphify_all, "sys", SimpleNamespace(platform="win32", stderr=sys.stderr))
    monkeypatch.setattr(graphify_all, "os", SimpleNamespace(cpu_count=lambda: 8))
    monkeypatch.setattr(Path, "is_file", lambda p: False)
    monkeypatch.setattr(graphify_all, "_windows_available_memory", lambda: 5 * 1024**3)
    assert graphify_all.slots(4) == 2

    def failed():
        raise OSError("no probe")

    monkeypatch.setattr(graphify_all, "_windows_available_memory", failed)
    assert graphify_all.slots(4) == 1
    assert "Using one worker" in capsys.readouterr().err


def test_host_worker_probe():
    if sys.platform == "win32":
        assert graphify_all._windows_available_memory() > 0
    assert 1 <= graphify_all.slots(4) <= 4


@pytest.mark.parametrize("full", [False, True])
def test_rebuild_retains_reviewed_names_by_membership_only(tmp_path, monkeypatch, full):
    import community_names as cn
    import subprocess

    monkeypatch.setattr(common, "LOCAL_STATE", tmp_path / "var/context")
    monkeypatch.setattr(cn, "OVERRIDES", tmp_path / "communities.yaml")
    out = tmp_path / "graphify-out"
    stamp_graph(tmp_path, common.CONTEXT_ENGINE_VERSION)
    graph = json.loads((out / "graph.json").read_text())
    graph["nodes"] = [{"id": i, "community": i, "kind": "symbol", "label": label}
                      for i, label in enumerate(["Amount", "Limit", "Price"])]
    (out / "graph.json").write_text(json.dumps(graph))
    (out / "GRAPH_REPORT.md").write_text("## Communities")
    cn.apply(tmp_path)
    labels = out / cn.LABELS
    labels.write_text(json.dumps({"0": "Reviewed amount", "1": "Reviewed limit", "2": "Price"}))
    launched = []

    def extract(cmd, **kwargs):
        # Recluster before the naming pass. A different node now occupies group 1.
        launched.append(cmd[1])
        graph["nodes"][0]["community"] = 3
        graph["nodes"][1]["id"] = 7
        graph["nodes"][2]["label"] = "Total"
        (out / "graph.json").write_text(json.dumps(graph))
        labels.write_text("{}")
        (out / (cn.LABELS + ".sig")).unlink(missing_ok=True)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(graphify_all.subprocess, "run", extract)
    assert graphify_all.build("graphify", "unit", tmp_path, False, "", full, phase="extract")
    assert launched == (["extract", "cluster-only"] if full else ["update"])
    result = cn.apply(tmp_path)
    assert result["names"] == {3: "Reviewed amount", 1: "Limit", 2: "Total"}
    assert result["warnings"] and "review" in result["warnings"][0].lower()
    assert any("Reviewed limit" in p.read_text() for p in common.LOCAL_STATE.rglob("*.json"))
    assert cn.apply(tmp_path)["names"] == result["names"]


def test_unbound_labels_abort_before_graphify(tmp_path, monkeypatch, capsys):
    import community_names as cn

    monkeypatch.setattr(common, "LOCAL_STATE", tmp_path / "var/context")
    out = tmp_path / "graphify-out"
    out.mkdir()
    path = out / cn.LABELS
    original = '{"5":"Keep my reviewed label"}'
    path.write_text(original)
    monkeypatch.setattr(graphify_all.subprocess, "run", lambda *a, **kw: pytest.fail("extraction started"))
    assert not graphify_all.build("graphify", "unit", tmp_path, False, "", True, phase="extract")
    assert "config/communities.yaml" in capsys.readouterr().out
    assert path.read_text() == original
