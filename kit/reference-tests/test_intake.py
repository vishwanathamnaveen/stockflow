"""Task intake and gate rules of tools/context/manifest.py that need no code graph.

    python -m pytest tools/context/reference-tests/test_intake.py -q

Portable: pure functions on inline text. Found while running a user story with a markdown ticket header
(`**Type:** Story`) through /build-context on a Java service whose registry still had `owner: TBD`.
"""
from __future__ import annotations

import re

import pytest
from common import Symbol

import manifest

STORY = """# US-103: Show QC rejection history on the project details response

**Type:** Story  |  **Priority:** Medium

## Acceptance criteria
1. `GET /api/v1/projects/{id}` returns `qcReviewCount` and `qcRejectionReasons`.
2. Other endpoints may return `qcReviewCount = 0` and an empty list.
4. Error handling is unchanged: an unknown id still returns HTTP 404 from GET /api/v1/projects/{id}.

## Out of scope
Changing the QC pass/fail rules.
"""


@pytest.mark.parametrize("text, kind", [
    (STORY, "feature"),                                         # stated type wins over "error" (bug) vs "new"
    ("**Type:** Bug\nAdd a new field", "bug"),
    ("Type: Refactor\nadd support", "refactor"),
    ("Fix the error when new orders are created", "bug"),       # 2 bug words beat 1 feature word
    ("Error handling for the new endpoint", "change"),          # a 1-1 tie is evidence for neither
    ("rename the helper", "refactor"),
    ("nothing to see here", "change"),
])
def test_i1_classify_uses_the_stated_type_and_never_breaks_a_tie_by_order(text, kind):
    assert manifest.classify(text) == kind


def test_i2_an_expression_in_backticks_names_its_field_once():
    assert manifest.extract_terms(STORY)["identifiers"] == ["qcReviewCount", "qcRejectionReasons"]
    assert manifest.extract_terms("`a.b == 3` and `limit: 10`")["identifiers"] == ["a.b", "limit"]


def test_i2_literals_name_their_keys_and_values_are_not_concepts():
    terms = manifest.extract_terms('accepts an optional body `{"reason": "<text>"}`; returns `cancellation_reason` (`null` when none)')
    assert terms["identifiers"] == ["reason", "cancellation_reason"]


def test_i2_ticket_metadata_persona_and_benefit_are_not_task_words():
    text = ("**Type:** Story  |  **Priority:** Low  |  **Services:** notification\n"
            "As a Fulfillment Analyst, I want the shipping email to list the items, so that I can check the parcel.")
    words = manifest.extract_terms(text)["words"]
    assert "low" not in words and "story" not in words and "fulfillment" not in words and "parcel" not in words
    assert {"notification", "shipping", "email", "list", "items"} <= set(words)
    # a one-line ticket keeps everything after the metadata value
    one_line = manifest.extract_terms("TEST-1: Type: refactor. Services: svc. Add tests for `Resolver.resolve`.")
    assert one_line["identifiers"] == ["Resolver.resolve"]


def test_i2_a_rule_cited_as_kept_does_not_seed_code(monkeypatch):
    monkeypatch.setattr(manifest, "BR_RE", re.compile(r"\bBR-\d+\b"))      # whatever the application's id pattern
    text = "1. Store the reason (BR-031). 2. Only CONFIRMED orders can still be cancelled (BR-025 unchanged)."
    terms = manifest.extract_terms(text)
    assert terms["business_rules"] == ["BR-025", "BR-031"] and terms["changing_rules"] == ["BR-031"]


@pytest.mark.parametrize("line, defines", [
    ("MAX_LINES_PER_ORDER = env_int('MAX_LINES_PER_ORDER', 20)", True),          # Python
    ("MAX_LINES_PER_ORDER: int = 20", True),                                     # Python, annotated
    ("    public static final int MAX_LINES_PER_ORDER = 20;", True),             # Java / C#
    ("export const MAX_LINES_PER_ORDER = 20;", True),                            # TypeScript
    ("if len(lines) > config.MAX_LINES_PER_ORDER:", False),                      # a read
    ("    config.MAX_LINES_PER_ORDER = 5", False),                               # a patch of another module
    ("assert MAX_LINES_PER_ORDER == 20", False),                                 # a comparison
])
def test_i10_a_constant_definition_is_an_assignment_at_the_start_of_a_statement(line, defines):
    assert manifest.defines_constant(line, "MAX_LINES_PER_ORDER") is defines


def test_i3_apis_are_unique_and_prose_slashes_are_not_paths():
    assert manifest.extract_terms(STORY)["apis"] == [("GET", "/api/v1/projects/{id}")]
    apis = manifest.extract_terms("call `GET /products?x=1` then POST /orders/{id}/cancel; and/or")["apis"]
    assert apis == [("GET", "/products"), ("POST", "/orders/{id}/cancel")]


