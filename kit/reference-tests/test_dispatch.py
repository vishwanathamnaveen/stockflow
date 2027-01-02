"""Small handoffs preserve decision fields, review and source verification."""
import pytest
import workflow as w

ROLE = w.BUILD_ROLE
POLICY = {"models": {ROLE: ["primary", "secondary"], "change-judge": ["judge"]},
          "handoff": {"max_context_bytes": 9000, "max_output_tokens": 32}}
M = dict(task={"id": "t1", "type": "bug"}, services={"must_change": ["a"]},
         files=["a/logic.ext"], unknowns=["open"], workflow={"selected": "guarded"},
         risk={"level": "high"}, tests=["suite"], dependencies={"shared": ["origin"]},
         builder_notes={"preserve": ["access control"]}, evidence_review={"criteria": {"AC-1": "check"}})


def test_handoff_delta_preserves_decisions_and_independence():
    old = dict(M, config=["retired"])
    packet = w.handoff(old, ROLE, POLICY)
    changed = dict(M, dependencies={"shared": ["new"]})
    current = w.handoff(changed, ROLE, POLICY, prior=old, receipt=packet["manifest_sha256"])
    assert current["evidence"] == {"dependencies": changed["dependencies"]}
    assert current["removed"] == ["config"]
    assert current["decision_sha256"] == w.view(changed, "full")["decision_sha256"]
    assert w.handoff(changed, "change-judge", POLICY)["independent_review"]
    for role, receipt in [(ROLE, "bad"), ("change-judge", w.digest(old))]:
        with pytest.raises(ValueError):
            w.handoff(changed, role, POLICY, prior=old, receipt=receipt)
    with pytest.raises(ValueError):
        w.handoff(dict(M, task={"id": "t2"}), ROLE, POLICY, prior=old, receipt=w.digest(old))


def test_handoff_limits_role_and_provider_output():
    with pytest.raises(ValueError, match="context budget"):
        w.handoff(M, ROLE, dict(POLICY, handoff={"max_context_bytes": 10}))
    with pytest.raises(ValueError, match="approved"):
        w.handoff(M, ROLE, POLICY, selected="unreviewed")
    h = w.handoff(M, ROLE, POLICY, selected="secondary")
    usage = dict(models=["secondary"], calls=1, tokens={"output": 32})
    assert w.check_receipt(h, usage)["verified"]
    for kwargs in [{"calls": 2}, {"models": ["primary"]}, {"tokens": {"output": 33}}]:
        with pytest.raises(ValueError):
            w.check_receipt(h, dict(usage, **kwargs))


ROW = "| 1 | a/logic.ext | edit | AC-1 |"
DOC = ("## Decision\n\nPending\n\n## Change plan\n### Acceptance criteria\n| AC | Statement |\n"
       "|---|---|\n| AC-1 | preserve |\n### Steps\n| # | File | Change | Cites |\n|---|---|---|---|\n"
       + ROW + "\n\n## Goldfish review\nPending\n")


def test_repair_revalidates_complete_plan():
    m = dict(M, tests={})
    del m["evidence_review"]
    def apply(doc, a, b, binding=None):
        delta = dict(plan_binding=binding or w.digest([m, doc]), edits=[{"from": a, "to": b}])
        return w.repair_plan(doc, m, delta, lambda p: True, lambda s: True)
    new = ROW.replace("edit", "preserve current behavior")
    assert apply(DOC, ROW, new) == DOC.replace(ROW, new)
    for source, a, b in [(DOC, ROW, new.replace("AC-1", "other")), (DOC, ROW, new + "\n## Decision"),
                         (DOC, ROW, new.replace("a/logic.ext", "a/missing.ext")),
                         (DOC, "Pending", "Ready"), (DOC + "\nApproved by A", ROW, new)]:
        with pytest.raises(ValueError):
            apply(source, a, b)
    with pytest.raises(ValueError, match="stale"):
        apply(DOC, ROW, new, "superseded")


def test_lite_handoff_retains_cross_service_citations_without_expanding_permission():
    edge = {"source": "a", "target": "b", "location": "a/source.ext:10", "resolution": "inferred"}
    m = dict(M, workflow={"selected": "clarify"}, dependencies={"service_call_review": [edge]})
    packet = w.handoff(m, ROLE, POLICY)
    assert packet["evidence"]["dependencies"]["service_call_review"] == [edge]
    assert packet["decision"]["services"]["must_change"] == ["a"]
    assert packet["decision"]["effective_workflow"] == "clarify"
    cleared = w.handoff(dict(m, dependencies={}), ROLE, POLICY, prior=m, receipt=packet["manifest_sha256"])
    assert "dependencies" in cleared["removed"]
