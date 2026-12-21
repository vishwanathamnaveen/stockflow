"""The scope metric of the context engine and the one-document change layout.

    python -m pytest tools/context/reference-tests/test_scope_rules.py -q

  P  kit 2.8.0  precision is scored on edit candidates, recall on the review fence (evaluate.scope_accuracy)
  C  kit 2.8.0  verification, scope check, evaluation and command audit live in change.md and the ledger

Portable: inline fixtures and tmp_path only, no code graph.
"""
from __future__ import annotations

import common
import evaluate
import manifest
import yaml


# --------------------------------------------------------------------------- P: precision on edit candidates

FENCE = [f"svc/src/{n}.java" for n in ("A", "B", "C", "D")] + ["svc/src/test/java/ATest.java"]
EPISODE = {"files_changed": ["svc/src/A.java", "docs/rules.md", "svc/src/test/java/ATest.java"]}


def test_p1_a_manifest_without_edit_candidates_scores_as_before():
    acc = evaluate.scope_accuracy({"files": FENCE, "supporting_files": ["docs/rules.md"]}, EPISODE)
    assert (acc["predicted"], acc["changed"], acc["hit"], acc["recall"], acc["precision"], acc["missed"]) == \
        (5, 2, 2, 1.0, 0.4, [])                                     # tests are left out on both sides
    assert acc["review_precision"] == acc["precision"] and acc["precision_basis"] == "files"


def test_p1_precision_moves_to_edit_candidates_and_recall_stays_on_the_fence():
    m = {"files": FENCE, "supporting_files": ["docs/rules.md"], "edit_candidates": ["svc/src/A.java", "docs/rules.md"]}
    acc = evaluate.scope_accuracy(m, EPISODE)
    assert acc["recall"] == 1.0 and acc["review_precision"] == 0.4          # the old measure, still reported
    assert acc["precision"] == 1.0 and acc["precision_basis"] == "edit_candidates"
    assert (acc["edit_candidates"], acc["edit_hit"]) == (2, 2)


def test_p1_an_edit_outside_the_fence_is_a_recall_miss_whatever_the_precision():
    m = {"files": ["svc/src/A.java"], "edit_candidates": ["svc/src/A.java"]}
    acc = evaluate.scope_accuracy(m, {"files_changed": ["svc/src/A.java", "svc/src/Z.java"]})
    assert acc["recall"] == 0.5 and acc["missed"] == ["svc/src/Z.java"] and acc["precision"] == 1.0


# --------------------------------------------------------------------------- C: one document per change

CHANGE = "# Change — CR-1\n\n## Task text\n\n> do it\n\n## Impact analysis\n\nimpact\n\n## Change plan\n\nplan\n"
SCOPE = {"task_id": "CR-1", "within_scope": True, "grew": {}, "new_test_files": [], "no_longer_reached": [],
         "checked_at_commit": "abc1234", "freshness": {"code_graph": "fresh"}}
MANIFEST = {"task": {"id": "CR-1", "objective": "do it"}, "workflow": {"selected": "fast-track"},
            "confidence": {"overall": 0.9, "critical_gaps": []}, "risk": {"level": "low"}, "unknowns": [],
            "seeds": {"semantic_search": {"ran": True}}, "files": ["svc/src/A.java"]}
SUCCESS = {"task_id": "CR-1", "outcome": "success", "files_changed": ["svc/src/A.java"], "repair_iterations": 0}
LEDGER = ("# Decision ledger — CR-1\n\n| # | Date | Phase | Decision | Reason / evidence | By |\n|---|---|---|---|---|---|\n"
          "| 1 | 2026-01-01 | intake | typed | text | builder |\n\n## Command audit\n\n"
          "| Date | Command | What and why | Validation | Open items | Next command | By |\n|---|---|---|---|---|---|---|\n")


def test_c1_a_generated_block_is_added_then_replaced_and_the_rest_is_kept():
    doc = common.put_section_block(CHANGE, "Verification", "scope-check", "first", "tool")
    assert doc.startswith(CHANGE.rstrip()) and "## Verification" in doc
    assert common.read_generated_block(doc, "scope-check") == "first"
    doc = doc.replace("<!-- generated:scope-check:end -->", "<!-- generated:scope-check:end -->\n\nchecks: green")
    doc = common.put_section_block(doc, "Verification", "scope-check", "second", "tool")
    assert common.read_generated_block(doc, "scope-check") == "second" and doc.count("generated:scope-check:start") == 1
    assert "checks: green" in doc and "first" not in doc
    doc = common.put_section_block(doc, "Evaluation", "evaluation", "score", "tool")
    assert doc.index("## Verification") < doc.index("## Evaluation")
    assert common.read_generated_block(CHANGE, "scope-check") is None


