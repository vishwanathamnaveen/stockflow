"""Freshness, suite scope, shared reports and first-use regression cases."""
import json
import os
import sys
from pathlib import Path

import pytest
import yaml

import common
import discover
import enrich_graph
import refresh

APP = next(p for p in Path(__file__).resolve().parents if (p / "scripts/run_tests.py").exists())
sys.path.insert(0, str(APP / "scripts"))
import run_tests as runner  # noqa: E402


def test_inspection_hashes_once_per_pass_and_invalidates_same_length_edit(tmp_path, monkeypatch):
    source = tmp_path / "record"
    source.write_bytes(b"one")
    stamp = source.stat().st_mtime_ns
    original = Path.read_bytes
    reads = []
    def counted(p):
        reads.append(p)
        return original(p)
    monkeypatch.setattr(Path, "read_bytes", counted)
    with common.inspection():
        before = common.normalized_md5(source)
        with common.inspection():
            assert common.normalized_md5(source) == before
    source.write_bytes(b"two")
    os.utime(source, ns=(stamp, stamp))
    with common.inspection():
        assert common.normalized_md5(source) != before
    assert reads == [source, source]


def test_config_source_inventory_one_walk_new_and_removed_inputs(tmp_path, monkeypatch):
    for name in ("lib/main.go", "lib/settings.toml", "config/a.yml", "manifest.sql",
                 "appsettings.dev.json", "target/application.yml", "docs/other.yml"):
        p = tmp_path / name
        p.parent.mkdir(exist_ok=True)
        p.write_text("fixture")
    monkeypatch.setattr(common, "service_dir", lambda _: tmp_path)
    monkeypatch.setattr(common, "code_targets", lambda: ["svc"])
    monkeypatch.setattr(common, "registry", lambda: {"svc": {}})
    monkeypatch.setattr(common, "brownfield_config", lambda: {})
    walk = os.walk
    walks = []
    def counted(base):
        walks.append(base)
        yield from walk(base)
    monkeypatch.setattr(common.os, "walk", counted)
    with common.inspection():
        assert set(common.source_hashes(tmp_path)) == {"lib/main.go", "manifest.sql"}
        assert set(common.config_files("svc")) == {tmp_path / p for p in ("lib/settings.toml", "config/a.yml", "appsettings.dev.json")}
        assert len(common.source_files(tmp_path)) == 1
        assert walks == [tmp_path]
    (tmp_path / "lib/main.go").rename(tmp_path / "lib/feed.go")
    (tmp_path / "manifest.sql").unlink()
    (tmp_path / "app.py").touch()
    with common.inspection():
        assert set(common.source_hashes(tmp_path)) == {"lib/feed.go", "app.py"}
    monkeypatch.setattr(common, "brownfield_config", lambda: {"config_files": ["docs/*.yml"]})
    assert common.config_files("svc") == [tmp_path / "docs/other.yml"]


def test_no_rule_inspection_uses_no_ast(tmp_path, monkeypatch):
    monkeypatch.setattr(enrich_graph, "business_rules", lambda: [])
    monkeypatch.setattr(enrich_graph, "symbol_index", lambda _: pytest.fail("unexpected parser"))
    monkeypatch.setattr(enrich_graph, "service_dir", lambda _: tmp_path)
    monkeypatch.setattr(enrich_graph, "service_excludes", lambda _: [])
    monkeypatch.setattr(enrich_graph, "source_files", lambda *a, **k: [tmp_path / "x.go"])
    monkeypatch.setattr(enrich_graph, "GRAPHS", tmp_path)
    assert enrich_graph.enrichment_inputs("svc", include_local=False)["business_rules"] == common.data_digest([])


def test_analysis_one_pass_coverage_gap_and_stale_source(monkeypatch):
    calls = []
    row = {"code_graph": "fresh", "coverage": "missing"}
    monkeypatch.setattr(refresh, "targets", lambda: ["svc"])
    monkeypatch.setattr(refresh, "refresh_in_progress", lambda: False)
    monkeypatch.setattr(refresh, "status", lambda *a, **k: calls.append(a) or {"svc": row})
    monkeypatch.setattr(refresh, "_print_contents", lambda *_: None)
    assert refresh.main(["--check", "--analysis"]) == 0
    assert len(calls) == 1
    assert refresh.main(["--check"]) == 2
    row["code_graph"] = "stale"
    assert refresh.main(["--check", "--analysis"]) == 2


@pytest.mark.parametrize("flags", [["--check", "--analysis", "--strict"], ["--check", "--task", "x", "--strict"],
                                    ["--check", "--analysis", "--skip-index"], ["--check", "--analysis", "--tests"],
                                    ["--stale", "--task", "bad"]])
