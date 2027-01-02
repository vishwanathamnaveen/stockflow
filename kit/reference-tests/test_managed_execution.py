"""Host transitions use the installed evidence formats. No language-specific fixture."""
import json
import sys

import pytest
import yaml

import common
import manifest
import verification
import workflow as w


@pytest.fixture
def run(monkeypatch, tmp_path):
    root = tmp_path.resolve()
    folder = root / "changes/T"
    local, quality = root / "var/context", root / "var/quality"
    for path in [folder, local, quality, root / "config", root / ".claude"]:
        path.mkdir(parents=True)
    for module in [w, verification]:
        monkeypatch.setattr(module, "ROOT", root)
        monkeypatch.setattr(module, "LOCAL_STATE", local)
    monkeypatch.setattr(w, "head_commit", lambda: "base")
    monkeypatch.setattr(w, "model_for", lambda *args: "approved")
    monkeypatch.setattr(manifest, "_symbol_lookup", lambda m: lambda s: True)
    monkeypatch.setattr(manifest, "reservations", lambda: {"part/source": "T"})
    monkeypatch.setattr(common, "analysis_targets", lambda: {"a": {}, "b": {}})
    monkeypatch.setattr(common, "code_targets", lambda: ["a", "b"])
    monkeypatch.setattr(common, "service_prefix", lambda t: {"a": "part/", "b": "part/child/", "common": ""}[t])
    monkeypatch.setattr(verification, "task_suites", lambda task: ["a"])
    (root / "part").mkdir()
    (root / "part/source").write_text("start")
    files = {"part/source": "v1"}
    monkeypatch.setattr(w, "product_files", lambda: files.copy())
    for module in [common, verification]:
        monkeypatch.setattr(module, "test_revision", lambda: files.copy())
    (root / "config/services.yaml").write_text("services: {}")
    (root / ".claude/config.yaml").write_text("brownfield: {phase_policy: {}}")
    baseline = {"files": files.copy(), "revision": 0, "dependencies": {}}
    m = {"task": {"id": "T", "type": "bug", "objective": "change"}, "files": list(files), "risk": {"level": "low"},
         "dependencies": {"direct": [], "cross_service": []}, "freshness": {"code_graph": "fresh"},
         "services": {"must_change": ["a"], "primary": "a", "impacted": []}, "seeds": {"explicit_seeds": ["seed"], "semantic_search": {"ran": True}},
         "builder_notes": {"extra_required_checks": ["extra"]},
         "workflow": {"selected": "fast-track", "policy_version": w.WORKFLOW_POLICY_VERSION, "required_checks": ["check"]}}
    (folder / "context-manifest.yaml").write_text(yaml.safe_dump(m))
    (folder / "baseline.json").write_text(json.dumps(baseline))
    doc = ("## Decision\n| Status | Ready |\n## Change plan\n### Steps\n| Step | File | Action |\n"
           "|---|---|---|\n| 1 | part/source | Correct behavior |\n## Goldfish review\nVerdict: CLEAR\n")
    (folder / "change.md").write_text(doc)
    state = {}
    monkeypatch.setattr(manifest, "ROOT", root)
    monkeypatch.setattr(manifest, "source_state_files", lambda: files.copy())
    monkeypatch.setattr(manifest, "product_files", lambda hashes: hashes)
    monkeypatch.setattr(manifest, "analyse", lambda *args, **kwargs: m)
    monkeypatch.setattr(manifest, "service_graph", lambda: {})
    monkeypatch.setattr(manifest.sg, "freshness", lambda: {"state": "fresh"})
    monkeypatch.setattr(manifest.ae, "sensitive_edits", lambda *args: False)
    monkeypatch.setattr(manifest, "refresh_in_progress", lambda: False)

    def suite(attempt, failed=False, task=None):
        run = dict(attempt=attempt, task=task, unchanged=True, revision=files.copy(), suites={})
        for name in ("a", "b"):
            row = dict(status="passed", verification="passed", tests_executed=1, exit_code=0)
            if failed and name == "b":
                row.update(status="failed", verification="assertion_failure", exit_code=1)
            for field, suffix in [("coverage", "coverage.json"), ("junit", "junit.xml")]:
                path = quality / f"{name}-{suffix}"
                path.write_text(attempt)
                row[field] = common.file_digest(path)
            run["suites"][name] = row
        (local / "test-results.json").write_text(json.dumps(run))
        if attempt != "base":
            monkeypatch.setattr(sys, "argv", ["manifest.py", "--verify-scope", "T", "--out", str(folder)])
            assert manifest.main() == 0

    def transition(phase, finish=False, **kwargs):
        nonlocal state
        token = state["pending"]["token"] if finish else None
        if kwargs.get("receipt") is not None:
            kwargs["receipt"].setdefault("token", token)
        state = w.managed_transition(folder, m, state, phase, finish=token, **kwargs)
        return state

    def start():
        suite("base")
        transition("baseline")
        transition("baseline", True, receipt=reviews("goldfish-reviewer"))
        transition("implement")
        files["part/source"] = "v2"
        transition("implement", True)
        return transition("verify")

    transition.start = start
    transition.suite = suite
    transition.files = files
    transition.folder = folder
    transition.success = lambda: w.managed_success(folder, m, baseline, state)
    return transition


def reviews(*roles, failure=False):
    rows = [dict(role=role, session=role, verdict="PASS") for role in roles]
    if failure:
        rows[0].update(verdict="FAIL", finding="missing assertion")
    return dict(writer="author", reviews=rows)


