"""Workflow regressions use local fixtures and the same installed and source contracts."""
from datetime import date
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

import analysis_evidence as ae
import common
import manifest as m
import workflow as w


def test_k14_history_uses_two_processes_for_100_paths(tmp_path):
    calls = []

    def git(*args):
        calls.append(args)
        return subprocess.check_output(["git", *args], cwd=tmp_path, encoding="utf-8")

    git("init", "-q")
    paths = [f"file [{i}].src" for i in range(100)]
    for i in range(4):
        for path in paths[i:]:
            (tmp_path/path).write_bytes(str(i).encode())
        git("add", ".")
        git("-c", "user.name=test", "-c", "user.email=test@example.org", "-c", "commit.gpgSign=false",
            "commit", "-qm", f"pass | {i}")
    (tmp_path/paths[0]).write_bytes(b"dirty")
    calls.clear()
    rows = ae.history(paths, git)
    assert len(calls) == 2 and len(rows) == 100
    assert rows[0]["commits"] == 1 and rows[0]["uncommitted_changes"]
    assert rows[-1]["commits"] == 4 and not rows[-1]["uncommitted_changes"]
    assert [x["subject"] for x in rows[-1]["recent"]] == ["pass | 3", "pass | 2", "pass | 1"]


def test_k09_semantic_corroboration_cannot_override_explicit_evidence():
    hits = [dict(service="second", score=1, file=f"x/{i}.src", via="code hybrid") for i in range(2)]
    def choose(terms, rows):
        return ae.eligible_service("first", {"first": 1}, terms, rows, False, ["first", "second"])
    assert choose({}, hits) == ("second", {"semantic:second": 2})
    assert choose({}, hits[:1])[0] == "first"
    assert choose({"apis": ["exact"]}, hits)[0] == "first"
    assert choose({}, hits + [dict(h, service="first") for h in hits])[0] == "first"
    assert ae.qualified_target(["second:Type.method"], ["first", "second"], None) == "second"
    assert ae.qualified_target(["first:x", "second:y"], ["first", "second"], None) is None


def test_k10_typed_caller_remains_focused_among_homonyms(monkeypatch):
    roots = [common.Symbol("svc", f"{i}.src", f"C{i}.save", "method", 1, 3) for i in range(2)]
    callers = [common.Symbol("svc", f"call{i}.src", f"entry{i}", "function", 1, 2,
                             refs={"save"}) for i in range(101)]
    idx = SimpleNamespace(symbols=roots+callers,
                          dependents=lambda *a: {s.key: (s, 1, "save") for s in callers})
    typed = callers[-1]
    monkeypatch.setattr(m, "graph_dependents", lambda *a, **kw: {typed.key: (typed, 1, "extracted")})
    found, review = m.impact_dependents("svc", idx, roots[:1], {roots[0].key}, 3)
    assert len(found) == 101 and len(review) == 100 and typed.key not in review


def test_k11_discovery_is_distinct_from_test_evidence():
    weights = {"test_evidence": .2, "intent": .8}
    for tests in (0, 1):
        assert ae.discovery_confidence({"test_evidence": tests, "intent": .9}, weights) == .9


@pytest.mark.parametrize("text,expected", [("Print user credentials", True), ("new privileged operation", True),
                                           ("create a new endpoint", True), ("add a table", False),
                                           ("change pagination", False)])
def test_k12_gate_from_intent(text, expected):
    gates = m.mandatory_gates(contract_schemas=[], event_payloads=[], schema_apis=False, tables=[],
                              has_migrations=False, path_identifiers=set(), invalid_event_contract=False,
                              touches_events=False, intent=text)
    assert bool(gates) == expected
    if expected:
        assert gates[0][:2] == ("security_sensitive", "guarded")


def test_k12_late_change_reports_only_path(tmp_path):
    (tmp_path/"a").write_text("log(accessToken)", encoding="utf-8")
    assert ae.sensitive_edits(tmp_path, ["a"], None, None) == ["a"]
    assert ae.sensitive_edits(tmp_path, ["a"], "a"*40, lambda *a: "+newPageSize") == []
    assert ae.sensitive_edits(tmp_path, ["a"], "a"*40, lambda *a: "-checkPassword()") == ["a"]


def test_k13_read_only_excludes_writers(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["manifest", "--read-only", "--release-files", "t"])
    monkeypatch.setattr(m, "update_reservations", lambda *a: pytest.fail("unexpected mutation"))
    with pytest.raises(SystemExit) as exc:
        m.main()
    assert exc.value.code == 2
    assert ae.scope_blocks({"other_writers": ["f"], "files": ["g"], "freshness": ["old"]}) == {
        "isolate_writers": ["f"], "refresh": ["old"]}


