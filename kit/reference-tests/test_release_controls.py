"""Offline checks of the installer-independent CI and inventory boundaries."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import common
import coverage_formats
import git_inventory
import refresh

HERE = Path(__file__).resolve()
APP = next(p for p in HERE.parents if (p / "scripts/run_tests.py").exists())
sys.path.insert(0, str(APP / "scripts"))
import run_tests as runner  # noqa: E402


def test_report_globs_treat_service_directory_as_literal(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    service = tmp_path / "service [A]"
    for folder in (service, tmp_path / "service A"):
        (folder / "reports").mkdir(parents=True)
        (folder / "reports/result.xml").write_text("<testsuite/>")
    assert list(runner.report_files(service, "reports/*.xml")) == [service / "reports/result.xml"]
    assert not runner.report_files(service, "reports/*.info")
    with pytest.raises(ValueError, match="within the checkout"):
        runner.report_files(service, "../../reports/*.xml")


@pytest.mark.parametrize("command,expected", [
    ('"./test tools/run" --root "a/b"', '".\\test tools\\run" --root "a/b"'),
    ("bin/run\t--root=a/b", "bin\\run\t--root=a/b"),
])
def test_windows_launcher_leaves_arguments_unchanged(command, expected):
    assert runner.shell_command(command, windows=True) == expected
    assert runner.shell_command(command, windows=False) == command


@pytest.mark.parametrize("reported", [r"C:\work\CAFÉ\MAIN.py", "/build/cafe\u0301/main.py"])
def test_coverage_maps_native_paths_to_original_source_spelling(tmp_path, reported):
    sources = [tmp_path / "other/main.py", tmp_path / "caf\u00e9/main.py"]
    report = tmp_path / "coverage.json"
    report.write_text(json.dumps({"files": {reported: {"executed_lines": [2]}}}))
    data = coverage_formats.convert("coverage-py", report, tmp_path, sources)
    assert data["files"] == {"caf\u00e9/main.py": {"executed_lines": [2]}}


def test_unmatched_or_ambiguous_coverage_is_not_suite_evidence(tmp_path):
    sources = [tmp_path / "first/main.py", tmp_path / "second/main.py"]
    report = tmp_path / "coverage.json"
    paths = ["main.py", r"D:\work\missing.py"]
    report.write_text(json.dumps({"files": {p: {"executed_lines": [1]} for p in paths}}))
    data = coverage_formats.convert("coverage-py", report, tmp_path, sources)
    assert not data["files"] and data["meta"]["unmatched"] == paths


def test_mixed_suite_and_old_reports_cannot_pass(tmp_path, monkeypatch):
    suite = {"dir": tmp_path, "cfg": {"test_command": "fixture", "junit": "result.xml",
                                       "coverage": {"format": "lcov", "path": "cov.info"}}}
    source = tmp_path / "example.py"
    source.write_text("a = 1")
    monkeypatch.setattr(runner, "source_files", lambda *a, **kw: [source])
    monkeypatch.setattr(runner, "service_excludes", lambda _: [])
    skipped = {"dir": tmp_path, "cfg": {}}
    for key, value in {"ROOT": tmp_path, "LOCAL_STATE": tmp_path / "context", "QUALITY": tmp_path / "quality",
                       "test_revision": lambda: {"inputs": "fixed"}, "is_python": lambda *_: False,
                       "suites": lambda: {"one": suite, "two": skipped}}.items():
        monkeypatch.setattr(runner, key, value)
    xml = tmp_path / "result.xml"

    def run(*args, **kwargs):
        xml.write_text('<testsuite><testcase name="ok"/></testsuite>')
        (tmp_path / "cov.info").write_text("SF:example.py\nDA:1,1\nend_of_record\n")
        return 0

    monkeypatch.setattr(runner.subprocess, "call", run)
    assert runner.main([]) == 1
    results = json.loads((runner.LOCAL_STATE / "test-results.json").read_text())
    assert results["suites"]["one"]["status"] == "passed"
    assert results["suites"]["one"]["coverage"]
    assert results["suites"]["two"]["status"] == "skipped"
    monkeypatch.setattr(runner.subprocess, "call", lambda *a, **kw: 0)
    assert runner.main(["one"]) == 1
    assert not (runner.QUALITY / "one-junit.xml").exists()


@pytest.mark.parametrize("body", ["", "<testcase><skipped/></testcase>", "<testcase><error/></testcase>",
                                  "<testcase><failure/></testcase>"])
def test_empty_skipped_or_failed_junit_blocks(tmp_path, body):
    xml = tmp_path / "tests.xml"
    xml.write_text(f"<testsuite>{body}</testsuite>")
    assert not runner.junit_result([xml])


def test_checkout_marker_resolves_relative_to_service(tmp_path):
    marker = tmp_path / "graphify-out/.graphify_root"
    marker.parent.mkdir()
    for value in (".", str(tmp_path.resolve())):
        marker.write_text(value)
        assert common.graph_root_matches(tmp_path)
    marker.write_text(str(tmp_path.parent))
    assert not common.graph_root_matches(tmp_path)


def test_strict_cannot_skip_inputs(monkeypatch):
    monkeypatch.setattr(refresh, "targets", lambda: ["svc"])
    for args in (["--strict"], ["--check", "--strict", "--skip-index"],
                 ["--check", "--strict", "--committed-only"], ["--check", "--strict", "svc"]):
        with pytest.raises(SystemExit) as exc:
            refresh.main(args)
        assert exc.value.code == 2


@pytest.mark.skipif(not shutil.which("git"), reason="Git optional")
def test_read_only_inventory_separates_custom_files_and_nested_roots(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    git("init", "-q")
    graph = tmp_path / "custom dir/graphify-out"
    graph.mkdir(parents=True)
    (graph / "graph.json").write_text("{}")
    (graph / "manual.md").write_text("preserve")
    (tmp_path / ".gitignore").write_text("*.html\n")
    (graph / "graph.html").write_text("viewer")
    git("add", ".")
    git("init", "-q", "nested")
    idx = tmp_path / ".git/index"
    before = idx.read_bytes(), idx.stat().st_mtime_ns
    root, nested = git_inventory.roots(tmp_path)
    assert before == (idx.read_bytes(), idx.stat().st_mtime_ns)
    assert nested["root"] == str(tmp_path / "nested")
    rows = {Path(f["path"]).name: f for f in root["files"]}
    assert rows["graph.json"]["tracked"] and rows["graph.json"]["kind"] == "generated"
    assert rows["graph.html"]["status"] == "!!"
    assert rows["manual.md"]["kind"] == "review"
    for name in (".graphify_build_state.json", ".graphify_labels.pending.json"):
        assert git_inventory.category(f"service/graphify-out/{name}") == "generated"
        assert git_inventory.category(f"service/{name}") is None
    assert git_inventory.category("service/graphify-out/.graphify_labels.json") == "review"


@pytest.mark.skipif(not shutil.which("node"), reason="Node dashboard optional")
def test_metrics_omit_prompt_tool_inputs_and_subagent_descriptions():
    source = """
    import { toRecord, emptyTotals } from './.claude/hooks/lib/token-usage.mjs';
    import { htmlReport } from './.claude/hooks/lib/token-report-html.mjs';
    const marker = "SYNTHETIC_PRIVATE_123";
    const raw = { sessionId:"fixture", models:[], project:marker, transcriptPath:marker, totals:emptyTotals(),
      prompts:[{index:1, promptId:marker, command:marker, text:marker, models:[], totals:emptyTotals(),
        subagents:[{description:marker, agentType:marker, ...emptyTotals()}], steps:[{tools:["Read"],label:marker,...emptyTotals()}]}]};
    if ([JSON.stringify(toRecord(raw)),htmlReport([raw])].some(out=>out.includes(marker))) process.exit(1);
    """
    subprocess.run(["node", "--input-type=module", "-e", source], cwd=APP, check=True)


@pytest.mark.parametrize("keep_editing", [False, True])
def test_edit_during_final_validation_retries_before_snapshot(tmp_path, monkeypatch, keep_editing):
    source = tmp_path / "svc.py"
    source.write_bytes(b"initial\r\n")
    writes, runs, checks = [], [], []

    def validate(services):
        checks.append(services)
        if keep_editing or len(checks) == 1:
            source.write_text(str(len(checks)))
        return {"svc": {"code_graph": "fresh"}}

    def hashes():
        return {source.name: common.normalized_md5(source)}

    monkeypatch.setattr(common, "LOCK_PATH", tmp_path / "state" / "refresh.lock")
    monkeypatch.setattr(common, "has_git", lambda: False)
    for key, value in {
        "targets": lambda: ["svc"], "source_state_files": hashes,
        "refresh_once": lambda *a: (True, {"graphify": ["svc"], "enrich": []}),
        "_run": lambda args: runs.append(args) or True, "status": validate,
        "artifact_hashes": lambda *_: {}, "_semantic_counts": dict, "_kb_counts": dict,
        "build_config_hash": lambda: "fixture", "_wiki_status": lambda: None,
        "write_atomic": lambda path, data: writes.append(json.loads(data))
    }.items():
        monkeypatch.setattr(refresh, key, value)
    assert refresh.main(["svc", "--tests"]) == int(keep_editing)
    assert len(runs) == len(checks) == 2
    if keep_editing:
        assert not writes
    else:
        assert len(writes) == 1 and writes[0]["source_state_digest"] == common.data_digest(hashes())


def test_offline_inventory_binds_model_pin_wheels_and_licenses(tmp_path, monkeypatch, capsys):
    import zipfile
    import setup_toolchain as setup
    lock = tmp_path / "lock"
    lock.write_text("example==1.0\n")
    monkeypatch.setattr(setup,"LOCK",lock)
    monkeypatch.setattr(setup,"REQUIREMENTS",lock)
    model = "team/encoder"
    prefix = setup.repo_folder(model) + "/"
    with zipfile.ZipFile(tmp_path/"model.zip","w") as archive:
        archive.writestr(prefix+"refs/main", "a"*40)
        archive.writestr(prefix+"snapshots/"+"a"*40+"/model", "fixture")
    wheel = tmp_path / "example-1.0-py3-none-any.whl"
    wheel.write_bytes(b"test")
    licenses = tmp_path / "licenses.json"
    licenses.write_text(json.dumps({"example":"MIT", model:"Apache-2.0"}), encoding="utf-8-sig")
    first = setup.bundle_inventory(tmp_path,model)
    # A Windows-generated license file can include a BOM. Aliased parent paths (e.g. macOS /tmp)
    # should produce the same inventory as the canonical wheelhouse.
    child = tmp_path / "directory with spaces"
    child.mkdir()
    monkeypatch.setattr(sys, "argv", ["setup", "--bundle", str(child / ".."), "--inventory", "--model", model])
    assert setup.main() == 0
    assert json.loads(capsys.readouterr().out) == first
    wheel.write_bytes(b"edited")
    assert first["digest"] != setup.bundle_inventory(tmp_path,model)["digest"]
    licenses.write_text("{}")
    with pytest.raises(setup.Failed,match="license"):
        setup.bundle_inventory(tmp_path,model)
    wheel.rename(tmp_path/"example-2.0-py3-none-any.whl")
    with pytest.raises(setup.Failed,match="unpinned"):
        setup.bundle_inventory(tmp_path,model)


@pytest.mark.skipif(not shutil.which("git"), reason="Git optional")
def test_approved_git_migration_preserves_disk_and_curated_changes(tmp_path):
    def git(*argv):
        return subprocess.check_output(["git",*argv], cwd=tmp_path).decode()
    git("init","-q")
    directory = tmp_path/"custom dir"/"graphify-out"
    directory.mkdir(parents=True)
    path = directory/"graph.json"
    name = path.relative_to(tmp_path).as_posix()
    path.write_text("{}")
    curated = directory/"notes.md"
    curated.write_text("mine")
    git("add",".")
    git("-c","user.name=Test","-c","user.email=t@example.org","commit","-qm","base")
    (tmp_path/".gitignore").write_text("**/graphify-out/graph.json\n")
    curated.write_text("edited")
    plan = git_inventory.migration(tmp_path,[name])
    assert name in git("ls-files")
    with pytest.raises(ValueError):
        git_inventory.migration(tmp_path,[name],"invalid")
    git_inventory.migration(tmp_path,[name],plan["digest"])
    assert name not in git("ls-files") and path.read_text() == "{}"
    git("restore","--staged","--",name)
    assert name in git("ls-files") and curated.read_text()=="edited"


def test_readiness_distinguishes_fresh_graphs_from_missing_tests(monkeypatch,tmp_path):
    import discover
    monkeypatch.setattr(refresh, "LOCAL_STATE",tmp_path)
    monkeypatch.setattr(refresh,"status",lambda _:{"orders":{"code_graph":"fresh","coverage":"missing"}})
    monkeypatch.setattr(discover,"plan",lambda _:{"findings":[]})
    monkeypatch.setattr(discover,"check_registry",lambda *_:None)
    result = refresh.readiness(["orders"])
    assert result["freshness"]=="fresh" and result["tests"]["state"]=="incomplete"
    monkeypatch.setenv("BROWNFIELD_JOB_ID","run-one")
    first = refresh.job_identity()
    monkeypatch.setenv("BROWNFIELD_JOB_ID","run-two")
    assert refresh.job_identity()!=first


def test_suite_readiness_rejects_changed_and_missing_reports(tmp_path, monkeypatch):
    monkeypatch.setattr(refresh,"QUALITY",tmp_path)
    monkeypatch.setattr(refresh,"LOCAL_STATE",tmp_path)
    monkeypatch.setattr(refresh,"test_revision",lambda:{"inputs":"fixed"})
    row = {"status":"passed"}
    for k,suffix in [("coverage","coverage.json"),("junit","junit.xml")]:
        p = tmp_path/("svc-"+suffix)
        p.write_text("report")
        row[k] = common.file_digest(p)
    (tmp_path/"test-results.json").write_text(json.dumps(dict(suites={"svc":row},unchanged=True,
                                                              revision={"inputs":"fixed"})))
    assert not refresh.test_problems(["svc"])
    assert refresh.test_problems(["svc","absent"])
    (tmp_path/"svc-junit.xml").write_text("changed")
    (tmp_path/"svc-coverage.json").unlink()
    assert len(refresh.test_problems(["svc"]))==2
