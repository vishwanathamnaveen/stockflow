"""Portable UI to backend checks with the real TypeScript adapter and service graph."""
from types import SimpleNamespace

import common
import conventions
import lang_treesitter
import service_graph as sg


def requests(text):
    extracted = lang_treesitter.extract(text, "typescript")
    return conventions.source_calls(text, conventions.PRESETS["web-client"]["clients"],
                                    extracted.get("axios_objects", []))


def test_object_calls_ignore_comments_nested_values_and_neighbour_options():
    calls = requests("""
    // axios({url: '/comment', method: 'POST'})
    axios.request<Foo>({data: {url: '/noise', method: 'GET'}, method: 'post', url: `/tasks/${id}`})
    axios({url: '/items?limit=12'})
    axios({method: 'delete', url: 'https://external.test/path'})
    """)
    assert [(c["method"], c["path"], c["line"]) for c in calls] == [
        ("POST", "/tasks/${id}", 3), ("GET", "/items", 4), ("DELETE", "/path", 5)]
    assert not calls[-1]["relative"] and calls[-1]["host"] == "external.test"


def test_dynamic_request_options_never_become_guessed_edges():
    calls = requests("""
    axios({url, method: 'GET'})
    axios({url: '/x', method})
    axios({url: '/x', ...dynamicOptions})
    axios({url: prefix + '/x', method: 'POST'})
    axios({url: '/x', baseURL: externalService})
    """)
    assert len(calls) == 5 and all(c.get("unresolved") for c in calls)


def test_map_keys_and_mixed_stack_rules_are_not_clients(tmp_path, monkeypatch):
    texts = {"src/Foo.java": 'map.put("id", 1); map.put("/users", 2); RestTemplate http; http.put("/orders", x);',
             "src/Ui.ts": "client.get('/items');", "src/Other.java": 'client.get("/incorrect");'}
    index = SimpleNamespace(conventions=["spring", "web-client"], product_symbols=lambda: [],
                            texts=texts, axios_objects={}, enclosing=lambda *_: None)
    monkeypatch.setattr(common, "ROOT", tmp_path)
    monkeypatch.setattr(common, "symbol_index", lambda _: index)
    assert {(c["method"], c["path"]) for c in common.rest_calls("mixed")} == {
        ("PUT", "/orders"), ("GET", "/items")}


def test_numeric_routes_and_gateway_prefixes():
    route = {"method": "GET", "path": "/users/{id:[0-9]+}"}
    other = {"method": "GET", "path": "/users/list"}
    assert not sg.match_relative([route], "GET", "/users/unknown")
    assert sg.match_relative([route, other], "GET", "/users/list") == [other]
    assert sg.match_relative([route], "GET", "/api/v1/users/9") == [route]
    assert sg.match_relative([route], "GET", "/users/${id}") == [route]
    assert not sg.match_relative([other], "GET", "/unrelated/users/list")
