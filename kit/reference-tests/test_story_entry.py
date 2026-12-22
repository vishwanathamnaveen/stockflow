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
