"""Portable story entry checks using code routes from a separate fictional application."""
from types import SimpleNamespace

import pytest

import manifest as m
from common import Symbol


@pytest.fixture
def orders(monkeypatch):
    symbols = []
    hits = []
    graph = {"apis": []}
    index = SimpleNamespace(product_symbols=lambda: symbols, class_fields={},
                            find=lambda label: [s for s in symbols if s.label() == label])
    monkeypatch.setattr(m, "registry", lambda: {"sales": {}})
    monkeypatch.setattr(m, "symbol_index", lambda service: index)
    monkeypatch.setattr(m, "service_graph", lambda: {**graph, "topics": {}, "edges": []})

    def add(name, path, method="GET"):
        line = 10 + len(symbols) * 20
        sym = Symbol("sales", "sales/routes.py", name, "function", line, line + 9, route=(method, path))
        symbols.append(sym)
        hits.append(dict(service=sym.service, symbol=sym.label(), file=sym.file, line=line, score=0.8,
                         via="code sales:" + sym.label()))
        graph["apis"].append(dict(service=sym.service, method=method, path=path, operation_id=name,
                                  source="code", location=f"{sym.file}:{line}", id=f"sales:{method} {path}"))
        return sym

    return add, graph, hits


def test_scoped_listing_wins_over_global_listing_without_extra_search(orders):
    add, graph, hits = orders
    add("list_orders", "/orders")
    selected = add("orders_by_user", "/users/{id}/orders")
    for candidates in (hits, hits[::-1]):
        sym, info = m.story_entry(candidates, graph, "list orders for one user", 0.55)
        assert sym is selected and info["route"] == "sales:GET /users/{id}/orders"
        assert info["rank"] == candidates.index(hits[1]) + 1
        assert info["matched"] == ["orders", "user"]


def test_ties_overloads_and_duplicate_routes_do_not_resolve(orders):
    add, graph, hits = orders
    add("list_active_orders", "/active")
    add("list_archived_orders", "/archived")
    assert m.story_entry(hits, graph, "list orders", 0.55) is None
    assert m.story_entry(hits[::-1], graph, "list orders", 0.55) is None
    add("list_active_orders", "/another")
    assert m.story_entry(hits[:1], graph, "list active orders", 0.55) is None
    add("other_archived", "/archived")
    graph["apis"].pop()  # collapsed during inventory generation
    assert m.story_entry(hits[1:2], graph, "list archived orders", 0.55) is None


@pytest.mark.parametrize("change", [
    {"score": 0.54}, {"file": "wrong"}, {"line": 40}, {"line": None},
    {"service": "unregistered"}, {"via": "topic order.created"},
])
def test_ineligible_candidates_never_become_operations(orders, change):
    add, graph, hits = orders
    add("create_order", "/orders", "POST")
    assert m.story_entry([{**hits[0], **change}], graph, "create order", 0.55) is None


@pytest.mark.parametrize("change", [
    {"location": "sales/routes.py:11"}, {"source": "contract"}, {"operation_id": "other"},
    {"method": "DELETE"}, {"path": "/orders/extra"},
])
def test_mismatched_inventory_cannot_confirm_a_hit(orders, change):
    add, graph, hits = orders
    add("create_order", "/orders", "POST")
    graph["apis"][0].update(change)
    assert m.story_entry(hits, graph, "create order", 0.55) is None


def test_single_terms_and_out_of_budget_candidates_are_ignored(orders):
    add, graph, hits = orders
    add("list_orders", "/orders")
    assert m.story_entry(hits, graph, "orders", 0.55) is None
    assert m.story_entry(hits, graph, "list items", 0.55) is None
    assert m.story_entry([{**hits[0], "score": 0.1}] * 10 + hits, graph, "list orders", 0.55) is None


def test_proposal_is_opt_in_and_preserves_previous_evidence(orders):
    add, graph, hits = orders
    target = add("create_order", "/orders", "POST")
    prior = dict(symbols=[], evidence=[{"symbol": "form.submit"}], identifiers=["orderId"],
                 local_identifiers=[], unresolved=[], config_keys=[], topic_consumers=[])
    config = dict(story_entry=True)
    def select(task="Create order", cfg=config, action="create order"):
        return m.propose_story_entry(hits, graph, action, cfg, m.extract_terms(task), prior, "web")

    assert select(cfg={}) is None
    assert select(cfg={"story_entry": "false"}) is None
    assert select(action="") is None
    for task in ("POST /orders", "change `orderId`", "change order?price=10"):
        assert select(task) is None
    chosen = select()
    assert chosen["source"] == "story" and chosen["symbols"] == [target]
    assert chosen["story_entry"]["previous_service"] == "web"
    assert chosen["story_entry"]["previous_identifiers"] == ["orderId"]
    assert chosen["story_entry"]["previous_seeds"] == prior["evidence"]
    assert "explicit" not in chosen["evidence"][0]["matched"]
    prior["symbols"] = [target]
    assert select() is None