def test_k16_k17_symbol_origins_and_behavior_claims(monkeypatch):
    monkeypatch.setattr(m, "analysis_targets", lambda: ["shared", "unit"])
    def index(service):
        names = ["Alpha.read", "Other.save"] if service == "shared" else ["Local.save"]
        return SimpleNamespace(symbols=[common.Symbol(service, f"{service}.src", n, "method", 5, 8)
                                        for n in names], class_fields={})
    monkeypatch.setattr(m, "symbol_index", index)
    doc = ("## Change plan\n### Steps\n| # | File | Change | Cites |\n|---|---|---|---|\n"
           "| 1 | unit/New.src | `Alpha.read()` throws on empty input | AC-1 |\n"
           "| 2 | unit/New.src | `Lib.parse()` returns null | AC-1 |\n"
           "| 3 | unit/New.src | `New` `save()` `Misspelled()` | AC-1 |\n")
    cfg = {"external_symbols": {"Lib.parse()": "Lib 5.4 API"}}
    plan = dict(external_symbols=ae.dependency_sources(cfg), files=["unit/New.src"],
                scope_proposal=[{"path": "unit/New.src", "action": "create"}])
    monkeypatch.setattr(m, "reservation_path", lambda x: x)
    result = m.check_plan(doc, plan, lambda p: False, m._symbol_lookup(plan))
    assert all(len(x) == 1 for x in result["symbol_sources"].values())
    assert len(result["behavior_checks"]) == 2 and "shared.src:5" in str(result["symbol_sources"])
    assert len(result["symbols_not_in_code"]) == 1 and "Misspelled" in result["symbols_not_in_code"][0]
    with pytest.raises(ValueError):
        ae.dependency_sources({"external_symbols": {"Lib.parse()": "guess"}})


def test_k18_construction_factory_and_test_consumers():
    model = common.Symbol("lib", "lib/model.src", "Model", "class", 1, 3)
    helper = common.Symbol("client", "client/setup.src", "buildModel", "function", 1, 2, signature="Model buildModel()")
    index = SimpleNamespace(symbols=[helper], texts={"test/A": "buildModel()", "test/B": "inject(Model)",
                                                   "test/C": "OtherModel", "work": "Model()"})
    found = ae.test_consumers([model], ["client"], lambda _: index, lambda x: x.startswith("test/"))
    assert found == {"client": ["test/A", "test/B"]}


def sample():
    return dict(task={"id": "r", "type": "bug"}, risk={"level": "high"}, revision=0,
                workflow={"selected": "guarded"}, services={"must_change": ["lib"], "impacted": ["client"]},
                dependencies={"links": ["a"]}, freshness={"source_state": "A"})


def test_k21_k22_human_status_bound_to_reviewed_inputs_and_local_authority():
    obj = sample()
    targets = {"lib": {"owner": "Sam"}, "client": {"owner": "Lee", "delegates": [
        dict(name="Mo", approved_by="Lee", expires="2026-12-31")]}}
    doc = ("## Decision\n| **Status** | Pending Approval |\n| **Implementer** | Kay |\n"
           "| **Approval** | Approved by Jo 2026-01-01 |\n| **Review digest** | DIGEST |\n"
           "| **Owner sign-off** | lib: Sam 2026-01-01; client: Mo 2026-01-01 |\n"
           "| **Approval expires** | 2026-12-31 |\n## Change plan\nReviewed plan\n")
    def check(text):
        return w.decision(obj, {"revision": 0, "files": {}}, text, targets, today=date(2026, 2, 1))
    assert check(doc)["status"] == "Pending Approval"
    signed = doc.replace("DIGEST", check(doc)["review_digest"])
    assert check(signed)["status"] == "Approval recorded" and not check(signed)["authorization"]
    assert check(signed.replace("Mo ", "Kay "))["missing_signers"] == ["client"]
    assert check(signed.replace("by Jo", "by Kay"))["status"] == "Pending Approval"
    assert check(signed.replace("Approved", "Rejected"))["status"] == "Rejected"
    assert "Expired" in check(signed.replace("2026-12-31", "2026-01-31"))["status"]
    assert check(signed + "revision")["status"] == "Pending Approval"
    obj["revision"] = 1
    assert check(signed)["status"] == "Pending Approval"
    obj["revision"] = 0
    targets["lib"]["owner"] = "Updated"
    assert check(signed)["status"] == "Pending Approval"


