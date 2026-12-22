"""Cross-boundary inspection on small, independent HTTP and JVM examples."""
from types import SimpleNamespace

import manifest as m
import mybatis
from common import Symbol


def test_route_conflict_takes_one_slot_without_widening(monkeypatch):
    monkeypatch.setattr(m, "call_chain", lambda *args: {})
    entry = Symbol("shop", "routes.py", "list_items", "function", 1, 10, route=("GET", "/items"))
    edge = dict(type="rest", source="ui", target="shop", client="list_items",
                api="shop:GET /items", evidence=["static"], location="ui/read.ts:2")
    other = dict(edge, api="shop:GET /items/all", location="ui/wrong.ts:32")
    graph = {"edges": [edge, dict(edge, type="calls_api"), other, dict(other, evidence=["inferred"])]}
    check = m.check_entry_links(graph, entry, 3)
    assert check["static_callers"] == 1 and len(check["route_mismatches"]) == 1
    previous = [{"file": f"{i}.py"} for i in range(6)]
    review = m.boundary_review(check, [{"file": entry.file}, {"file": "ui/wrong.ts"}], previous, entry)
    assert review[0]["file"] == "ui/wrong.ts" and review[0]["line"] == 32
    assert "GET /items/all" in review[0]["reason"]
    assert review[1:] == previous[:4] and check["omitted_gap_files"] == 0
    assert len(previous) == 6


def test_statement_requires_matching_import_receiver_and_unique_xml():
    caller = Symbol("web", "Order.java", "Order.run", "method", 3, 3, language="java")
    statement = dict(service="data", statement="app.OrderMapper.findOrders",
                     method_file="OrderMapper.java", location="Order.xml#findOrders")
    def trace(code, *rows, owner="app.OrderMapper"):
        text = f"import {owner};\nprivate OrderMapper mapper;\nvoid run() {{ {code} }}"
        index = SimpleNamespace(texts={caller.file: text}, find=lambda name: [])
        return mybatis.trace_calls({"mapper_statements": rows}, [caller], lambda _: index)

    call = "mapper.findOrders();"
    links, warnings = trace(call, statement)
    assert not warnings and links[0]["statement"] == statement["statement"]
    assert trace("// " + call, statement) == ([], [])
    assert trace('String s = "mapper.findOrders()";', statement) == ([], [])
    assert trace("other.findOrders();", statement) == ([], [])
    assert trace(call, statement, owner="other.OrderMapper") == ([], [])
    for rows in [(dict(statement, method_file=None),), (statement, dict(statement, location="other.xml"))]:
        links, warnings = trace(call, *rows)
        assert not links and len(warnings) == 1


def test_dao_adapter_requires_a_mapper_receiver():
    caller = Symbol("web", "Order.java", "Order.run", "method", 3, 3, language="java")
    text = "import app.OrderDao;\nprivate OrderDao dao;\nvoid run() { dao.findOrders(); }"
    source = SimpleNamespace(texts={caller.file: text})
    dao = Symbol("db", "OrderDao.java", "OrderDao", "class", 1, 3, language="java")
    method = Symbol("db", dao.file, "OrderDao.findOrders", "method", 2, 2, language="java")
    impl = Symbol("db", "DaoImpl.java", "DaoImpl", "class", 1, 5, language="java", bases=["OrderDao"])
    target = Symbol("db", impl.file, "DaoImpl.findOrders", "method", 4, 4, language="java")
    def find(name):
        return [sym for sym in (dao, method, impl, target) if name in {sym.name, sym.qualname}]
    idx = SimpleNamespace(find=find, texts={dao.file: "package app;\ninterface OrderDao {}"})
    graph = dict(services={"db": {}}, mapper_statements=[dict(service="db", statement="app.OrderMapper.findOrders",
                 method_file="OrderMapper.java", location="Order.xml#findOrders")])
    def run(receiver):
        idx.texts[impl.file] = ("import app.OrderMapper;\nclass DaoImpl implements OrderDao {\n"
                                f"private {receiver} mapper;\nvoid findOrders() {{ mapper.findOrders(); }}\n}}")
        return mybatis.trace_calls(graph, [caller], {"web": source, "db": idx}.__getitem__)
    assert run("OtherMapper") == ([], [])
    links, ambiguous = run("OrderMapper")
    assert not ambiguous and links[0]["adapter"] == target.label()
