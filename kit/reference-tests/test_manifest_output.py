"""Output trims of tools/context/manifest.py (kit 2.5.0): repeated or empty data is not written; prediction,
scores and gates are unchanged.

    python -m pytest tools/context/reference-tests/test_manifest_output.py -q

Portable: inline fixtures only, no code graph.
"""
from __future__ import annotations

from common import Symbol

import manifest

SYM = Symbol(service="svc", file="svc/src/Resolver.java", qualname="Resolver.resolve", kind="method", start=20, end=26)


def test_o1_direct_entries_keep_graph_node():
    entry = manifest.dependency_entry(SYM, "seed", None, "node_resolver_resolve", 1.0)
    assert entry == {"symbol": "Resolver.resolve", "file": "svc/src/Resolver.java", "lines": "20-26", "why": "seed",
                     "graph_node": "node_resolver_resolve", "line_coverage": 1.0}


def test_o1_transitive_entries_have_no_graph_node():
    entry = manifest.dependency_entry(SYM, "references Project", 2, "node_resolver_resolve", None)
    assert "graph_node" not in entry
    assert entry == {"symbol": "Resolver.resolve", "file": "svc/src/Resolver.java", "lines": "20-26",
                     "why": "references Project", "depth": 2}


def test_o1_unresolved_graph_node_is_still_written_on_direct_entries():
    # a direct entry without a graph node says so explicitly (null), as before
    assert manifest.dependency_entry(SYM, "seed", None, None, None)["graph_node"] is None


def test_o2_by_symbol_has_no_empty_lists():
    raw = {"A.run": ["tests/ATest.java::runs"], "B.idle": [], "C.go": ["t1", "t2"]}
    out = manifest.tests_by_symbol_output(raw)
    assert out == {"A.run": ["tests/ATest.java::runs"], "C.go": ["t1", "t2"]}
    assert all(out.values())
    assert raw["B.idle"] == []                                      # input is not mutated
    assert manifest.tests_by_symbol_output({}) == {}


def test_o3_transitive_cases_keep_one_via():
    case = {"key": "QA-1", "name": "n", "file": "f.json", "tier": "transitive",
            "via": ["covers A.run (depends on the change)", "covers B.go (depends on the change)"]}
    out = manifest.transitive_case_output(case)
    assert out["via"] == ["covers A.run (depends on the change)"]
    assert {k: v for k, v in out.items() if k != "via"} == {k: v for k, v in case.items() if k != "via"}
    assert len(case["via"]) == 2                                    # input is not mutated


def test_o4_cases_drop_tier_and_transitive_keeps_one_via():
    direct = {"key": "QA-1", "name": "n", "file": "f.json", "tier": "direct", "via": ["covers A.run", "covers B.go"]}
    trans = {"key": "QA-2", "name": "m", "file": "g.json", "tier": "transitive", "via": ["covers A.run (x)", "covers B (y)"]}
    assert manifest.case_output(direct) == {"key": "QA-1", "name": "n", "file": "f.json", "via": ["covers A.run", "covers B.go"]}
    assert manifest.case_output(trans) == {"key": "QA-2", "name": "m", "file": "g.json", "via": ["covers A.run (x)"]}
    assert direct["tier"] == "direct" and len(trans["via"]) == 2   # inputs are not mutated


def test_o5_static_test_refs_group_losslessly():
    flat = ["ATest", "ATest.one", "ATest.two", "BTest.only", "C.Inner", "C.Inner.deep", "solo_test"]
    grouped = manifest.grouped_labels(flat)
    assert grouped == {"ATest": ["one", "two"], "BTest.only": [], "C.Inner": ["deep"], "solo_test": []}
    assert manifest.expand_labels(grouped) == sorted(flat)
    assert manifest.expand_labels(flat) == flat                     # an older manifest's flat list is read as is
    assert manifest.grouped_labels([]) == {}


def test_o6_transitive_lines_name_each_reason_once():
    entries = [{"symbol": "A", "depth": 1, "why": "references Project"},
               {"symbol": "A.x", "depth": 1, "why": "references Project"},
               {"symbol": "B", "depth": 1, "why": "references createProject"},
               {"symbol": "C", "depth": 2, "why": "references Project"}]
    assert manifest.transitive_lines(entries) == [
        "- depth 1, references `Project`: `A`, `A.x`",
        "- depth 1, references `createProject`: `B`",
        "- depth 2, references `Project`: `C`"]


def test_o3_single_or_missing_via_is_unchanged():
    one = {"key": "QA-2", "tier": "transitive", "via": ["step text: GET /x (reached through the change)"]}
    assert manifest.transitive_case_output(one) == one
    none = {"key": "QA-3", "tier": "transitive", "via": []}
    assert manifest.transitive_case_output(none) == none