def test_failed_regression_can_repair_and_requires_fresh_full_suite_and_review(run):
    run.start()
    run.suite("red", failed=True)
    assert run("verify", True)["next"] == "repair"
    run("repair")
    run.files["part/source"] = "v3"
    run("repair", True)
    run("verify")
    with pytest.raises(ValueError, match="scope check"):
        run("verify", True)
    run.suite("red")
    with pytest.raises(ValueError, match="new full regression"):
        run("verify", True)
    run.suite("green", task="T")
    with pytest.raises(ValueError, match="full regression evidence"):
        run("verify", True)
    run.suite("green")
    with pytest.raises(ValueError, match="additional checks"):
        run("verify", True, receipt={"passed_checks": ["check"]})
    run("verify", True, receipt={"passed_checks": ["check", "extra"]})
    run("review")
    with pytest.raises(ValueError, match="missing independent"):
        run("review", True, receipt=reviews("change-judge"))
    with pytest.raises(ValueError, match="stale host"):
        run("review", True, receipt={"token": "old"})
    run("review", True, receipt=reviews("change-judge", "code-review-agent"))
    with pytest.raises(ValueError, match="completed managed review"):
        run.success()
    run("close")
    assert run("close", True)["next"] == "done"
    assert run.success() == 1
    run.files["part/source"] = "v4"
    with pytest.raises(ValueError, match="completed managed review"):
        run.success()


def test_managed_approval_and_scope_are_live(run):
    path = run.folder / "change.md"
    original = path.read_text()
    path.write_text(original.replace("Ready", "Pending Approval"))
    with pytest.raises(ValueError, match="Pending Approval"):
        run("baseline")
    path.write_text(original)
    run.start()
    run.files["outside"] = "unreviewed"
    with pytest.raises(ValueError, match="unreserved"):
        run("verify", True)


@pytest.mark.parametrize("limit", [0, 1, 3])
def test_repair_budget_stops_instead_of_authorizing_extra_attempt(run, limit):
    (w.ROOT / ".claude/config.yaml").write_text(yaml.safe_dump({"brownfield": {"phase_policy": {"repair_budget": limit}}}))
    run.start()
    for i in range(limit + 1):
        run.suite(f"failed-{i}", failed=True)
        state = run("verify", True)
        if i < limit:
            assert state["next"] == "repair"
            run("repair")
            run.files["part/source"] = f"edited-{i}"
            run("repair", True)
            run("verify")
    assert state["next"] == "needs_human" and state["stopped"] and state["repairs"] == limit


def test_fresh_independent_reviews_after_a_finding(run):
    run.start()
    run.suite("green")
    run("verify", True, receipt={"passed_checks": ["check", "extra"]})
    run("review")
    failed = reviews("change-judge", "code-review-agent", failure=True)
    with pytest.raises(ValueError, match="--repair"):
        run("review", True, receipt=failed)
    assert run("review", True, receipt=failed, repair=True)["next"] == "repair"
    run("repair")
    run.files["part/source"] = "new"
    run("repair", True)
    run("verify")
    run.suite("new")
    run("verify", True, receipt={"passed_checks": ["check", "extra"]})
    run("review")
    with pytest.raises(ValueError, match="independent fresh"):
        run("review", True, receipt=reviews("change-judge", "code-review-agent"))


def test_guarded_security_and_reviewer_independence():
    m = {"workflow": {"selected": "guarded"}}
    state = {"completed": []}
    with pytest.raises(ValueError, match="security-agent"):
        w._reviews(m, state, reviews("change-judge", "code-review-agent"), "review")
    rows = reviews("change-judge", "code-review-agent", "security-agent")
    assert w._reviews(m, state, rows, "review")[0] is False
    rows["writer"] = "change-judge"
    with pytest.raises(ValueError, match="independent fresh"):
        w._reviews(m, state, rows, "review")


def test_legacy_journal_cannot_skip_plan_review(run):
    state = run.start()
    del state["managed_protocol"]
    with pytest.raises(ValueError, match="old journal"):
        run("verify", True)


@pytest.mark.parametrize("reserved,error", [
    ("changes/t/decision-ledger.md", "reserve planned"),
    ("part/child/tests/test_case", "disabled execution"),
    ("shared/tests/test_case", "common in must_change"),
])
def test_managed_writes_respect_target_owner_even_for_tests(run, monkeypatch, reserved, error):
    monkeypatch.setattr(common, "analysis_targets", lambda: {"a": {}, "b": {}, "common": {}})
    monkeypatch.setattr(manifest, "reservations", lambda: {reserved: "T"})
    (w.ROOT / ".claude/config.yaml").write_text("brownfield: {enabled_services: [a]}")
    with pytest.raises(ValueError, match=error):
        run.start()


def test_blocking_plan_record_consumes_phase_and_stops(run):
    run.suite("base")
    run("baseline")
    state = run("baseline", True, receipt=reviews("goldfish-reviewer", failure=True), spent=4)
    assert state["next"] == "needs_human" and state["spent"] == 4 and not state.get("pending")


def test_pending_product_question_blocks_execution(run):
    (run.folder / "clarifications.yaml").write_text('answers: [{key: "product:scope", question: "Scope?"}]')
    with pytest.raises(ValueError, match="pending product decision"):
        run("baseline")
