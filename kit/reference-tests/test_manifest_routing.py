"""Service selection and evidence boundaries on small independent registries."""
from types import SimpleNamespace

import pytest

import common
import manifest


def symbol(name, *refs, service="unit"):
    return common.Symbol(service, name + ".py", name, "function", 1, 2, refs=set(refs))


def test_whole_service_ids_do_not_match_fragments(monkeypatch):
    names = {"ui": "summary", "billing": "invoice_summary", "api": "read",
             "app": "write", "data": "load", "billing-api": "send"}
    monkeypatch.setattr(manifest, "registry", lambda: names)
    monkeypatch.setattr(manifest, "symbol_index", lambda s: SimpleNamespace(
        languages={"python"}, class_fields={}, product_symbols=lambda: [symbol(names[s], service=s)]))
    task = manifest.extract_terms("Build an invoice summary rapidly after mapping the metadata")
    primary, scores = manifest.resolve_service(task, None)
    assert primary == "billing"
    assert scores == {"ui": 1, "billing": 4, "api": 0, "app": 0, "data": 0, "billing-api": 0}
    for name in names:
        _, scores = manifest.resolve_service(manifest.extract_terms(f"Check {name.upper()}."), None)
        assert {s for s, n in scores.items() if n} == {name}
        assert scores[name] == 5


def test_explicit_service_skips_scoring_without_bypassing_registry(monkeypatch):
    monkeypatch.setattr(manifest, "registry", lambda: {"left": {}, "right": {}})
    monkeypatch.setattr(manifest, "symbol_index", lambda _: pytest.fail("unexpected parse"))
    monkeypatch.setattr(manifest, "_apis", lambda: pytest.fail("unexpected graph read"))
    task = manifest.extract_terms("GET /left")
    assert manifest.resolve_service(task, "right") == ("right", {})
    with pytest.raises(SystemExit, match="unknown service"):
        manifest.resolve_service(task, "missing")


def test_file_lookup_never_requests_content_hashes(tmp_path, monkeypatch):
    monkeypatch.setattr(manifest, "ROOT", tmp_path)
    monkeypatch.setattr(manifest, "product_paths", lambda: {"nested/settings.ini"})
    monkeypatch.setattr(manifest, "product_files", lambda: pytest.fail("hashed product files"))
    assert manifest.names_repo_file("settings.ini")
    assert not manifest.names_repo_file("order.state")
    assert not manifest.names_repo_file("order.status")


def test_placeholder_owners_match_strict_refresh():
    owners = {"a": " UnKnown ", "b": "TBD", "c": "", "d": "team"}
    assert manifest.missing_owners([*owners, "e"], owners) == ["a", "b", "c", "e"]


def test_focus_retains_full_name_only_impact_and_tests(tmp_path, monkeypatch):
    monkeypatch.setattr(manifest, "service_dir", lambda _: tmp_path)
    rows = [symbol("seed"), symbol("reader", "seed"), symbol("handler", "reader"),
            symbol("endpoint", "handler"), symbol("test_handler", "handler")]
    index = common.SymbolIndex.__new__(common.SymbolIndex)
    index.symbols = rows
    paths, review = manifest.impact_dependents("unit", index, rows[:1], {rows[0].key}, 3)
    assert set(paths) == {s.key for s in rows[1:]}
    assert review == {s.key for s in rows[2:]}
    assert paths[rows[-1].key][0].is_test
    lines = manifest.transitive_lines([
        dict(symbol=s.name, depth=d, why=reason, review_only=k in review)
        for k, (s, d, reason) in paths.items() if not s.is_test])
    assert len(lines) == 2 and "reader" in lines[0]
    assert "2 further" in lines[1] and "handler" not in str(lines)


def test_inferred_neighbor_cannot_restart_traversal_but_independent_path_can(tmp_path, monkeypatch):
    folder = tmp_path / "graphify-out"
    folder.mkdir()
    (folder / "graph.json").touch()
    syms = {k: symbol(k) for k in "abcde"}
    edges = [dict(source=x, target=y, relation="calls", confidence=c)
             for x, y, c in [("b", "a", "INFERRED"), ("c", "b", "EXTRACTED"),
                             ("d", "c", "EXTRACTED"), ("e", "a", "EXTRACTED")]]
    monkeypatch.setattr(manifest, "service_dir", lambda _: tmp_path)
    monkeypatch.setattr(manifest, "mapped_graph", lambda *_: ({"links": edges}, syms))
    index = common.SymbolIndex.__new__(common.SymbolIndex)
    index.symbols = list(syms.values())
    direct = [syms["a"]]
    roots = {syms["a"].key}
    direct.extend(s for s, *_ in manifest.graphify_neighbors("unit", direct, extracted=roots))
    assert roots == {syms[k].key for k in "ae"}
    paths, review = manifest.impact_dependents("unit", index, direct, roots, 3)
    assert set(paths) == review == {syms[k].key for k in "cd"}
    edges.append(dict(source="c", target="e", relation="calls", confidence="EXTRACTED"))
    verified, review = manifest.impact_dependents("unit", index, direct, roots, 3)
    assert set(verified) == set(paths) and not review
    assert "EXTRACTED" in verified[syms["c"].key][2]
