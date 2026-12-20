"""The mechanical plan check the goldfish reviewer starts from (manifest.py --check-plan, rule 40.16).

    python -m pytest tools/context/reference-tests/test_plan_check.py -q

  K  kit 2.14.0  files a step names exist (or are new tests) and are in scope; bare names resolve; ACs are carried;
                 symbols not in the code are listed; the result is a generated block under `## Goldfish review`

Portable: inline fixtures and tmp_path only, no code graph.
"""
from __future__ import annotations

import common
import manifest

SVC = "svc/src/main/java/app"
TST = "svc/src/test/java/app"
FILES = {f"{SVC}/OrderType.java", f"{SVC}/Resolver.java", f"{TST}/ResolverTest.java", "svc/docs/rules.md"}
DIRS = {SVC, TST, "svc/docs"}
MANIFEST = {"files": [f"{SVC}/OrderType.java", f"{SVC}/Resolver.java"], "supporting_files": ["svc/docs/rules.md"],
            "tests": {}, "services": {"primary": "svc", "must_change": ["svc"]}}
CODE = {"OrderType", "Resolver", "Resolver.resolve", "resolve", "CMS_STANDARD_ORDER"}


def exists(path: str) -> bool:
    return path in FILES or path in DIRS


def known(span: str) -> bool:
    bare = span.removesuffix("()")
    return bare in CODE or bare.rsplit(".", 1)[-1] in CODE


def doc(steps: str, acs: str = "| AC-1 | accept the new type | Task text |", checks: str = "- [ ] run tests") -> str:
    return ("# Change — CR-1\n\n## Change plan\n\n### Acceptance criteria\n\n| AC | Statement | Source |\n|---|---|---|\n"
            f"{acs}\n\n### Steps (only manifest files)\n\n| # | File | Change | Cites |\n|---|---|---|---|\n{steps}\n\n"
            f"### Required checks\n\n{checks}\n\n## Goldfish review\n\nVerdict: Not run\n")


GOOD = (f"| 1 | {TST}/ResolverTest.java | failing test for `CMS_NETDOWN_ORDER` | AC-1 |\n"
        f"| 2 | {SVC}/OrderType.java | add `CMS_NETDOWN_ORDER` after `CMS_STANDARD_ORDER` | AC-1 |\n"
        f"| 3 | {SVC}/Resolver.java:22 | map it in `Resolver.resolve()` | AC-1 |\n"
        f"| 4 | {TST}/NewTypeTest.java (new) | pins `OrderType` values | AC-1 |\n"
        "| 5 | — | run `python scripts/run_tests.py svc` | `workflow.required_checks` |")


def test_k1_a_plan_inside_scope_is_clean_and_lists_new_symbols_and_tests():
    r = manifest.check_plan(doc(GOOD), MANIFEST, exists, known)
    assert r["ok"] and r["problems"] == [] and r["steps"] == 5
    assert r["symbols_not_in_code"] == ["`CMS_NETDOWN_ORDER` (step 1)"]        # new in this change, named once
    assert r["new_files"] == [f"`{TST}/NewTypeTest.java` (step 4, new test)"]
    assert "workflow.required_checks" not in str(r)                            # manifest keys are not symbols


def test_k2_a_file_outside_scope_or_missing_is_a_problem():
    steps = GOOD + f"\n| 6 | {SVC}/Other.java | edit | AC-1 |\n| 7 | svc/src/main/java/app/Billing.java | edit | AC-1 |"
    r = manifest.check_plan(doc(steps), MANIFEST, lambda p: exists(p) or p.endswith("Other.java"), known)
    assert not r["ok"]
    assert any("step 6" in p and "not in the manifest's" in p for p in r["problems"])
    assert any("step 7" in p and "does not exist and is not in the manifest's scope" in p for p in r["problems"])


def test_k3_bare_and_abbreviated_file_names():
    steps = GOOD + "\n| 6 | ResolverTest.java | more cases | AC-1 |\n| 7 | Unknown.java | edit | AC-1 |" \
                   "\n| 8 | test/app/ResolverTest.java | edit | AC-1 |"
    r = manifest.check_plan(doc(steps), MANIFEST, exists, known)
    probs = " ".join(r["problems"])
    assert "step 6" not in probs                                      # resolves to the one path the plan names
    assert "step 7: `Unknown.java` matches no path" in probs
    assert "step 8: `test/app/ResolverTest.java` is not a repository path" in probs


def test_k4_an_acceptance_criterion_needs_a_step_or_a_required_check():
    acs = "| AC-1 | accept | Task text |\n| AC-2 | no production code changes | Task text |"
    assert "AC-2 is carried by no step or required check" in manifest.check_plan(doc(GOOD, acs), MANIFEST, exists,
                                                                                  known)["problems"]
    r = manifest.check_plan(doc(GOOD, acs, "- [ ] `--verify-scope` shows no src/main change (AC-2)"), MANIFEST,
                            exists, known)
    assert r["ok"]


def test_k5_no_steps_table_is_a_problem():
    r = manifest.check_plan("# Change\n\n## Change plan\n\nTBD\n", MANIFEST, exists, known)
    assert r["problems"] == ["no step rows found under `### Steps` in `## Change plan`"]


def test_k7_an_escalated_workflow_is_shown_before_the_computed_one():
    m = {"task": {"type": "feature"}, "services": {"must_change": ["svc"], "impacted": []},
         "confidence": {"overall": 0.81}, "risk": {"level": "low", "score": 2, "mandatory_gates": []}, "unknowns": [],
         "files": [], "apis": [], "dependencies": {"cross_service": []},
         "workflow": {"selected": "fast-track", "reason": "confidence 0.81 >= 0.8 and risk low"}}
    assert manifest.workflow_head(m) == ["**fast-track** — confidence 0.81 >= 0.8 and risk low"]
    m["builder_notes"] = {"final_workflow": {"selected": "plan-approve-execute", "reason": "BR-01 changes"}}
    head = manifest.workflow_head(m)
    assert head[0].startswith("**Effective: plan-approve-execute** — escalated by the builder") and "BR-01" in head[0]
    assert head[-1].startswith("**fast-track** (computed)")
    assert "plan-approve-execute (escalated from fast-track)" in manifest.render_summary(m)
    m["builder_notes"] = {"final_workflow": {"selected": "fast-track"}}               # never a downgrade
    assert manifest.workflow_head(m)[0].startswith("**fast-track** —")


def test_k6_the_result_is_a_generated_block_under_goldfish_review(tmp_path):
    (tmp_path / "change.md").write_text(doc(GOOD), encoding="utf-8")
    r = manifest.check_plan(doc(GOOD), MANIFEST, exists, known)
    manifest.write_plan_check(tmp_path, r)
    manifest.write_plan_check(tmp_path, r)                               # rewritten in place, never duplicated
    text = (tmp_path / "change.md").read_text(encoding="utf-8")
    assert text.count("### Plan check") == 1 and "Verdict: Not run" in text
    block = common.read_generated_block(text, "plan-check")
    assert block.startswith("### Plan check") and "No mechanical problem" in block
    assert text.index("## Goldfish review") < text.index("### Plan check")
