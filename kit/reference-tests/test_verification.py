"""Isolated checkout and runner contracts. No external service or project test command."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

import common
import evaluate
import harness
import record_episode
import verification as v

APP = next(p for p in Path(__file__).resolve().parents if (p / "scripts/run_tests.py").exists())
sys.path.insert(0, str(APP / "scripts"))
import run_tests as runner  # noqa: E402


@pytest.mark.parametrize("mode,state", [
    ("missing", "environment_blocked"), ("certificate", "environment_blocked"),
    ("build", "build_failure"), ("assertion", "assertion_failure"), ("empty", "no_tests"),
    ("stale", "stale"), ("green", "passed")])
def test_runner_receipts(tmp_path, monkeypatch, mode, state):
    cwd = tmp_path / "runner"
    cwd.mkdir()
    (cwd / "stub.py").write_text("""
import sys
from pathlib import Path
mode = sys.argv[1]
if mode == "certificate":
    sys.exit("certificate verification failed")
if mode == "build":
    sys.exit("compile failure")
if mode == "stale":
    sys.exit(0)
body = "" if mode == "empty" else "<testcase><failure/></testcase>" if mode == "assertion" else "<testcase/>"
Path("../junit.xml").write_text("<testsuite>" + body + "</testsuite>")
Path("../cov.info").write_text("SF:app.py\\nDA:1,1\\nend_of_record\\n")
sys.exit(int(mode == "assertion"))
""")
    source = tmp_path / "app.py"
    source.write_text("x=1")
    (tmp_path / "junit.xml").write_text("<testsuite><testcase/></testsuite>")
    cfg = {"test_command": "nonexistent-tool-a2036" if mode == "missing" else f'"{sys.executable}" stub.py {mode}',
           "test_cwd": "runner", "junit": "junit.xml", "coverage": {"format": "lcov", "path": "cov.info"}}
    for key, value in {"ROOT": tmp_path, "LOCAL_STATE": tmp_path / "context", "QUALITY": tmp_path / "quality",
                       "test_revision": lambda: {"revision": 1}, "source_files": lambda *a, **kw: [source],
                       "service_excludes": lambda _: [], "suites": lambda: {"app": {"dir": tmp_path, "cfg": cfg}}}.items():
        monkeypatch.setattr(runner, key, value)
    assert runner.main([]) == (0 if state == "passed" else 1)
    actual, errors, run = v.evidence(["app"], runner.LOCAL_STATE, runner.QUALITY, runner.test_revision)
    assert actual == state and bool(errors) == (state != "passed")
    assert isinstance(run["suites"]["app"]["exit_code"], int)
    if mode == "green":
        assert run["suites"]["app"]["tests_executed"] == 1
        assert v.evidence(["app"], runner.LOCAL_STATE, runner.QUALITY, lambda: {})[0] == "stale"


@pytest.fixture
def blocked(tmp_path, monkeypatch):
    root = tmp_path / "app"
    folder = root / "changes/CASE"
    folder.mkdir(parents=True)
    (folder / "baseline.json").write_text('{"files":{"app":"before"}}')
    (folder / "context-manifest.yaml").write_text('{"revision":0}')
    state = root / "var/context"
    state.mkdir(parents=True)
    run = {"revision": {"id": 1}, "unchanged": True, "attempt": "abc",
           "suites": {"app": {"status": "failed", "verification": "environment_blocked"}}}
    (state / "test-results.json").write_text(json.dumps(run))
    monkeypatch.delenv("BROWNFIELD_VERIFICATION_POLICY", raising=False)
    files = {"app": "after"}
    for key, value in {"ROOT": root, "CHANGES": root / "changes", "LOCAL_STATE": state,
                       "task_suites": lambda _: ["app"], "product_files": lambda: files,
                       "test_revision": lambda: {"id": 1}}.items():
        monkeypatch.setattr(v, key, value)
    return files, run


def test_review_requires_separate_authority(tmp_path, monkeypatch, blocked):
    req = dict(owner="user", reason="proxy", expires="2099-01-01T00:00:00Z", rerun="run suite")
    assert "request" not in v.task_verification("CASE", req)
    allowed = tmp_path / "allowed"
    allowed.touch()
    policy = tmp_path / "policy"
    policy.write_text(json.dumps(dict(allow_deferred_review=True, requester="user", allowed_signers=str(allowed))))
    monkeypatch.setenv("BROWNFIELD_VERIFICATION_POLICY", str(policy))
    assert "request" not in v.task_verification("CASE", req)
    req.update(owner="reviewer", expires="2000-01-01T00:00:00Z")
    assert "request" not in v.task_verification("CASE", req)
    req.update(expires="2099-01-01T00:00:00Z")
    path = Path(v.task_verification("CASE", req)["request"])
    assert v.task_verification("CASE")["verification"] == "environment_blocked"
    if shutil.which("ssh-keygen"):
        key = tmp_path / "key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        allowed.write_text("reviewer " + key.with_suffix(".pub").read_text())
        subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", "brownfield-verification", str(path)],
                       check=True)
    else:
        # Exercise offline behavior on platforms without the optional signing binary.
        path.with_suffix(".json.sig").touch()
        assert v.task_verification("CASE")["verification"] == "environment_blocked"
        return
    assert v.task_verification("CASE")["verification"] == "deferred"
    assert v.evidence(["app"], v.LOCAL_STATE, v.ROOT / "var/quality", v.test_revision)[0] == "environment_blocked"
    files, run = blocked
    files["app"] = "edited"
    assert v.task_verification("CASE")["verification"] == "environment_blocked"
    files["app"] = "after"
    run["attempt"] = "next"
    (v.LOCAL_STATE / "test-results.json").write_text(json.dumps(run))
    assert v.task_verification("CASE")["verification"] == "environment_blocked"
    quality = v.ROOT / "var/quality"
    quality.mkdir()
    row = {"status": "passed", "verification": "passed", "exit_code": 0}
    for key, suffix in (("coverage", "coverage.json"), ("junit", "junit.xml")):
        report = quality / f"app-{suffix}"
        report.write_text("report")
        row[key] = common.file_digest(report)
    run["suites"]["app"] = row
    (v.LOCAL_STATE / "test-results.json").write_text(json.dumps(run))
    assert v.task_verification("CASE")["verification"] == "passed"


def test_task_snapshot_counts_real_edits_and_reservations(monkeypatch, tmp_path):
    baseline = {"files": {"config/settings": "same", "a": "old", "gone": "before", "docs/rules": "before"}}
    files = {"config/settings": "same", "b": "old", "new": "added", "docs/rules": "edited"}
    monkeypatch.setattr(record_episode, "has_git", lambda: False)
    monkeypatch.setattr(record_episode, "LOCAL_STATE", tmp_path)
    monkeypatch.setattr(record_episode, "product_files", lambda: files)
    (tmp_path / "writers.json").write_text('{"new": "OTHER"}')
    changed, attribution = record_episode.attribution("CASE", {}, baseline, [])
    assert changed == ["a", "b", "docs/rules", "gone"]
    assert attribution["other_writers"] == {"new": "OTHER"}
    files["config/settings"] = "edited"
    assert "config/settings" in record_episode.attribution("CASE", {}, baseline, [])[0]


def test_harness_explicit_init_only(monkeypatch, tmp_path):
    monkeypatch.setattr(harness, "initialize", lambda **kw: (tmp_path / "started").touch())
    harness.main([])
    with pytest.raises(SystemExit, match="0"):
        harness.main(["--help"])
    assert not list(tmp_path.iterdir())
    harness.main(["--init"])
    assert (tmp_path / "started").exists()


@pytest.mark.parametrize("body,prior,expected", [
    ("<error/>", None, "failed"),
    ("<failure/><error/>", None, "failed"),
    ("<failure/>", "environment_blocked", "environment_blocked"),
    ("<failure/>", "no_tests", "no_tests"),
    ("<failure/>", "build_failure", "assertion_failure"),
])
def test_only_failure_evidence_can_trigger_managed_repair(tmp_path, body, prior, expected):
    report = tmp_path / "test.xml"
    report.write_text(f"<testsuite><testcase>{body}</testcase></testsuite>")
    detail = {"verification": prior}
    assert not runner.junit_result([report], detail=detail)
    assert detail["verification"] == expected