@pytest.mark.parametrize("owner", [None, "", "TBD", " tbd "])
def test_i4_a_service_without_an_owner_is_reported_and_raises_no_gate(owner):
    assert manifest.missing_owners(["svc"], {"svc": owner}) == ["svc"]
    gates = manifest.mandatory_gates(contract_schemas=[], event_payloads=[], schema_apis=False, tables=[],
                                     has_migrations=True, path_identifiers=set(), invalid_event_contract=False,
                                     touches_events=False)
    assert gates == []


def test_i4_a_named_owner_is_not_reported():
    assert manifest.missing_owners(["svc", "other"], {"svc": "team-qc", "other": None}) == ["other"]


def test_i6_enabled_services_is_optional():
    assert manifest.execution_enabled(["a", "b"], []) == {"a": True, "b": True}
    assert manifest.execution_enabled(["a", "b"], None) == {"a": True, "b": True}
    assert manifest.execution_enabled(["a", "b"], ["a"]) == {"a": True, "b": False}


def test_i7_a_dotted_name_followed_by_a_star_is_a_configuration_namespace():
    terms = manifest.extract_terms("Raise every orders.retry.* setting, and `billing.http.*` too; keep orders.timeout.")
    assert terms["identifiers"] == ["orders.retry.*", "billing.http.*", "orders.timeout"]


def test_i7_a_namespace_takes_the_keys_under_it_and_nothing_beside_it():
    entries = [("orders.retry.max-attempts", "a.yml:3"), ("orders.retry.backoff", "a.yml:4"), ("orders.retry", "b.yml:1"),
               ("orders.retryable.flag", "a.yml:9"), ("ORDERS.RETRY.MAX_ATTEMPTS", "env:1"), ("billing.retry.max", "a.yml:12")]
    found = manifest.keys_under("orders.retry", entries)
    assert [f["key"] for f in found] == ["ORDERS.RETRY.MAX_ATTEMPTS", "orders.retry.backoff", "orders.retry.max-attempts"]
    assert found[1]["defined_in"] == ["a.yml:4"]
    assert manifest.keys_under("orders.none", entries) == []


def test_i5_the_retrieval_log_writes_a_multi_line_task_on_one_line():
    trace = {"index": "graphs/semantic", "model": "m", "documents": 1, "queries": [{"role": "task", "ref": "task.objective"}],
             "search": {"k": 5, "min_dense_score": 0.55}, "hits": []}
    lines = manifest.retrieval_report({"semantic_index": trace}, STORY)
    query = [line for line in lines if line.startswith("- query (task)")]
    assert len(query) == 1 and "\n" not in query[0] and "## Acceptance" in query[0]
    assert not any(line.startswith("## Acceptance") for line in lines)


# --------------------------------------------------------------------------- discovery seeds and the semantic ranking


def sym(file: str, qualname: str, kind: str = "method", **extra) -> Symbol:
    return Symbol(service="svc", file=file, qualname=qualname, kind=kind, start=1, end=9, **extra)


def seed(symbol: Symbol, matched: str) -> tuple[Symbol, dict]:
    return symbol, {"symbol": symbol.label(), "file": symbol.file, "matched": matched}


def confirm(pairs, ranked):
    symbols, evidence, unconfirmed = manifest.confirm_with_semantic([p[0] for p in pairs], [p[1] for p in pairs], ranked)
    return [s.qualname for s in symbols], [e["symbol"] for e in unconfirmed], evidence


STATS_REJECT = sym("svc/src/StatsService.java", "StatsService.reject")
QC_REVIEW = sym("svc/src/QcService.java", "QcService.review")
RESOLVE = sym("svc/src/Resolver.java", "Resolver.resolve")


def test_i8_a_one_word_match_the_ranking_does_not_name_is_set_aside_not_seeded():
    pairs = [seed(RESOLVE, "task identifier `Resolver.resolve`"), seed(STATS_REJECT, "task word 'rejected'")]
    kept, unconfirmed, evidence = confirm(pairs, [[QC_REVIEW], [RESOLVE]])
    assert kept == ["Resolver.resolve"] and unconfirmed == ["StatsService.reject"]
    assert [e["matched"] for e in evidence] == ["task identifier `Resolver.resolve`"]      # the ranking adds no seed


def test_i8_an_exact_match_is_never_dropped_whatever_the_ranking_says():
    pairs = [seed(STATS_REJECT, "task identifier `StatsService.reject`"), seed(RESOLVE, "task phrase 'order type' names Resolver"),
             seed(QC_REVIEW, "task API POST /qc/{id}/review")]
    assert confirm(pairs, [[sym("svc/src/Other.java", "Other.run")]])[:2] == (
        ["StatsService.reject", "Resolver.resolve", "QcService.review"], [])


