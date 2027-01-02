"""Exercise the opt-in refresh boundary with a real local writer lock and scripted graph jobs."""
from __future__ import annotations

import json
import sqlite3
import sys
from types import SimpleNamespace

import pytest

import common
import graph_state
import refresh


FAST = ["--stale", "--incremental-topology"]
CHECK = ["--check", "--analysis", "--incremental-topology"]
SEMANTIC = ["tools/context/semantic_index.py", "build"]


@pytest.fixture
def run(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    state = SimpleNamespace(events=[], ordinary={"state": "fresh"}, local="stale",
                            pending=False, leaves={"one": "graphify"}, semantic="fresh",
                            failure=None, revision="v1")
    monkeypatch.setattr(common, "LOCK_PATH", root / "refresh.lock")
    monkeypatch.setattr(refresh, "ROOT", root)
    monkeypatch.setattr(refresh, "LOCAL_STATE", root)
    monkeypatch.setattr(refresh, "QUALITY", root / "quality")
    monkeypatch.setattr(refresh, "SNAPSHOT", root / "snapshot.json")
    monkeypatch.setattr(refresh, "targets", lambda: ["one", "two"])
    monkeypatch.setattr(refresh, "rel", lambda p: p.name)
    monkeypatch.setattr(refresh, "source_state_files", lambda: {"file": state.revision})
    monkeypatch.setattr(refresh, "source_state", lambda s: dict(source_state_digest=s["file"],
                                                               base_commit="a", working_tree=True))
    monkeypatch.setattr(refresh, "build_config_hash", lambda: "config")
    monkeypatch.setattr(refresh, "_wiki_status", lambda: None)
    monkeypatch.setattr(refresh, "_index_freshness", lambda: {"state": state.semantic})
    monkeypatch.setattr(refresh, "_kb_freshness", lambda: {"state": "absent"})
    monkeypatch.setattr(refresh.service_graph, "freshness", lambda: {"state": "fresh"})
    monkeypatch.setattr(refresh.service_graph, "registry_changes", lambda: {})
    monkeypatch.setattr(graph_state, "tracked", lambda: True)
    monkeypatch.setattr(graph_state, "native_inputs", lambda: {})
    monkeypatch.setattr(graph_state, "separate", lambda: True)
    monkeypatch.setattr(graph_state, "freshness", lambda: state.ordinary)

    def leaf(name, **kwargs):
        return {"code_graph": "stale" if name in state.leaves else "fresh",
                "rebuild": state.leaves.get(name), "stale_files": []}

    def execute(cmd):
        assert common.refresh_in_progress()
        state.events.append(cmd[1:])
        if "--sync-aggregate" in cmd:
            state.ordinary = {"state": "fresh"}
            state.pending = False
        if cmd[1] == "scripts/graphify_all.py":
            state.leaves.clear()
        return True

    def defer():
        assert common.refresh_in_progress()
        state.events.append("pending")
        state.pending = True
        state.ordinary = {"state": "stale", "pending": True, "reason": "deferred aggregate"}

    def update():
        assert common.refresh_in_progress()
        state.events.append("update")
        if state.failure:
            raise state.failure
        state.local = "fresh"
        return {"parsed": 2}

    monkeypatch.setattr(refresh, "_run", execute)
    monkeypatch.setattr(refresh, "graph_freshness", leaf)
    monkeypatch.setitem(sys.modules, "topology_analysis", SimpleNamespace(
        suitable=lambda: True, defer=defer, update=update,
        freshness=lambda: {"state": state.local, "pending": state.pending}))
    return state


@pytest.mark.parametrize("args", [[], ["--tests", "--stale"], ["--check"], ["--stale", "one"],
                                  ["--stale", "--task", "x"], ["--check", "--strict"],
                                  ["--readiness"], ["--check", "--analysis", "--skip-index"],
                                  ["--stale", "--committed-only"]])
def test_scoped_mode_cannot_be_release_or_partial_evidence(args, run):
    with pytest.raises(SystemExit) as result:
        refresh.main([*args, "--incremental-topology"])
    assert result.value.code == 2
    assert not run.events


def test_opt_in_defers_and_ordinary_refresh_catches_up(run, capsys):
    run.leaves["two"] = "enrich"
    assert refresh.main(FAST) == 0
    assert run.events == ["pending", ["scripts/graphify_all.py", "one", "--analysis-leaves",
                                      "--enrich-only", "two"], "update", SEMANTIC]
    evidence = json.loads(refresh.SNAPSHOT.read_bytes())
    assert evidence["analysis_only"] and "artifact_hashes" not in evidence
    assert evidence["refreshed"]["topology"] == {"parsed": 2}
    assert evidence["stages"][0]["stage"] == "topology_analysis"
    assert "reports pending" in capsys.readouterr().out
    run.events.clear()
    assert refresh.main(CHECK) == 0
    assert refresh.main(["--check", "--analysis"]) == 2
    assert refresh.main(FAST) == 0
    assert run.events == []
    assert refresh.main(["--stale"]) == 0
    assert run.events == [["scripts/graphify_all.py", "--sync-aggregate"]]
    assert refresh.main(["--check", "--analysis"]) == 0


def test_missing_sidecar_never_fans_out_when_every_leaf_is_fresh(run):
    run.leaves.clear()
    assert refresh.main(FAST) == 0
    assert run.events == ["update"]
    run.semantic = "stale"
    assert refresh.main(CHECK) == 2
    run.semantic = "fresh"
    run.leaves["two"] = "enrich"
    assert refresh.main(CHECK) == 2
    assert refresh.main(FAST) == 0
    assert run.events[-3] == ["scripts/graphify_all.py", "--analysis-leaves", "--enrich-only", "two"]


def test_failure_cannot_certify_unchecked_topology(run):
    run.failure = sqlite3.OperationalError("cannot publish generation")
    assert refresh.main(FAST) == 0
    assert "--sync-aggregate" in run.events[-2] and run.events[-1] == SEMANTIC
    evidence = json.loads(refresh.SNAPSHOT.read_bytes())
    assert evidence["analysis_only"]
    assert "cannot publish" in evidence["refreshed"]["topology_fallback"]
    assert "overall-graph" in evidence["status"] and "analysis-topology" not in evidence["status"]
    assert evidence["stages"][0]["exit"] == 1


def test_failure_of_both_routes_does_not_publish(run, monkeypatch):
    run.failure = ValueError("corrupt")
    saved = refresh._run
    monkeypatch.setattr(refresh, "_run", lambda cmd: "--sync-aggregate" not in cmd and saved(cmd))
    assert refresh.main(FAST) == 1
    assert not refresh.SNAPSHOT.exists() and run.pending and SEMANTIC not in run.events


@pytest.mark.parametrize("case", ["root", "policy", "unsafe", "native"])
def test_shared_roots_and_untrusted_inputs_require_synchronization(run, case, monkeypatch):
    if case == "root":
        monkeypatch.setattr(graph_state, "separate", lambda: False)
    elif case == "unsafe":
        monkeypatch.setattr(sys.modules["topology_analysis"], "suitable", lambda: False)
    else:
        run.ordinary = dict(state="stale", reason=case, full=case == "policy", reconcile=case == "native",
                            native_changed=["two"])
    assert refresh.main(FAST) == 0
    assert "--sync-aggregate" in run.events[0]
    assert "pending" not in run.events
    if case == "root":
        assert "update" not in run.events


def test_retry_forces_reconciliation_and_rejects_concurrent_checks(run, monkeypatch):
    module = sys.modules["topology_analysis"]
    prior = module.update

    def racing_update():
        result = prior()
        run.revision = "v2"
        return result

    monkeypatch.setattr(module, "update", racing_update)
    with common.refresh_lock():
        assert refresh.main(CHECK) == 3
    assert refresh.main(FAST) == 0
    assert any("--sync-aggregate" in event for event in run.events)
    snapshot = json.loads(refresh.SNAPSHOT.read_bytes())
    assert snapshot["source_state_digest"] == "v2"
    assert snapshot["attempts"][0]["moved"] == ["file"]


def test_coalesce_two_edits_before_one_explicit_global_sync(run):
    assert refresh.main(FAST) == 0
    run.leaves["two"] = "graphify"
    run.local = "stale"
    assert refresh.main(FAST) == 0
    assert run.pending
    graph_calls = [event for event in run.events if isinstance(event, list) and event != SEMANTIC]
    assert graph_calls == [["scripts/graphify_all.py", name, "--analysis-leaves"] for name in ("one", "two")]
    assert refresh.main(["--stale"]) == 0
    assert not run.pending
    assert sum("--sync-aggregate" in event for event in run.events) == 1


def test_opt_in_check_cannot_approve_unreadable_topology(run, monkeypatch):
    def broken():
        raise sqlite3.DatabaseError("invalid local graph")
    run.leaves.clear()
    monkeypatch.setattr(sys.modules["topology_analysis"], "freshness", broken)
    assert refresh.main(CHECK) == 2
    assert not run.events
    assert refresh.main(["--check", "--analysis"]) == 0


@pytest.mark.parametrize("mutation", ["none", "job", "artifacts", "source", "pending", "analysis"])
def test_sidecar_bootstrap_preserves_only_matching_suite_evidence(run, monkeypatch, mutation):
    run.leaves.clear()
    monkeypatch.setattr(refresh, "artifact_hashes", lambda targets: {"graph": "abc"})
    monkeypatch.setattr(graph_state, "pending", lambda: mutation == "pending")
    prior = {**refresh.source_state({"file": "v1"}), "job_identity": refresh.job_identity(),
             "config_hash": "config", "engine_version": refresh.CONTEXT_ENGINE_VERSION,
             "artifact_hashes": {"graph": "abc"}}
    if mutation == "job":
        prior["job_identity"] = "previous job"
    elif mutation == "artifacts":
        prior["artifact_hashes"] = {"graph": "old"}
    elif mutation == "source":
        prior["source_state_digest"] = "old"
    elif mutation == "analysis":
        prior["analysis_only"] = True
    evidence = json.dumps(prior)
    refresh.SNAPSHOT.write_text(evidence, encoding="utf-8")
    assert refresh.main(FAST) == 0
    assert run.events == ["update"]
    if mutation == "none":
        assert refresh.SNAPSHOT.read_text(encoding="utf-8") == evidence
    else:
        saved = json.loads(refresh.SNAPSHOT.read_bytes())
        assert saved["analysis_only"] and "artifact_hashes" not in saved

def test_aggregate_only_sync_verifies_index_before_reusing(run, monkeypatch):
    assert refresh.main(FAST) == 0
    run.events.clear()
    monkeypatch.setattr(refresh, "_semantic_counts", lambda: dict(documents=17, embedded_now=3, reused=14))
    assert refresh.main(["--stale"]) == 0
    assert SEMANTIC not in run.events
    state = json.loads(refresh.SNAPSHOT.read_bytes())
    assert state["refreshed"]["semantic_reused"]
    assert state["semantic_index"] == dict(documents=17, embedded_now=0, reused=17, removed=0)


def test_stale_model_cannot_skip_build_during_sidecar_bootstrap(run, monkeypatch):
    run.leaves.clear()
    run.semantic = "stale"
    original = refresh._run
    def rebuild(cmd):
        if cmd[1:] == SEMANTIC:
            run.semantic = "fresh"
        return original(cmd)
    monkeypatch.setattr(refresh, "_run", rebuild)
    assert refresh.main(FAST) == 0
    assert run.events == ["update", SEMANTIC]