def test_k25_large_handoff_lossless_under_byte_limit():
    obj = sample()
    obj["dependencies"]["details"] = '漢🙂"\\' * 74000
    obj["tests"] = ["preserve"]
    policy = {"models": {w.BUILD_ROLE: ["primary"]}}
    packet = w.handoff(obj, w.BUILD_ROLE, policy, plan="plan" * 60500)
    parts = [packet] + [w.handoff(obj, w.BUILD_ROLE, policy, page=i, expected=packet["packet_sha256"],
                                   plan="plan" * 60500) for i in range(2, packet["pages"]+1)]
    assert all(len(w.compact(p).encode()) + 1 <= 131072 for p in parts)
    full = json.loads("".join(p["fragment"] for p in parts))
    assert w.digest(full) == packet["packet_sha256"] and full["decision"]["tests"] == ["preserve"]
    assert full["evidence"]["dependencies"] == obj["dependencies"]
    with pytest.raises(ValueError):
        w.handoff(obj, w.BUILD_ROLE, policy, page=2, expected=packet["packet_sha256"])


def test_k34_builder_delta_invalidated_by_model_or_source_change():
    old = sample()
    policy = {"models": {w.BUILD_ROLE: ["primary"]}}
    for state in (dict(source_state="B"), dict(model="other")):
        data = w.handoff(dict(old, freshness=state), w.BUILD_ROLE, policy, prior=old, receipt=w.digest(old))
        assert data["reset_evidence"] and data["evidence"]["dependencies"] == old["dependencies"]


def test_k36_eol_and_binary_protection(tmp_path):
    path = tmp_path/"record"
    path.write_bytes(b"hello\r\n")
    assert ae.text_bytes(path, "line\n", lambda *a: "", tmp_path) == b"line\r\n"
    assert ae.text_bytes(path, "line\r\n", lambda *a: "record\0eol\0lf\0", tmp_path) == b"line\n"
    path.write_bytes(b"binary\0")
    with pytest.raises(ValueError):
        ae.text_bytes(path, "line", lambda *a: "", tmp_path)


def test_k27_focus_status_without_discovery(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["manifest", "--task", "Small task", "--out", str(tmp_path), "--focus-status"])
    monkeypatch.setattr(m, "analyse", lambda *a, **kw: pytest.fail("unexpected discovery"))
    assert m.main() == 0
    data = json.loads(capsys.readouterr().out)
    assert not data["eligible"] and data["missing"] and not list(tmp_path.iterdir())



def test_k19_only_edits_require_direct_behavior_checks():
    symbols = [common.Symbol("x", f"{s}.src", "execute", "function", 1, 1) for s in ("edit", "review")]
    data = m._test_roles(symbols, ["edit.src"])
    assert data == {"behavioural_check_targets": ["edit.execute"], "review_only_targets": ["review.execute"]}
    assert len(m._test_roles(symbols, ["edit.src", "review.src"])["behavioural_check_targets"]) == 2


def test_k24_preserve_notes_but_invalidate_stale_evidence():
    prior = dict(sample(), files=["a"], builder_notes={"preserve": ["limit"]}, evidence_review={"old": True})
    current = dict(sample(), files=["b"])
    m.inherit_notes(prior, current)
    m.inherit_notes(prior, current)
    assert current["builder_notes"] == {"preserve": ["limit"]} and current["notes_require_review"]
    assert "evidence_review" not in current
    with pytest.raises(ValueError):
        m.inherit_notes(prior, dict(current, task={"id": "other"}))


def test_k37_preserve_attributed_type_and_resolve_only_unique_aliases():
    intake = "## Intake classification\n| **Type** | Bug |\n"
    assert m.intake_type(intake) == "bug" and m.intake_type(intake, "feature") == "feature"
    entries = [("app.max-size", "a")]
    assert m.config_alias("APP_MAX_SIZE", entries) == "app.max-size"
    assert not m.config_alias("MAX_SIZE", entries)
    assert not m.config_alias("APP_MAX_SIZE", entries + [("appMax.size", "b")])


def test_k17_reject_stale_or_missing_behavior_citations(tmp_path, monkeypatch):
    import hashlib
    monkeypatch.setattr(m, "ROOT", tmp_path)
    contract = tmp_path/"contract.txt"
    contract.write_bytes(b"empty input raises an error\r\n")
    sha = hashlib.sha256(b"empty input raises an error\n").hexdigest()
    inputs = dict(files=["app/main.src"], behavior_citations=True)
    doc = ("## Change plan\n### Steps\n| # | File | Change | Cites |\n|---|---|---|---|\n"
           "| 1 | app/main.src | `Lib.read()` throws on empty input | AC-1 |\n")
    def check():
        return m.check_plan(doc, inputs, lambda _: True, lambda _: True)
    assert not check()["ok"]
    doc += ("### Behavior evidence\n| Step | Symbol | Source | SHA256 | Outcome |\n|---|---|---|---|---|\n"
            f"| 1 | Lib.read() | contract.txt:1 | {sha} | Empty input raises an error |\n")
    assert check()["ok"]
    contract.write_bytes(b"empty input returns a value\n")
    assert not check()["ok"] and "changed" in str(check()["problems"])