def test_c1_a_block_goes_under_a_heading_the_agent_already_wrote_and_before_a_later_section():
    doc = CHANGE + "\n## Verification\n\ntests first: red then green\n"
    doc = common.put_section_block(doc, "Verification", "scope-check", "ok", "tool")
    assert doc.count("## Verification") == 1 and "tests first: red then green" in doc
    late = common.put_section_block(CHANGE + "\n## Evaluation\n\nscore\n", "Verification", "scope-check", "ok", "tool",
                                    before="Evaluation")
    assert late.index("## Verification") < late.index("## Evaluation")


def test_c2_the_scope_check_is_written_into_change_md_and_read_back(tmp_path):
    (tmp_path / "change.md").write_text(CHANGE, encoding="utf-8")
    where = manifest.write_scope_check(tmp_path, SCOPE)
    assert where.endswith("change.md (## Verification -> Scope check)") and not (tmp_path / "scope-check.yaml").exists()
    assert "Within the approved scope" in (tmp_path / "change.md").read_text(encoding="utf-8")
    assert common.scope_check_result(tmp_path) == SCOPE
    grew = {**SCOPE, "within_scope": False, "grew": {"files": ["svc/src/Z.java"], "risk": "low -> medium"}}
    manifest.write_scope_check(tmp_path, grew)                      # a re-run replaces the block
    doc = (tmp_path / "change.md").read_text(encoding="utf-8")
    assert doc.count("### Scope check") == 1 and "**Scope grew** — files: svc/src/Z.java; risk: low -> medium" in doc
    assert common.scope_check_result(tmp_path) == grew


def test_c2_a_folder_from_an_older_kit_keeps_its_scope_check_file(tmp_path):
    (tmp_path / "change.md").write_text(CHANGE, encoding="utf-8")
    (tmp_path / "scope-check.yaml").write_text("within_scope: false\n", encoding="utf-8")
    assert manifest.write_scope_check(tmp_path, SCOPE).endswith("scope-check.yaml")
    assert "generated:scope-check" not in (tmp_path / "change.md").read_text(encoding="utf-8")
    assert common.scope_check_result(tmp_path) == SCOPE
    assert common.scope_check_result(tmp_path / "none") is None


def test_c3_verification_needs_text_of_its_own(tmp_path):
    doc = tmp_path / "change.md"
    doc.write_text(CHANGE, encoding="utf-8")
    assert not common.verification_recorded(tmp_path)
    manifest.write_scope_check(tmp_path, SCOPE)                     # the generated scope check alone is not evidence
    assert not common.verification_recorded(tmp_path)
    text = doc.read_text(encoding="utf-8")
    doc.write_text(text + "\n### Checks\n\n<!-- to fill -->\n{{required checks}}\n", encoding="utf-8")
    assert not common.verification_recorded(tmp_path)               # placeholders and comments are not evidence
    doc.write_text(text + "\n### Checks\n\n- `mvn test`: exit 0\n", encoding="utf-8")
    assert common.verification_recorded(tmp_path)
    doc.write_text(CHANGE, encoding="utf-8")
    (tmp_path / "verification.md").write_text("checks green", encoding="utf-8")
    assert common.verification_recorded(tmp_path)                   # older layout


def test_c4_command_audit_rows_in_the_ledger_are_counted(tmp_path):
    ledger = tmp_path / "decision-ledger.md"
    assert common.ledger_audit_rows(tmp_path) == 0
    ledger.write_text(LEDGER + "| {{YYYY-MM-DD}} | {{/command}} | | | | | |\n", encoding="utf-8")
    assert common.ledger_audit_rows(tmp_path) == 0                  # the template row is not an audit
    ledger.write_text(LEDGER + "| 2026-01-01 | /build-context | manifest built | exit 0 | none | /implement-change | builder |\n"
                               "| 2026-01-02 | /implement-change | 2 files | checks green | none | /evaluate-change | change-agent |\n"
                               "\n## Lessons\n\n| not | an | audit |\n", encoding="utf-8")
    assert common.ledger_audit_rows(tmp_path) == 2


