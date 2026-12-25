"""Regression checks for discovery boundaries, using only synthetic domains."""
from types import SimpleNamespace
import common
import conventions
import lang_python
import lang_treesitter
import manifest
import service_graph


def test_root_environment_is_never_source(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "ROOT", tmp_path)
    monkeypatch.setattr(common, "code_targets", lambda: [])
    for folder in ("src", ".venv-context/lib", "src/.venv-context/lib"):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "data.py").touch()
    assert common.source_files(tmp_path) == [tmp_path / "src/data.py"]


def test_regression_sources_are_separate():
    for f in ("web/e2e/signin.ts", "visual-tests/cart.js", "ui/__fixtures__/demo.ts"):
        assert common.is_test_path(f)
    assert not common.is_test_path("app/e2eMetrics.ts")


def test_relative_calls_require_base(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "ROOT", tmp_path)
    monkeypatch.setattr(common, "service_dir", lambda s: tmp_path)
    monkeypatch.setattr(common, "brownfield_config", lambda: {})
    idx = SimpleNamespace(texts={"ui/store.js": "axios.get('orders/1')",
                                 "ui/e2e/check.js": "axios.get('/admin')"},
                          conventions=["web-client"], product_symbols=lambda: [],
                          axios_objects={}, enclosing=lambda *args: None)
    monkeypatch.setattr(common, "symbol_index", lambda s: idx)
    assert common.rest_calls("shop")[0]["unresolved"]
    (tmp_path / "build.config.js").write_text('const baseHref = config.baseHref || "/v2/";')
    calls = common.rest_calls("shop")
    assert len(calls) == 1 and calls[0]["path"] == "/v2/orders/1"
    assert calls[0]["base_source"] == "build.config.js:1"
    (tmp_path / "another.config.js").write_text("let baseHref = '/v3/';")
    assert common.rest_calls("shop")[0]["unresolved"]


def test_computed_client_args_are_not_routes():
    text = "// axios.get(fake())\naxios.post(makeUrl(item), payload)"
    parsed = lang_treesitter.extract(text, "javascript")
    calls = conventions.source_calls(text, conventions.PRESETS["web-client"]["clients"], parsed["axios_objects"])
    assert len(calls) == 1 and calls[0]["unresolved"] and calls[0]["line"] == 2


def test_wrapper_and_inherited_method(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "ROOT", tmp_path)
    monkeypatch.setattr(common, "registry", lambda: {"orders": {"path": "."}})
    monkeypatch.setattr(common, "service_dir", lambda _: tmp_path)
    monkeypatch.setattr(common, "code_targets", lambda: ["orders"])
    (tmp_path / "orders.py").write_text("class ListBase:\n    def get(self): pass\nclass Item(ListBase):\n    def put(self): pass\n")
    (tmp_path / "routes.py").write_text("""
from orders import Item as Line
class Router:
    def bind(self, resource, *urls):
        return self.add_resource(resource, *urls)
router.bind(Line, '/stock/<int:item>', '/v2/stock/<int:item>')
router.bind(Missing, computed())
""")
    idx = common.SymbolIndex("orders")
    monkeypatch.setattr(service_graph, "symbol_index", lambda _: idx)
    monkeypatch.setattr(service_graph, "ROOT", tmp_path)
    routes = service_graph.code_apis("orders")
    assert {(a["method"], a["path"]) for a in routes} == {
        (method, p) for method in ("GET", "PUT") for p in ("/stock/{item}", "/v2/stock/{item}")}
    assert all(a["registration"] == "routes.py:6" for a in routes)
    assert len(idx.registration_checks) == 1


def test_referenced_models_require_import_and_unique_declaration(monkeypatch):
    model = common.Symbol("store", "inventory/models.py", "Item", "class", 1, 3)
    op = common.Symbol("api", "store.py", "save", "function", 2, 3)
    idx = SimpleNamespace(product_symbols=lambda: [model], tables={"Item": "items"},
                          texts={"store.py": "from inventory import models as db\ndef save():\n    return db.Item()"})
    monkeypatch.setattr(manifest, "symbol_index", lambda s: idx)
    monkeypatch.setattr(manifest, "registry", lambda: {"api": {}})
    assert manifest.model_references([op]) == [(model, "items", "store.py:3")]
    idx.product_symbols = lambda: [model, model]
    assert not manifest.model_references([op])
    assert not list(lang_python.imported_models("x = 'models.Item'", [(1, 1)]))


