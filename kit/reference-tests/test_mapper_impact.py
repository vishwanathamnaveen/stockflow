"""MyBatis impact evidence must work independently of DDL or a database."""
from types import SimpleNamespace
import pytest

import conventions
import mybatis
import service_graph


def test_literal_table_and_schema_require_the_right_adapter(tmp_path):
    rules = conventions.rules(["mybatis-plus"], tmp_path, "tables")
    entity = SimpleNamespace(decorators=['TableName(value = "orders", schema="sales")'])
    assert conventions.class_table(entity, rules) == "sales.orders"
    assert not conventions.for_language(rules, "typescript")
    entity.decorators = ['TableName(value = TABLE, resultMap = "dto")']
    assert conventions.class_table(entity, rules) is None


def test_mapper_links_bidirectionally_only_by_exact_method_or_qualified_table():
    xml = """<mapper namespace="app.Orders">
        <sql id="fromOrders">FROM sales.orders o JOIN customers c ON c.id = o.id</sql>
        <select id="query">SELECT * <include refid="fromOrders"/> WHERE id = #{id}</select>
        <delete id="remove">DELETE FROM sales.orders WHERE id = #{id}</delete>
        </mapper>"""
    source = "src/Orders.java"
    methods = {"app.Orders.query": [source], "app.Orders.remove": [source]}
    rows = mybatis.mapper_rows(xml, "OrdersMapper.xml", methods)
    assert rows[0]["reads"] == ["customers", "sales.orders"] and not rows[0]["issues"]
    assert rows[1]["writes"] == ["sales.orders"] and not rows[1]["reads"]
    graph = {"mapper_statements": [dict(row, service="orders") for row in rows]}
    entities = {"Order": "sales.orders", "Customer": "customers"}
    direct = [SimpleNamespace(file=source, qualname="Orders.query")]
    assert mybatis.impact(graph, "orders", direct, [], entities)[0]["entities"] == ["Customer", "Order"]
    assert not mybatis.impact(graph, "orders", [], [{"table": "archive.orders"}], entities)
    assert not mybatis.impact(graph, "reporting", [], [{"table": "sales.orders"}], entities)
    graph["services"] = {n: {"database": "shop"} for n in ("orders", "reporting")}
    assert len(mybatis.impact(graph, "reporting", [], [{"table": "sales.orders"}], entities)) == 2


def test_expressions_ambiguous_names_and_cycles_remain_uncertain():
    xml = """<mapper namespace="app.Orders">
        <sql id="loop"><include refid="loop"/></sql>
        <select id="query">SELECT * FROM t_${name} <include refid="loop"/></select>
        <select id="other">SELECT * FROM t WHERE msg='from nope' /* join hidden */ FOR UPDATE</select>
        </mapper>"""
    a, b = mybatis.mapper_rows(xml, "OrdersMapper.xml", {"app.Orders.query": ["A.java", "B.java"]})
    assert len(a["issues"]) == 2 and not a["method_file"] and not a["reads"]
    assert not b["method_file"] and b["reads"] == ["t"] and not b["writes"]


def test_xml_read_errors_never_supply_a_binding(tmp_path):
    xml = '<!DOCTYPE mapper [<!ENTITY t "users">]><mapper namespace="x"/>'
    with pytest.raises(ValueError):
        mybatis.mapper_rows(xml, "BadMapper.xml", {})
    path = tmp_path / "BadMapper.xml"
    path.write_text("<mapper")
    rows, checks = mybatis.collect("app", [path], SimpleNamespace(product_symbols=lambda: []), str)
    assert not rows and checks[0]["kind"] == "mapper_unresolved"


def test_mapper_change_invalidates_service_graph_not_ordinary_xml(tmp_path, monkeypatch):
    import common
    monkeypatch.setattr(service_graph, "ROOT", tmp_path)
    monkeypatch.setattr(service_graph, "registry", lambda: {"orders": {}})
    monkeypatch.setattr(service_graph, "service_dir", lambda _: tmp_path)
    monkeypatch.setattr(service_graph, "service_excludes", lambda _: [])
    monkeypatch.setattr(common, "ROOT", tmp_path)
    monkeypatch.setattr(common, "code_targets", lambda: [])
    before = service_graph.inputs_digest()
    (tmp_path / "unrelated.xml").write_text("<other/>")
    assert service_graph.inputs_digest() == before
    path = tmp_path / "OrderMapper.xml"
    path.write_text('<mapper namespace="orders"/>')
    digest = service_graph.inputs_digest()
    assert digest != before
    path.write_text('<mapper namespace="orders.v2"/>')
    assert service_graph.inputs_digest() != digest


def test_implicit_joins_match_table_lists_without_select_or_order_columns():
    reads, writes = mybatis.tables("SELECT u.id,t.name FROM app.users u, tenants AS t, queues q "
                                  "WHERE t.id=u.id ORDER BY u.id, t.name")
    assert reads == ["app.users", "queues", "tenants"] and writes == []


def test_branch_tables_survive_includes_without_making_always_read_tables_conditional():
    xml = """<mapper namespace="app.Orders">
        <sql id="filter">FROM orders o <if test="limited">JOIN grants g ON g.id=o.id</if>
        WHERE o.id IN (SELECT id FROM stores)</sql>
        <select id="query">SELECT * <include refid="filter"/></select>
        </mapper>"""
    row, = mybatis.mapper_rows(xml, "OrdersMapper.xml", {"app.Orders.query": ["Orders.java"]})
    assert row["reads"] == ["grants", "orders", "stores"]
    assert row["conditional_tables"] == ["grants"] and row["issues"]
    graph = {"mapper_statements": [dict(row, service="orders")]}
    assert mybatis.impact(graph, "orders", [], [{"table": "grants"}], {})[0]["issues"]


def test_missing_namespace_and_mismatched_method_are_distinct():
    xml = '<mapper namespace="app.Cart"><delete id="remove">DELETE FROM cart</delete></mapper>'
    for names, expected in [(set(), "namespace not indexed"), ({"app.Cart"}, "method not indexed")]:
        row, = mybatis.mapper_rows(xml, "Cart.xml", {"app.Cart.removeAll": ["A.java"]}, names)
        assert row["issues"] == [expected] and row["method_file"] is None


def test_duplicate_statement_across_files_cannot_bind(tmp_path):
    files = [tmp_path / "A.xml", tmp_path / "B.xml"]
    for path in files:
        path.write_text('<mapper namespace="app.Cart"><select id="get">SELECT * FROM cart</select></mapper>')
    method = SimpleNamespace(file="Cart.java", language="java", kind="method", qualname="Cart.get")
    index = SimpleNamespace(product_symbols=lambda: [method], texts={"Cart.java": "package app;"})
    rows, checks = mybatis.collect("shop", files, index, str)
    assert len(checks) == 2 and all(r["method_file"] is None for r in rows)
    assert all(r["issues"] == ["multiple XML definitions"] for r in rows)