def _change_folder(tmp_path, monkeypatch):
    folder = tmp_path / "changes" / "CR-1"
    folder.mkdir(parents=True)
    (folder / "context-manifest.yaml").write_text(yaml.safe_dump(MANIFEST), encoding="utf-8")
    (folder / "change.md").write_text(CHANGE, encoding="utf-8")
    (folder / "decision-ledger.md").write_text(LEDGER, encoding="utf-8")
    monkeypatch.setattr(evaluate, "CHANGES", tmp_path / "changes")
    monkeypatch.setattr(evaluate, "ROOT", tmp_path)
    return folder


def test_c5_the_folded_layout_evaluates_pass(tmp_path, monkeypatch):
    folder = _change_folder(tmp_path, monkeypatch)
    missing = evaluate.evaluate_change("CR-1", SUCCESS)
    assert missing["verdict"] == "FAIL" and any("no verification recorded" in t for _, t in missing["findings"])
    assert any("no command audit" in t for _, t in missing["findings"])
    (folder / "change.md").write_text(CHANGE + "\n## Verification\n\n- `mvn test`: exit 0; judge PASS\n", encoding="utf-8")
    (folder / "decision-ledger.md").write_text(
        LEDGER + "| 2026-01-02 | /implement-change | 1 file | green | none | /evaluate-change | change-agent |\n", encoding="utf-8")
    result = evaluate.evaluate_change("CR-1", SUCCESS)
    assert result["verdict"] == "PASS" and result["audits"] == ["decision-ledger.md (1 command audit row(s))"]
    assert sorted(p.name for p in folder.iterdir()) == ["change.md", "context-manifest.yaml", "decision-ledger.md"]


def test_c5_the_earlier_layout_still_evaluates_pass(tmp_path, monkeypatch):
    folder = _change_folder(tmp_path, monkeypatch)
    (folder / "verification.md").write_text("checks green, judge PASS", encoding="utf-8")
    (tmp_path / "artifacts" / "audit").mkdir(parents=True)
    (tmp_path / "artifacts" / "audit" / "2026-01-02-implement-change-CR-1.md").write_text("audit", encoding="utf-8")
    result = evaluate.evaluate_change("CR-1", SUCCESS)
    assert result["verdict"] == "PASS" and result["audits"] == ["2026-01-02-implement-change-CR-1.md"]


def test_c6_the_scorecard_is_recorded_in_change_md_and_judgement_below_it_is_kept(tmp_path, monkeypatch):
    folder = _change_folder(tmp_path, monkeypatch)
    doc = folder / "change.md"
    doc.write_text(CHANGE + "\n## Verification\n\n- checks green\n", encoding="utf-8")
    result = evaluate.evaluate_change("CR-1", SUCCESS)
    assert evaluate.write_evaluation("CR-1", result) == doc and not (folder / "evaluation.md").exists()
    assert common.evaluation_recorded(folder)
    doc.write_text(doc.read_text(encoding="utf-8") + "\n### Judgement\n\nscope was right\n", encoding="utf-8")
    evaluate.write_evaluation("CR-1", evaluate.evaluate_change("CR-1", SUCCESS))
    text = doc.read_text(encoding="utf-8")
    assert text.count("### Scorecard") == 1 and "scope was right" in text and text.count("## Evaluation") == 1
    assert manifest.task_text(text) == "do it"                      # the task text is still read from its section


def test_c6_a_folder_with_an_evaluation_file_keeps_it(tmp_path, monkeypatch):
    folder = _change_folder(tmp_path, monkeypatch)
    (folder / "evaluation.md").write_text("old", encoding="utf-8")
    assert evaluate.write_evaluation("CR-1", evaluate.evaluate_change("CR-1", SUCCESS)) == folder / "evaluation.md"
    assert "generated:evaluation" not in (folder / "change.md").read_text(encoding="utf-8")


