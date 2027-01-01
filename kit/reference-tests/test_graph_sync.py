"""Field regressions for refresh scheduling, aggregate reuse and read-only publication."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys

import pytest

import common
import enrich_graph
import graph_state
import refresh

APP = next(p for p in Path(__file__).resolve().parents if (p / "scripts/graphify_all.py").is_file())
sys.path.insert(0, str(APP / "scripts"))
import graphify_all  # noqa: E402


@pytest.fixture
def commands(monkeypatch):
    seen = []
    monkeypatch.setattr(refresh.service_graph, "registry_changes", lambda: {})
    monkeypatch.setattr(refresh.service_graph, "freshness", lambda: {"state": "fresh"})
    monkeypatch.setattr(refresh, "targets", lambda: ["alpha", "beta"])
    monkeypatch.setattr(refresh, "graph_freshness", lambda s: {
        "code_graph": "stale" if s == "alpha" else "fresh", "rebuild": "graphify"})
    monkeypatch.setattr(refresh, "_kb_freshness", lambda: {"state": "absent"})
    monkeypatch.setattr(refresh, "_run", lambda cmd: seen.append(cmd[1:]) or True)
    return seen


def test_k01_no_full_overall_job_for_one_leaf(commands):
    ok, work = refresh.refresh_once(["alpha"], stale=True)
    assert ok and work["graphify"] == ["alpha"]
    assert commands == [["scripts/graphify_all.py", "alpha", "--sync-aggregate"],
                        ["tools/context/semantic_index.py", "build"]]


def test_k02_identical_repeat_and_force_are_distinct(commands, monkeypatch):
    monkeypatch.setattr(refresh, "graph_freshness", lambda _: {"code_graph": "fresh"})
    assert refresh.refresh_once(["alpha"], stale=True)[0]
    assert commands == [["tools/context/semantic_index.py", "build"]]
    commands.clear()
    assert refresh.refresh_once(["alpha"], stale=False)[0]
    assert commands[:2] == [["tools/context/service_graph.py"], ["scripts/graphify_all.py", "alpha", "--sync-aggregate"]]


def test_k01_mixed_rebuild_and_enrichment_are_one_batch(commands, monkeypatch):
    monkeypatch.setattr(refresh, "graph_freshness", lambda s: {
        "code_graph": "stale", "rebuild": "graphify" if s == "alpha" else "enrich"})
    assert refresh.refresh_once([], True)[0]
    assert commands[0] == ["scripts/graphify_all.py", "alpha", "--sync-aggregate", "--enrich-only", "beta"]
    assert len(commands) == 2


def test_k29_scope_cannot_publish_over_unrelated_stale_graph(commands):
    assert not refresh.refresh_once([], True, ["beta"])[0]
    assert not commands


@pytest.fixture
def outputs(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    (root / "config").mkdir()
    (root / "config/services.yaml").write_text("services: {}")
    for folder in (root, root / "alpha", root / "beta"):
        out = folder / "graphify-out"
        out.mkdir(parents=True)
        (out / "graph.json").write_text('{"nodes":[],"links":[]}')
    names = ["alpha", "beta"]
    for key, value in dict(ROOT=root, RECEIPT=root / "state.json", code_targets=lambda: names,
                            build_config_hash=lambda: "v1", rel=lambda p: p.name,
                            service_dir=lambda s: root / s).items():
        monkeypatch.setattr(graph_state, key, value)
    graph_state.publish()
    return root


@pytest.mark.parametrize("change", ["added", "removed", "renamed", "leaf", "aggregate", "config", "receipt"])
def test_k02_any_untrusted_generation_fails_closed(outputs, change, monkeypatch):
    assert graph_state.freshness()["state"] == "fresh"
    names = graph_state.code_targets()
    if change == "added":
        names.append("new")
    elif change == "removed":
        names.pop()
    elif change == "renamed":
        (outputs / "alpha").rename(outputs / "other")
        names[0] = "other"
    elif change == "config":
        monkeypatch.setattr(graph_state, "build_config_hash", lambda: "v2")
    elif change == "receipt":
        graph_state.RECEIPT.write_text("{")
    else:
        directory = outputs / "alpha" if change == "leaf" else outputs
        (directory / "graphify-out/graph.json").write_text('{"nodes":[1]}')
    assert graph_state.freshness()["state"] == "stale"


@pytest.mark.parametrize("intact", [True, False])
def test_k01_incremental_topology_or_traced_full_fallback(outputs, monkeypatch, intact, capsys):
    if not intact:
        graph_state.RECEIPT.unlink()
    commands, builds = [], []
    def run(exe, name, directory, label, backend, full, **kwargs):
        builds.append((name, full))
        return True
    monkeypatch.setattr(graphify_all, "ROOT", outputs)
    monkeypatch.setattr(graphify_all, "_graphify", lambda: "graphify")
    monkeypatch.setattr(graphify_all, "build", run)
    monkeypatch.setattr(graphify_all, "targets", lambda: {
        "alpha": outputs / "alpha", "beta": outputs / "beta", "overall": outputs})
    monkeypatch.setattr(graphify_all.subprocess, "call", lambda cmd, **kw: commands.append(cmd) or 0)
    monkeypatch.setattr(sys, "argv", ["graphify_all.py", "alpha", "--sync-aggregate"])
    assert graphify_all.main() == 0
    assert builds == ([("alpha", False), ("overall", False)] if intact else
                       [("alpha", True), ("beta", True), ("overall", True)])
    assert ("--previous-overall" in commands[0]) == intact
    assert len(commands) == 2
    assert ("full refresh" in capsys.readouterr().out) != intact
    assert graph_state.freshness()["state"] == "fresh"


def test_k01_replay_never_copies_old_links_and_avoids_unrelated_ast(outputs, monkeypatch):
    graph_file = outputs / "graphify-out/graph.json"
    node = dict(id=1, file_type="code", source_file="beta/file", label="read", source_location="L2")
    old = dict(nodes=[dict(node, service="beta", content_hash="v1", summary="abc", community=99)],
               graph={"context_enrichment": {"fields": ["service", "content_hash", "summary"]}},
               links=[dict(source=2, target=1, relation="calls")])
    previous = outputs / "previous"
    previous.write_text(json.dumps(old))
    fresh = dict(nodes=[dict(node, community=2), {"id": 3}], links=[dict(source=3, target=1, relation="calls")])
    graph_file.write_text(json.dumps(fresh))
    monkeypatch.setattr(enrich_graph, "ROOT", outputs)
    monkeypatch.setattr(enrich_graph, "_service_of", lambda _: "beta")
    monkeypatch.setattr(enrich_graph, "build_config_hash", lambda: "v1")
    monkeypatch.setattr(enrich_graph, "symbol_index", lambda _: pytest.fail("parsed unchanged service"))
    assert not enrich_graph._previous(previous, {"beta"})
    prior = enrich_graph._previous(previous, {"alpha"})
    ctx = dict(previous=prior, source_state={"base_commit": "base"}, build_config={})
    assert enrich_graph.enrich("overall", ctx)["reused"] == 1
    actual = json.loads(graph_file.read_text())
    assert actual["links"] == fresh["links"]
    assert actual["nodes"][0] == dict(node, community=2, service="beta", content_hash="v1", summary="abc")
    assert enrich_graph._identity(dict(node, source_location="L3")) not in prior


@pytest.mark.parametrize("flags", [["--check", "--analysis"], ["--check", "--strict"], ["--readiness"]])
def test_k15_busy_reads_only_last_complete_snapshot(tmp_path, monkeypatch, flags, capsys):
    monkeypatch.setattr(common, "LOCK_PATH", tmp_path / "refresh.lock")
    monkeypatch.setattr(refresh, "SNAPSHOT", tmp_path / "snapshot.json")
    monkeypatch.setattr(refresh, "status", lambda *a, **kw: pytest.fail("read partially written artifacts"))
    refresh.SNAPSHOT.write_text(json.dumps({"source_state_digest": "prior", "base_commit": "base",
                                            "refreshed_at": "2027-01-01T00:00:00+00:00"}))
    with common.refresh_lock():
        refresh._progress("graphify_all.py", 2300)
        before = {p: p.read_bytes() for p in tmp_path.iterdir() if p.suffix != ".guard"}
        assert refresh.main(flags) == 3
        assert before == {p: p.read_bytes() for p in tmp_path.iterdir() if p.suffix != ".guard"}
    text = capsys.readouterr().out
    assert "prior base base age" in text and "graphify_all.py 2300s" in text


def test_k15_mid_check_publish_never_reports_success(monkeypatch):
    ids = iter([("older",), ("newer",)])
    monkeypatch.setattr(refresh, "_snapshot_id", lambda: next(ids))
    monkeypatch.setattr(refresh, "targets", lambda: ["alpha"])
    monkeypatch.setattr(refresh, "refresh_in_progress", lambda: False)
    monkeypatch.setattr(refresh, "status", lambda *a, **kw: {"alpha": {"code_graph": "fresh"}})
    assert refresh.main(["--check", "--analysis"]) == 3


def test_k29_analysis_only_task_writes_no_suite_receipt(tmp_path, monkeypatch, commands):
    monkeypatch.setattr(common, "LOCK_PATH", tmp_path / "refresh.lock")
    monkeypatch.setattr(refresh, "SNAPSHOT", tmp_path / "snapshot.json")
    monkeypatch.setattr(refresh, "task_suites", lambda _: ["alpha"])
    monkeypatch.setattr(refresh, "test_problems", lambda *_: pytest.fail("checked suites"))
    monkeypatch.setattr(refresh, "_wiki_status", lambda: None)
    monkeypatch.setattr(refresh, "source_state_files", lambda: {})
    monkeypatch.setattr(refresh, "source_state", lambda _: dict(source_state_digest="x", base_commit="a", working_tree=True))
    monkeypatch.setattr(refresh, "status", lambda *_: {"alpha": {"code_graph": "fresh"}})
    monkeypatch.setattr(graph_state, "freshness", lambda: {"state": "fresh"})
    assert refresh.main(["--stale", "--task", "T"]) == 0
    assert not any("run_tests.py" in cmd[0] for cmd in commands)
    data = json.loads(refresh.SNAPSHOT.read_text())
    assert data["analysis_only"] and data["scope"] == ["alpha"] and "artifact_hashes" not in data


def test_k29_default_summary_and_help_are_bounded(monkeypatch, capsys):
    names = [f"unit{i}" for i in range(120)]
    monkeypatch.setattr(refresh, "targets", lambda: names)
    monkeypatch.setattr(refresh, "refresh_in_progress", lambda: False)
    monkeypatch.setattr(refresh, "status", lambda *a, **kw: {k: {"code_graph": "fresh", "coverage": "missing"}
                                                            for k in names})
    assert refresh.main(["--check", "--analysis"]) == 0
    text = capsys.readouterr().out
    assert "coverage missing 120" in text and "unit119" not in text and len(text.splitlines()) < 10
    with pytest.raises(SystemExit) as done:
        refresh.main(["--help"])
    help_text = capsys.readouterr().out
    assert done.value.code == 0 and "unit119" not in help_text and "3 = another refresh" in help_text


def test_k02_budget_is_recorded_without_killing_a_writer(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(refresh, "ROOT", tmp_path)
    monkeypatch.setattr(common, "LOCK_PATH", tmp_path / "refresh.lock")
    monkeypatch.setattr(refresh, "STAGE_BUDGET", .000001)
    monkeypatch.setattr(refresh, "STAGES", [])
    assert refresh._run([sys.executable, "-c", "print('ok')"])
    assert refresh.STAGES[0]["over_budget"] and "exceeded" in capsys.readouterr().out


def test_k30_generated_reports_excluded_from_knowledge_and_doc_inventory(tmp_path, monkeypatch):
    import knowledge_base
    import semantic_index
    real = tmp_path / "docs/example/GRAPH_REPORT.md"
    old = tmp_path / "docs/example/graphify-out/2027-01-01/GRAPH_REPORT.md"
    for path in (real, old):
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text("historical_identifier " * 8)
    monkeypatch.setattr(common, "ROOT", tmp_path)
    monkeypatch.setattr(common, "registry", lambda: {})
    monkeypatch.setattr(common, "brownfield_config", lambda: {})
    monkeypatch.setattr(knowledge_base, "kb_roots", lambda: [tmp_path])
    monkeypatch.setattr(semantic_index, "registry", lambda: {})
    monkeypatch.setattr(semantic_index, "knowledge_excluded", lambda _: False)
    assert common.doc_paths() == knowledge_base.sources() == [real]
    assert len(semantic_index._doc_docs(common.doc_paths(), {})) == 1


def test_k30_prune_only_proven_and_unchanged_archives(tmp_path):
    out = tmp_path / "graphify-out"
    out.mkdir()
    (out / "graph.json").write_text("current")
    (out / "GRAPH_REPORT.md").write_text("generated")
    graph = {"graph": {"community_names": {"tool": "tools/context/community_names.py",
                                             "named_by": {"0": "derived"}}}}
    folder, prior = graph_state.backup_candidate(out, graph)
    folder.mkdir()
    for item in ("graph.json", "GRAPH_REPORT.md"):
        shutil.copyfile(out / item, folder / item)
    graph_state.remember_backup((folder, prior))
    user = out / "1999-01-01"
    user.mkdir()
    (user / "GRAPH_REPORT.md").write_text("user")
    assert graph_state.retain(out, None) == 0
    (folder / "GRAPH_REPORT.md").write_text("user edit")
    assert graph_state.retain(out, 0) == 0
    (folder / "GRAPH_REPORT.md").write_text("generated")
    assert graph_state.retain(out, 0) == 1
    assert (user / "GRAPH_REPORT.md").read_text() == "user"
    assert (out / "graph.json").read_text() == "current" and not folder.exists()


@pytest.mark.parametrize("delta", ["edit", "add", "remove", "move", "top", "ignore", "nested-ignore"])
def test_k02_native_inventory_round_trip(outputs, delta):
    """Replay branch and reverse without relying on mtime, source adapter suffixes or current Git status."""
    base = outputs / "alpha/package.json"
    base.write_text('{"name":"before"}')
    graph_state.publish()
    assert graph_state.freshness()["state"] == "fresh"
    files = {base: base.read_bytes()}
    if delta == "edit":
        base.write_text('{"name":"edited"}')
    elif delta == "add":
        (outputs / "alpha/new.json").write_text("{}")
    elif delta == "remove":
        base.unlink()
    elif delta == "move":
        base.rename(outputs / "beta/package.json")
    elif delta == "top":
        (outputs / "extra.py").write_text("def added(): pass")
    elif delta == "ignore":
        (outputs / ".graphifyignore").write_text("alpha/")
    else:
        (outputs / "alpha/.gitignore").write_text("package.json")
    moved = graph_state.freshness()
    assert moved["state"] == "stale"
    expected = (["overall"] if delta == "top" else ["alpha", "beta"]
                if "ignore" in delta or delta == "move" else ["alpha"])
    assert moved["native_changed"] == expected
    assert bool(moved.get("full")) == ("ignore" in delta)
    graph_state.publish()
    assert graph_state.freshness()["state"] == "fresh"
    for path in (outputs / "alpha/new.json", outputs / "beta/package.json", outputs / "extra.py",
                 outputs / ".graphifyignore", outputs / "alpha/.gitignore"):
        path.unlink(missing_ok=True)
    base.write_bytes(files[base])
    assert graph_state.freshness()["native_changed"] == expected
    graph_state.publish()
    assert graph_state.freshness()["state"] == "fresh"


def test_k02_native_input_change_schedules_leaf_even_if_adapter_is_fresh(commands, monkeypatch):
    monkeypatch.setattr(refresh, "graph_freshness", lambda _: {"code_graph": "fresh"})
    ok, done = refresh.refresh_once([], True, overall={"state": "stale", "native_changed": ["beta"],
                                                       "reason": "native graph inputs changed"})
    assert ok and done["graphify"] == ["beta"]
    assert commands[0] == ["scripts/graphify_all.py", "beta", "--sync-aggregate"]


def test_k02_native_mid_build_edit_retries_before_publishing(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "LOCK_PATH", tmp_path / "refresh.lock")
    monkeypatch.setattr(refresh, "SNAPSHOT", tmp_path / "snapshot.json")
    monkeypatch.setattr(refresh, "targets", lambda: ["alpha"])
    monkeypatch.setattr(refresh, "_wiki_status", lambda: None)
    monkeypatch.setattr(refresh, "source_state_files", lambda: {})
    monkeypatch.setattr(refresh, "source_state", lambda _: dict(source_state_digest="x", base_commit="a", working_tree=True))
    monkeypatch.setattr(refresh, "status", lambda *_: {"alpha": {"code_graph": "fresh"}})
    monkeypatch.setattr(graph_state, "freshness", lambda: {"state": "fresh"})
    monkeypatch.setattr(graph_state, "tracked", lambda: True)
    inputs = iter(["before", "after", "after", "after"])
    monkeypatch.setattr(graph_state, "native_inputs", lambda: {"groups": {"overall": next(inputs)}})
    seen = []
    def once(_targets, _stale, _scope, retry, _aggregate):
        seen.append(retry)
        return True, {"graphify": [], "enrich": []}
    monkeypatch.setattr(refresh, "refresh_once", once)
    assert refresh.main(["alpha"]) == 0
    assert seen == [[], ["overall"]]
    assert len(json.loads(refresh.SNAPSHOT.read_text())["attempts"]) == 2


@pytest.mark.parametrize("change", ["dependency", "ignore"])
def test_k02_dependency_and_policy_changes_validate_clean_native_graph(outputs, monkeypatch, change):
    """Native dedup can otherwise retain a split dependency when an edit is reversed."""
    path = outputs / ("alpha/package.json" if change == "dependency" else ".graphifyignore")
    calls = []
    def run(exe, name, directory, label, backend, full, **kwargs):
        calls.append((name, kwargs["reconcile"], kwargs["policy"]))
        return True
    monkeypatch.setattr(graphify_all, "ROOT", outputs)
    monkeypatch.setattr(graphify_all, "_graphify", lambda: "graphify")
    monkeypatch.setattr(graphify_all, "build", run)
    monkeypatch.setattr(graphify_all, "targets", lambda: {
        "alpha": outputs / "alpha", "beta": outputs / "beta", "overall": outputs})
    monkeypatch.setattr(graphify_all.subprocess, "call", lambda cmd, **kw: 0)
    monkeypatch.setattr(sys, "argv", ["graphify_all.py", "--sync-aggregate"])
    for forward in (True, False):
        if forward:
            path.write_text('{"dependencies":{"shared":"1"}}' if change == "dependency" else "alpha/package.json")
        else:
            path.unlink()
        calls.clear()
        assert graphify_all.main() == 0
        assert calls == ([("alpha", True, False), ("overall", True, False)] if change == "dependency" else
                         [("alpha", True, True), ("beta", True, True), ("overall", True, True)])
        assert graph_state.freshness()["state"] == "fresh"


@pytest.mark.parametrize("case", ["semantic-node", "semantic-edge", "unknown-loss", "dangling", "empty"])
def test_k02_native_reconciliation_rejects_unsafe_replacement(case):
    shared = dict(id="shared", label="dependency", _origin="ast", source_file="a")
    duplicate = dict(shared, id="second", source_file="b")
    previous = {"nodes": [shared, duplicate], "links": []}
    after = {"nodes": [shared], "links": []}
    manifest = {"a": {"ast_hash": "1"}, "b": {"ast_hash": "2"}}
    graphify_all._validate_clean(previous, after, manifest, manifest)
    if case == "semantic-node":
        duplicate["_origin"] = "semantic"
    elif case == "semantic-edge":
        previous["links"].append(dict(source="shared", target="second", _origin="semantic"))
    elif case == "unknown-loss":
        duplicate["label"] = "unrelated"
    elif case == "dangling":
        after["links"].append(dict(source="shared", target="second"))
    else:
        after["nodes"] = []
    with pytest.raises(ValueError):
        graphify_all._validate_clean(previous, after, manifest, manifest)
