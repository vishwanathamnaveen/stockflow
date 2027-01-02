"""Service selection must honor explicit intent and resolve independent ranked source anchors."""
from types import SimpleNamespace

import pytest

import analysis_evidence as ae
import common
import manifest as m


def ranked(*owners):
    return [dict(service=name, rank=i, via="code symbol", file=f"{name}/{i}.src", line=3,
                 symbol=f"item{i}", score=.72) for i, name in enumerate(owners)]


def choose(hits, *, terms=None, lead=1, bound=True):
    scores = {"first": 12, "other": 12 - lead, "third": 8}
    return ae.eligible_service("first", scores, terms or {}, hits, False, scores,
                               corroborate=(lambda row: row["score"] >= .6) if bound else None)[0]


def test_tight_service_scores_allow_independently_supported_alternative():
    evidence = ranked("third", "other", "first", "other", "third", "third")
    assert choose(evidence) == choose(evidence, lead=0) == "third"
    assert choose(evidence, lead=2) == "first"
    assert choose(evidence, bound=False) == "first"
    assert choose(evidence, terms={"service_tokens": {"first"}}) == "first"
    assert choose(evidence, terms={"apis": [("GET", "/items")]}) == "first"
    assert choose(evidence, terms={"identifiers": ["load_item"]}) == "first"


def test_one_document_repeated_rows_and_noncode_are_not_corroboration():
    hits = ranked("other", "other", "other")
    assert choose(hits) == "other"
    assert choose([dict(h, rank=1) for h in hits]) == "first"
    assert choose([dict(h, file="one.src", line=h["line"]+h["rank"]) for h in hits]) == "first"
    assert choose([*hits[:2], dict(hits[1], rank=2)]) == "first"
    assert choose([*hits[:2], dict(hits[2], via="topic lead")]) == "first"
    assert choose([*hits[:2], dict(hits[2], score=.1)]) == "first"
    assert choose(ranked("other", "other", "other", "first", "first")) == "first"
    assert choose(ranked("other", "third", "other", "third", "third", "other")) == "first"
    assert choose(ranked("first", "other", "other", "other")) == "first"


@pytest.mark.parametrize("override", ["auto", "explicit", "service", "phrase", "stale", "floor", "block"])
def test_manifest_binds_changed_service_before_graph_traversal(monkeypatch, override):
    hits = ranked("other", "other", "other")
    original = common.Symbol("first", "first/menu.src", "display", "function", 1, 2)
    symbols = [common.Symbol("other", r["file"], r["symbol"], "function", 2, 4) for r in hits]
    if override == "stale":
        hits[-1]["line"] = 6
    if override == "floor":
        hits[0]["score"] = .57
    if override == "block":
        for h, s in zip(hits, symbols):
            s.qualname = h["symbol"] = "list_item_" + s.qualname
    config = dict(min_dense_score=.6, weak_seed_guard="block" if override == "block" else "shadow")
    monkeypatch.setattr(m, "brownfield_config", lambda: {"semantic":config})
    monkeypatch.setattr(m, "analysis_targets", lambda: ("first", "other"))
    monkeypatch.setattr(m, "resolve_service", lambda *args: ("first", {"first":7, "other":6}))
    monkeypatch.setattr(m, "semantic_seeds", lambda *args: (hits, None, None))
    monkeypatch.setattr(m, "symbol_index", lambda svc: SimpleNamespace(
        find=lambda name: [s for s in symbols if s.qualname == name and s.service == svc], class_fields={}))
    monkeypatch.setattr(m, "service_graph", lambda: {})
    monkeypatch.setattr(m, "call_chain", lambda *args: {})

    def lexical(svc, *_):
        marked = "task phrase 'list item'" if override == "phrase" else "task word 'list'"
        return dict(symbols=[original] if svc=="first" else [], identifiers=[], local_identifiers=[],
                    topic_consumers=[], evidence=[dict(matched=marked, symbol="display", file=original.file)]
                    if svc=="first" else [])

    class Traversed(Exception):
        pass

    def traverse(svc, seeds, **_):
        if override in ("auto", "block"):
            assert svc == "other"
            assert seeds == ([] if override == "block" else symbols)
        else:
            assert svc == "first" and seeds == [original]
        raise Traversed

    monkeypatch.setattr(m, "resolve_seeds", lexical)
    monkeypatch.setattr(m, "graphify_neighbors", traverse)
    with pytest.raises(Traversed):
        m.analyse("List item totals", "sample", "first" if override == "service" else None,
                  ["display"] if override == "explicit" else [], None, "execute", semantic="on")
