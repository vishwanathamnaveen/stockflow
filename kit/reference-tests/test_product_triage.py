"""W01. Intake uses the same clarification file as the full workflow."""
import sys
import pytest
import yaml
import manifest


def test_mobile_triage_before_source_scan_and_resume(tmp_path, monkeypatch):
    change = tmp_path / "change.md"
    change.write_text("## Task text\n> Enable mobile checkout\n\n## Another heading\nIgnored")
    path = tmp_path / "clarifications.yaml"
    rows = [{"key": "product:" + k, "question": k + "?", "answer": a, "answered_by": ""}
            for k, a in [("offline", "Queue offline orders"), ("actor", "Signed-in buyers"),
                         ("payment", "Card only")]]
    path.write_text(yaml.safe_dump({"answers": rows}))
    argv = ["manifest.py", "--task-file", str(change), "--id", "CR-MOBILE", "--out", str(tmp_path)]
    monkeypatch.setattr(manifest, "source_state_files", lambda: pytest.fail("scanned sources"))
    monkeypatch.setattr(manifest, "semantic_required", lambda: pytest.fail("checked model policy"))
    for flags in (["--triage"], ["--discover"], []):
        monkeypatch.setattr(sys, "argv", argv + flags)
        assert manifest.main() == 3
    assert len(list(tmp_path.iterdir())) == 2
    for row in rows:
        row["answered_by"] = "owner"
    path.write_text(yaml.safe_dump({"answers": rows}))
    monkeypatch.setattr(sys, "argv", argv + ["--triage"])
    assert manifest.main() == 0
    monkeypatch.setattr(sys, "argv", argv)
    captured = []
    monkeypatch.setattr(manifest, "_build", lambda args, parser: captured.append(args.task) or 0)
    assert manifest.main() == 0
    assert all(row["answer"] in captured[0] for row in rows)
    assert captured[0].startswith("Enable mobile checkout") and "Ignored" not in captured[0]
    assert "Queue offline orders" not in change.read_text()


def test_intake_rejects_duplicates_and_leaves_technical_questions_for_discovery(tmp_path):
    path = tmp_path / "clarifications.yaml"
    path.write_text("answers: [{key: missing_tests}]")
    assert manifest.product_decisions(tmp_path) == ([], [])
    row = {"key": "product:actor", "question": "Who?"}
    path.write_text(yaml.safe_dump({"answers": [row, row]}))
    with pytest.raises(ValueError, match="unique"):
        manifest.product_decisions(tmp_path)