def test_cannot_mix_readiness_and_release_bypasses(flags, monkeypatch):
    monkeypatch.setattr(refresh, "targets", lambda: ["svc"])
    with pytest.raises(SystemExit) as blocked:
        refresh.main(flags)
    assert blocked.value.code == 2


def test_task_closure_requires_fresh_reports_even_when_graph_passes(monkeypatch):
    monkeypatch.setattr(refresh, "task_suites", lambda _: ["svc"])
    monkeypatch.setattr(refresh, "targets", lambda: ["svc", "other"])
    monkeypatch.setattr(refresh, "refresh_in_progress", lambda: False)
    rows = {"svc": {"code_graph": "fresh"}, "other": {"code_graph": "fresh", "coverage": "missing"}}
    monkeypatch.setattr(refresh, "status", lambda *a, **k: rows)
    monkeypatch.setattr(refresh, "test_problems", lambda _: ["missing report"])
    assert refresh.main(["--check", "--task=x"]) == 2
    monkeypatch.setattr(refresh, "test_problems", lambda _: [])
    assert refresh.main(["--check", "--task=x"]) == 0
    rows["other"]["code_graph"] = "stale"
    assert refresh.main(["--check", "--task=x"]) == 2


def test_development_selection_unions_changed_services_consumers_and_topics(tmp_path, monkeypatch):
    import suite_policy as policy
    names = ["svc", "declared", "edited", "client", "consumer", "unrelated", "common"]
    folder = tmp_path / "CR-1"
    folder.mkdir()
    (folder / "context-manifest.yaml").write_text(yaml.safe_dump({
        "task": {"id": "CR-1"}, "services": {"primary": "svc", "must_change": ["svc"], "impacted": ["declared"]}}))
    (folder / "baseline.json").write_text(json.dumps({"files": {"edited/file": "before"}}))
    graph = {"edges": [
        {"type": "rest", "source": "client", "target": "svc"},
        {"type": "rest", "source": "svc", "target": "client"},
        {"type": "publishes", "source": "edited", "target": "topic:msg"},
        {"type": "consumes", "source": "topic:msg", "target": "consumer"}]}
    (tmp_path / "service-graph.json").write_text(json.dumps(graph))
    changed = {}
    for key, value in {"CHANGES": tmp_path, "GRAPHS": tmp_path, "code_targets": lambda: names,
                       "service_prefix": lambda s: s + "/", "product_files": lambda: changed}.items():
        monkeypatch.setattr(policy, key, value)
    assert set(policy.task_suites("CR-1")) == {"svc", "declared", "edited", "client", "consumer"}
    changed["common/added"] = "after"
    assert policy.task_suites("CR-1") == sorted(names)
    changed.clear()
    changed["contracts/new"] = "after"
    assert policy.task_suites("CR-1") == sorted(names)
    with pytest.raises(ValueError):
        policy.task_suites("../CR-1")


def test_full_run_failure_comparison_never_marks_failed_suites_passed(tmp_path, monkeypatch):
    selected = {k: {"dir": tmp_path, "cfg": {"test_command": "fixture"}} for k in ("edited", "other", "broken")}
    outcomes = {"edited": True, "other": False, "broken": False}
    for key, value in {"ROOT": tmp_path, "LOCAL_STATE": tmp_path / "context", "QUALITY": tmp_path / "quality",
                       "test_revision": lambda: {"inputs": "initial", "commit": "head", "checkout": "here"},
                       "suites": lambda: selected, "run_command": lambda name, *a: outcomes[name],
                       "task_suites": lambda _: ["edited", "broken"]}.items():
        monkeypatch.setattr(runner, key, value)
    assert runner.main([]) == 1
    outcomes["edited"] = False
    assert runner.main(["--task", "x"]) == 1
    data = json.loads((runner.LOCAL_STATE / "test-results.json").read_text())
    assert data["comparison"]["regressed"] == ["edited"]
    assert data["comparison"]["previously_failing"] == ["broken"]
    assert data["comparison"]["outside_selection_previously_failing"] == ["other"]
    assert all(row["status"] == "failed" for row in data["suites"].values())
    outcomes["edited"] = outcomes["broken"] = True
    assert runner.main(["--task", "x"]) == 0
    assert runner.main([]) == 1


def test_preflight_shared_and_missing_external_reporter(tmp_path, monkeypatch):
    cfg = {"test_command": "fixture", "owner": "team", "coverage": {"path": "out", "format": "lcov"}}
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setattr(runner, "COMMON", tmp_path)
    monkeypatch.setattr(runner, "has_common", lambda: True)
    monkeypatch.setattr(runner, "common_package", lambda: ".")
    monkeypatch.setattr(runner, "shared_suite", lambda: cfg)
    monkeypatch.setattr(runner, "registry", lambda: {})
    monkeypatch.setattr(runner, "source_files", lambda *a, **kw: [tmp_path / "tests/test_shared.py"])
    monkeypatch.setattr(runner, "service_excludes", lambda _: [])
    monkeypatch.setattr(runner, "is_test_path", lambda _: True)
    monkeypatch.setattr(runner.subprocess, "call", lambda *a, **kw: pytest.fail("preflight ran a command"))
    assert runner.suites()["common"]["cfg"] == cfg
    assert runner.main(["--preflight"]) == 2
    cfg["junit"] = "result.xml"
    assert runner.main(["--preflight"]) == 0
    cfg["junit"] = "../external/*"
    assert runner.main(["--preflight"]) == 2