def test_ranked_preview_protects_strong_evidence(monkeypatch):
    item = common.Symbol("app", "src/Item.jsx", "Item", "function", 1, 9)
    idx = SimpleNamespace(find=lambda _: [item])
    monkeypatch.setattr(manifest, "registry", lambda: {"app": {}})
    monkeypatch.setattr(manifest, "symbol_index", lambda svc: idx)
    seeds = dict(evidence=[{"matched": "task word 'title'"}], identifiers=[], local_identifiers=[], topic_consumers=[])
    hit = dict(service="app", file=item.file, line=1, score=.8, symbol="Item")
    assert manifest.ranked_preview("Change title", seeds, [hit], "app", .6)
    assert not manifest.ranked_preview("Change title", seeds, [hit], "app", .9)
    seeds["identifiers"] = ["Title"]
    assert not manifest.ranked_preview("Change title", seeds, [hit], "app", .6)


def test_client_hints_require_an_actual_member_call():
    module = "web/lib/cart.ts"
    idx = SimpleNamespace(texts={
        module: "remove: id => axios.delete('/items/' + id)",
        "web/Card.tsx": "import Cart from '@/lib/cart';\nCart.remove(id)",
        "web/Other.tsx": "import Cart from '@/lib/cart';\nCart.load(id)",
        "web/e2e/cart.ts": "import Cart from '@/lib/cart';\nCart.remove(id)",
    })
    assert list(manifest.client_importers(idx, module, 1)) == ["web/Card.tsx"]
    idx.texts["other/lib/cart.js"] = "remove: id => 0"
    assert not list(manifest.client_importers(idx, module, 1))


def test_route_collision_is_marked(monkeypatch, tmp_path):
    one = common.Symbol("app", "a.py", "A.get", "method", 1, 1)
    two = common.Symbol("app", "b.py", "B.get", "method", 1, 1)
    routes = {s.key: [(("GET", "/invoices"), "r.py:4", False)] for s in (one, two)}
    idx = SimpleNamespace(product_symbols=lambda: [one, two], texts={}, conventions=[], registered_routes=routes)
    monkeypatch.setattr(service_graph, "symbol_index", lambda _: idx)
    monkeypatch.setattr(service_graph, "ROOT", tmp_path)
    assert service_graph.code_apis("app")[0]["ambiguous_registration"]


def test_review_preview_retains_explicit_names(monkeypatch):
    seeds = dict(evidence=[{"matched": "task identifier Invoice"}], identifiers=[],
                 local_identifiers=[], topic_consumers=[])
    assert manifest.ranked_preview("update Invoice", seeds, [{}], "shop", .55) == []


def _rank(task, texts, routes, spans=(), importers=()):
    graph = [dict(id=str(i), method=m, path=url, location=f"{p}:1", service="shop")
             for i, (p, m, url) in enumerate(routes)]
    links = [(p, str(i), "handler") for i, (p, _, _) in enumerate(routes)]
    links.extend((p, "0", "importer for review") for p in importers)
    return manifest.ranked_edits(task, list(texts), links, graph, spans, texts)


def test_linked_access_needs_write_and_read():
    texts = {"expire.py": "", "view.py": ""}
    routes = [("expire.py", "DELETE", "/orders/{id}"), ("view.py", "GET", "/orders/receipts/{ref}")]
    assert set(_rank("Revoke order receipts", texts, routes)) == set(texts)
    assert not _rank("Revoke order receipts", texts, routes[:1])
    assert not _rank("Display order receipts", texts, routes)
    assert not _rank("Disable orders", texts, routes)


def test_payload_links_require_independent_evidence():
    texts = {"Quantity.tsx": "input()", "worker.rb": "item.quantity", "form.ts": "x.quantity = count;\napi.put(x)",
             "store.py": 'def put():\n    req.get("quantity")'}
    routes = [("store.py", "PUT", "/items/{id}")]
    spans = [("Quantity.tsx", 1, 1), ("worker.rb", 1, 1)]
    def rank():
        return _rank("Enforce item quantity limit", texts, routes, spans, ["form.ts"])
    assert set(rank()) == set(texts)
    texts["form.ts"] = "x.quantity = count;\napi.put(y)"
    assert not rank()
    texts["form.ts"] = "x.quantity = count;\napi.put(x)"
    texts["store.py"] = 'def put():\n    pass\ndef other():\n    req.get("quantity")'
    assert not rank()


def test_ambiguous_routes_never_become_edit_evidence():
    api = dict(id="delete", service="shop", method="DELETE", path="/orders/{id}", location="order.py:1",
               ambiguous_registration=True)
    view = dict(id="get", service="shop", method="GET", path="/orders/invoices/{id}", location="view.py:1")
    files = ["order.py", "view.py"]
    assert not manifest.ranked_edits("Disable order invoices", files,
                                     [(files[0], "delete", "handler"), (files[1], "get", "handler")],
                                     [api, view], [], {})


def test_constant_edits_preserve_limits_and_named_values():
    assert manifest.constant_edit_target("MAX_BATCH_SIZE", "Reject oversized batches")
    assert manifest.constant_edit_target("PENDING_STATUS", "Rename PENDING_STATUS")
    assert not manifest.constant_edit_target("PENDING_STATUS", "Reject oversized batches")