def test_new_consumer_in_existing_file_and_actual_scope_drift():
    edge = dict(type="rest", source="ui", target="orders", api="orders:GET /orders", client="list",
                location="src/list.ts:20", evidence=["static"])
    prior = {"files": ["src/list.ts"], "revision": 0}
    before = {"revision": 0, "files": {"src/list.ts": "old"},
              "dependencies": manifest.dependency_counts({"edges": [edge]})}
    moved = dict(edge, location="src/list.ts:40")
    current = {"src/list.ts": "new"}
    assert not manifest.scope_drift(prior, {"edges": [moved]}, before, current)
    drift = manifest.scope_drift(prior, {"edges": [moved, dict(edge, client="export")]},
                                 before, {**current, "src/outside.ts": "added"})
    assert "export" in drift["added_dependencies"][0]
    assert drift["unplanned_edits"] == ["src/outside.ts"]
    assert "added_dependencies" in manifest.scope_drift(prior, {"edges": [edge, moved]}, before, current)
    assert "removed_dependencies" in manifest.scope_drift(prior, {}, before, current)
    assert "baseline" in manifest.scope_drift(prior, {}, {}, current)


def test_amendment_requires_review_of_exact_delta_and_preserves_original():
    import copy
    edge = dict(type="rest", source="ui", target="orders", api="orders:GET /orders", client="export",
                location="src/ui.ts:2", evidence=["static"])
    graph = {"edges": [edge, edge]}
    base = {"revision": 0, "dependencies": {"old endpoint": 1}, "files": {"src/ui.ts": "old"}}
    snapshot = copy.deepcopy(base)
    prior = {"task": {"id": "CR-1", "objective": "Export orders"}, "revision": 1, "files": ["src/ui.ts"],
             "seeds": {"explicit_seeds": ["export"]}, "scope_changes": [{"revision": 1, "reason": "new API"}]}
    proposal = manifest.amendment_proposal(prior, base, graph)
    prior["dependency_proposal"] = proposal
    assert len(proposal["added_dependencies"]) == 2
    assert proposal["removed_dependencies"] == ["old endpoint"]
    current = {"src/ui.ts": "edited"}
    drift = manifest.scope_drift(prior, graph, base, current)
    assert "amendment" in drift and drift["added_dependencies"] == proposal["added_dependencies"]
    assert not manifest.scope_drift(prior, graph, base, current, proposal["digest"])
    assert "amendment" in manifest.scope_drift(prior, {}, base, current, proposal["digest"])
    assert "unplanned_edits" in manifest.scope_drift(prior, graph, base, {**current, "extra.ts": "x"}, proposal["digest"])
    prior["scope_changes"][0]["reason"] = "different reason"
    assert "amendment" in manifest.scope_drift(prior, graph, base, current, proposal["digest"])
    assert "baseline" in manifest.scope_drift(prior, graph, dict(base, revision=1), current)
    assert base == snapshot


def test_one_writer_per_file_without_git(tmp_path, monkeypatch):
    import json
    import pytest
    monkeypatch.setattr(manifest, "ROOT", tmp_path)
    monkeypatch.setattr(manifest, "LOCAL_STATE", tmp_path / "var")
    monkeypatch.setattr(common, "LOCK_PATH", tmp_path / "var" / "refresh.lock")
    src = tmp_path / "src"
    src.mkdir()
    file = src / "a.py"
    file.write_text("first\nsecond\n")
    files = ["src/a.py", "src/b.py", "src/renamed.py"]
    base = {"revision": 0, "files": {files[0]: common.normalized_md5(file)}, "dependencies": {}}
    for name in ("A", "B"):
        folder = tmp_path / name
        folder.mkdir()
        prior = {"files": files, "task": {"id": name}}
        (folder / "context-manifest.yaml").write_text(yaml.safe_dump(prior))
        (folder / "baseline.json").write_text(json.dumps(base))
    reserve = manifest.update_reservations
    reserve(tmp_path / "A", "A", [files[0], files[2]])
    with pytest.raises(ValueError, match="already reserved"):
        reserve(tmp_path / "B", "B", [files[1], "src\\a.py"])
    assert manifest.reservations() == {"src/a.py": "A", "src/renamed.py": "A"}
    reserve(tmp_path / "B", "B", [files[1]])
    file.write_text("first\nedit\n")
    drift = manifest.scope_drift(prior, {}, base, {"src/a.py": "changed"})
    assert drift["other_writers"] == ["src/a.py"]
    reserve(tmp_path / "A", "A", [])
    with pytest.raises(ValueError, match="differs"):
        reserve(tmp_path / "B", "B", [files[0]])
    reserve(tmp_path / "B", "B", [])
    assert not manifest.reservations()
    for unsafe in ["../x.py", "/root/file", "C:\\src\\x", "x:stream", "src/./a.py"]:
        with pytest.raises(ValueError):
            manifest.reservation_path(unsafe)