@pytest.mark.parametrize("ranked", [
    [[STATS_REJECT]],                                                        # the symbol itself
    [[sym("svc/src/StatsService.java", "StatsService", kind="class")]],      # its class
    [[sym("svc/src/StatsService.java", "StatsService.approve")]],            # another member of its class
])
def test_i8_a_one_word_match_stays_when_the_ranking_names_it_or_its_class(ranked):
    assert confirm([seed(RESOLVE, "task API GET /x"), seed(STATS_REJECT, "task word 'rejected'")], ranked)[:2] == (
        ["Resolver.resolve", "StatsService.reject"], [])


def test_i8_a_function_outside_a_class_must_be_ranked_itself():
    # kit 2.15.0: its module is not its owner (a handlers module holds one handler per event; StockFlow US-202)
    create = sym("svc/domain.py", "create_product", kind="function")
    pairs = [seed(RESOLVE, "task API GET /x"), seed(create, "task word 'create'")]
    assert confirm(pairs, [[create]])[1] == []
    assert confirm(pairs, [[sym("svc/domain.py", "update_product", kind="function")]])[1] == ["domain.create_product"]
    assert confirm(pairs, [[sym("svc/domain.py", "Product", kind="class")]])[1] == ["domain.create_product"]


def test_i8_a_weak_seed_needs_a_rank_near_the_best_candidate():
    shipped = sym("svc/handlers.py", "on_order_shipped", kind="function")
    submitted = sym("svc/handlers.py", "on_po_submitted", kind="function")
    pairs = [seed(shipped, "task word 'order'"), seed(submitted, "task word 'order'")]
    kept, _, unconfirmed = manifest.confirm_with_semantic([p[0] for p in pairs], [p[1] for p in pairs],
                                                          [[shipped], [submitted]], [0.79, 0.75])
    assert [s.qualname for s in kept] == ["on_order_shipped"] and [e["symbol"] for e in unconfirmed] == ["handlers.on_po_submitted"]


def test_i8_a_companion_schema_is_weak_but_a_task_endpoint_schema_is_exact():
    line = sym("svc/models.py", "OrderLine", kind="class")
    out = sym("svc/schemas.py", "OrderOut", kind="class")
    pairs = [seed(RESOLVE, "task API GET /x"), seed(line, "shape change on entity Order (companion schema)"),
             seed(out, "shape change on entity Order (response schema of GET /orders/{order_number})")]
    assert confirm(pairs, [[RESOLVE]])[:2] == (["Resolver.resolve", "OrderOut"], ["models.OrderLine"])


def test_i8_nothing_changes_without_a_ranking_or_when_every_seed_is_a_lone_word():
    pairs = [seed(STATS_REJECT, "task word 'rejected'"), seed(QC_REVIEW, "task word 'reviews'")]
    assert confirm(pairs, [])[:2] == (["StatsService.reject", "QcService.review"], [])
    assert confirm(pairs, [[sym("svc/src/Test.java", "X.y")]])[:2] == (["StatsService.reject", "QcService.review"], [])
    test_only = sym("svc/src/test/java/StatsServiceTest.java", "StatsServiceTest.rejects")
    assert confirm([seed(RESOLVE, "task API GET /x"), seed(STATS_REJECT, "task word 'rejected'")], [[test_only]])[1] == []


# --------------------------------------------------------------------------- a table that stores a changed enum


ORDER_TYPE = sym("svc/src/OrderType.java", "OrderType", kind="class", fields={"STANDARD": "enum constant", "code": "String"})
PY_STATUS = sym("svc/models.py", "Status", kind="class", bases=["str", "enum.Enum"])
ADDRESS = sym("svc/src/Address.java", "Address", kind="class", fields={"street": "String"})


def test_i9_an_enum_is_a_type_whose_members_are_constants():
    assert manifest.is_enum_type(ORDER_TYPE) and manifest.is_enum_type(PY_STATUS)
    assert not manifest.is_enum_type(ADDRESS)
    assert not manifest.is_enum_type(sym("svc/src/OrderType.java", "OrderType.fromCode"))


def test_i9_a_table_that_only_stores_a_changed_enum_is_not_a_touched_table():
    assert manifest.stored_enums("code graph: Project references OrderType", [ORDER_TYPE]) == ["OrderType"]
    assert manifest.stored_enums("code graph: Order references Status", [PY_STATUS, ORDER_TYPE]) == ["OrderType", "models.Status"]


@pytest.mark.parametrize("why, depends_on", [
    ("seed", [ORDER_TYPE]),                                             # the model itself is a landing point
    ("references orderType", [ORDER_TYPE]),                             # it reads a field the task names
    ("code graph: Customer references Address", [ADDRESS]),             # an embedded value type has columns
    ("code graph: Customer references Address", [ORDER_TYPE, ADDRESS]),
    ("code graph: Project calls OrderType.fromCode", [sym("svc/src/OrderType.java", "OrderType.fromCode")]),
    ("code graph: Project references OrderType", []),
])
def test_i9_any_other_reason_keeps_the_table_touched(why, depends_on):
    assert manifest.stored_enums(why, depends_on) == []