def test_discovery_carries_shared_suite_and_explicit_junit_gap(tmp_path, monkeypatch):
    shared = {"owner": "qa", "test_command": "run", "junit": "tests/*.xml",
              "test_cwd": "..", "coverage": {"path": "cov", "format": "lcov"}}
    plan = {"common": shared, "services": [dict(name="svc", path="svc", description="service",
            kind="module", module_group="m", test_command="run", description_source="fixture",
            language=None, files=1, tests=0)]}
    registry = tmp_path / "config/services.yaml"
    registry.parent.mkdir()
    registry.write_text(discover.services_yaml(plan))
    monkeypatch.setattr(common, "ROOT", tmp_path)
    assert common.shared_suite() == shared
    assert yaml.safe_load(registry.read_text())["services"]["svc"]["junit"] is None


def test_harness_retry_preserves_history_and_honors_opt_out(tmp_path):
    import harness
    harness.initialize(tmp_path, enabled=False)
    assert (tmp_path / "artifacts/audit").is_dir() and not (tmp_path / "docs/harness").exists()
    harness.initialize(tmp_path)
    decisions = tmp_path / "docs/harness/decisions.md"
    decisions.write_text("existing records")
    harness.initialize(tmp_path)
    assert decisions.read_text() == "existing records"
    assert (tmp_path / "docs/harness/progress.md").read_text().startswith("# Progress")


def test_harness_rejects_aliases(tmp_path):
    import harness
    (tmp_path / "docs").mkdir()
    try:
        (tmp_path / "docs/harness").symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation unavailable")
    with pytest.raises(ValueError):
        harness.initialize(tmp_path)
    assert not (tmp_path / "progress.md").exists()


def test_external_junit_without_coverage_cannot_pass(tmp_path, monkeypatch):
    def command(*a, **kw):
        (tmp_path / "result.xml").write_text('<testsuite><testcase name="ok"/></testsuite>')
        return 0
    suite = {"dir": tmp_path, "cfg": {"test_command": "fixture", "junit": "result.xml"}}
    for key, value in {"ROOT": tmp_path, "LOCAL_STATE": tmp_path / "context", "QUALITY": tmp_path / "quality",
                       "test_revision": lambda: {"inputs": "fixed"}, "suites": lambda: {"svc": suite}}.items():
        monkeypatch.setattr(runner, key, value)
    monkeypatch.setattr(runner.subprocess, "call", command)
    assert runner.main([]) == 1
    result = json.loads((runner.LOCAL_STATE / "test-results.json").read_text())["suites"]["svc"]
    assert result["status"] == "failed" and result["junit"] and not result["coverage"]


@pytest.mark.parametrize("change", ["added", "edited", "deleted"])
def test_unplanned_service_config_changes_widen_suites(tmp_path, monkeypatch, change):
    names = ["svc", "other", "unrelated"]
    for name in names:
        (tmp_path / name).mkdir()
    for key, value in {"ROOT": tmp_path, "code_targets": lambda: names, "registry": lambda: {},
                       "service_dir": lambda name: tmp_path / name, "brownfield_config": lambda: {}}.items():
        monkeypatch.setattr(common, key, value)
    config = tmp_path / "other/settings.toml"
    if change != "added":
        config.write_text("enabled=false")
    original = common.product_files()
    if change == "deleted":
        config.unlink()
    else:
        config.write_text("enabled=true")
    current = common.product_files()
    assert {k for k in original.keys() | current.keys() if original.get(k) != current.get(k)} == {"other/settings.toml"}
    assert "other/settings.toml" not in common.product_paths(include_service_config=False)
    import suite_policy as policy
    monkeypatch.setattr(policy, "CHANGES", tmp_path)
    monkeypatch.setattr(policy, "GRAPHS", tmp_path)
    monkeypatch.setattr(policy, "code_targets", lambda: names)
    folder = tmp_path / "T"
    folder.mkdir()
    (folder / "context-manifest.yaml").write_text(yaml.safe_dump({
        "task": {"id": "T"}, "services": {"primary": "svc", "must_change": ["svc"], "impacted": []}}))
    (folder / "baseline.json").write_text(json.dumps({"files": original}))
    (tmp_path / "service-graph.json").write_text(json.dumps({"edges": []}))
    assert policy.task_suites("T") == ["other", "svc"]