@pytest.mark.parametrize("name,method,action", [
    ("list_orders", "GET", "delete orders from list"),
    ("delete_orders", "DELETE", "list orders"),
    ("delete_orders", "DELETE", "never delete orders"),
    ("edit_order", "GET", "edit order"),
    ("create_order", "POST", "show create order"),
])
def test_conflicting_http_action_and_negative_requests_abstain(orders, name, method, action):
    add, graph, hits = orders
    add(name, "/orders", method)
    assert m.story_entry(hits, graph, action, 0.55) is None


def test_graph_delegates_are_bounded_and_require_corroboration(monkeypatch):
    route = Symbol("sales", "sales/views.py", "place", "function", 2, 9, route=("POST","/order"))
    syms = [Symbol("sales", f"sales/{name}.py", method, "function", 10, 13)
            for name, method in [("api","place"), ("impl","place"), ("billing","charge"), ("misc","log")]]
    hit = dict(service="sales", file=syms[2].file, line=10, symbol=syms[2].label())
    def chain(service, entries, depth):
        assert service == "sales" and entries == [route] and depth == 3
        return {s.key: (s, i + 1, route.label()) for i, s in enumerate(syms)}
    monkeypatch.setattr(m, "call_chain", chain)
    monkeypatch.setattr(m, "symbol_index", lambda service: SimpleNamespace(find=lambda label: [syms[2]]))
    leads = m.story_call_review("sales", route, [hit], 8)
    assert [row["symbol"] for row in leads] == ["billing.charge", "api.place"]
    assert "ranked" in leads[0]["reason"] and "same method name" in leads[1]["reason"]
    assert m.story_call_review("other", route, [hit], 8) == []
    assert m.story_call_review("sales", syms[0], [hit], 8) == []


def test_tie_needs_unique_ranked_graph_support(orders, monkeypatch):
    add, graph, hits = orders
    first = add("list_active_orders", "/active")
    second = add("list_archived_orders", "/archived")
    helper = Symbol("sales", "sales/store.py", "active", "function", 3, 8)
    index = m.symbol_index("sales")
    lookup = index.find
    index.find = lambda name: [helper] if name == helper.label() else lookup(name)
    hits.append(dict(service="sales", symbol=helper.label(), file=helper.file, line=4, score=.8, via="code store"))
    def chain(service, entries, depth):
        assert depth == 2
        return {helper.key: (helper, 1, "list_active_orders")} if entries == [first] else {}
    monkeypatch.setattr(m, "call_chain", chain)
    sym, info = m.story_entry(hits, graph, "list orders", .55)
    assert sym == first and info["corroboration"] == ["calls store.active"]
    graph["edges"] = [dict(type="rest", source="sales", api="sales:GET /archived", client="active",
                           location="sales/store.py:3", evidence=["static"])]
    choices = []
    assert m.story_entry(hits, graph, "list orders", .55, choices=choices) is None
    assert len(choices) == 2
    monkeypatch.setattr(m, "call_chain", lambda *args: {})
    assert m.story_entry(hits, graph, "list orders", .55)[0] == second
    graph["edges"][0]["location"] = "sales/store.py:80"
    assert m.story_entry(hits, graph, "list orders", .55) is None


def test_shortlist_pauses_before_expansion_on_tied_routes(orders, monkeypatch, tmp_path, capsys):
    import json
    import sys
    import semantic_index
    add, _, hits = orders
    add("list_active_orders", "/active")
    add("list_archived_orders", "/archived")
    monkeypatch.setattr(m, "analyse", lambda *a, **kw: pytest.fail("expanded dependencies"))
    monkeypatch.setattr(m, "brownfield_config", lambda: {"semantic": {"story_entry": True}})
    monkeypatch.setattr(semantic_index, "INDEX_DIR", tmp_path)
    monkeypatch.setattr(m, "refresh_in_progress", lambda: False)
    monkeypatch.setattr(m, "semantic_seeds", lambda *args: (hits, None, {}))
    monkeypatch.setattr(m, "source_state", lambda: dict(source_state_digest="current"))
    monkeypatch.setattr(sys, "argv", ["manifest.py", "--task", "Improve order listing", "--story-query",
                                      "action", "--shortlist", "--out", str(tmp_path)])
    (tmp_path/"meta.json").write_text('{"source_state_digest":"current"}')
    (tmp_path/"clarifications.yaml").write_text(
        'answers: [{key: "product:action", question: "Which?", answer: "list orders", answered_by: "owner"}]')
    assert m.main() == 3
    preview = json.loads(capsys.readouterr().out)
    assert preview["alternatives"] == ["sales:GET /active", "sales:GET /archived"]
    assert "route_for_review" not in preview
    hits.pop()
    assert m.main() == 0
    assert json.loads(capsys.readouterr().out)["route_for_review"]["route"] == "sales:GET /active"
    assert not (tmp_path/"baseline.json").exists()
