"""Host settings and intake before a builder exists. No product sources or external services."""
import io
import json
import sys

import pytest
import yaml

import manifest
import workflow as w


@pytest.fixture
def checkout(monkeypatch, tmp_path):
    root = tmp_path.resolve()
    roles = root / ".claude/agents"
    roles.mkdir(parents=True)
    for role in w.HANDOFF_ROLES:
        (roles / (role + ".md")).write_text("---\nmodel: default\n---\n", encoding="utf-8")
    (roles.parent / "config.yaml").write_text("brownfield: {}\n", encoding="utf-8")
    folder = root / "changes/T-1"
    folder.mkdir(parents=True)
    monkeypatch.setattr(w, "ROOT", root)
    monkeypatch.setattr(w, "CHANGES", folder.parent)
    monkeypatch.setattr(w, "LOCAL_STATE", root / "private")
    monkeypatch.setattr(w, "product_files", lambda: pytest.fail("read product tree"))
    monkeypatch.setattr(manifest, "source_state_files", lambda: pytest.fail("read product tree"))
    return folder


def run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["workflow.py", "T-1", *args])
    return w.main()


def save_manifest(folder, workflow="guarded", version=w.WORKFLOW_POLICY_VERSION):
    data = dict(task={"id": folder.name, "type": "bug", "objective": "old → 新"},
                services={"must_change": ["a"]}, files=["private-file"],
                workflow={"selected": workflow, "policy_version": version}, risk={"level": "low"})
    (folder / "context-manifest.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    return data


def test_preflight_blocks_unanswered_intake_before_builder(checkout, monkeypatch, capsys):
    path = checkout / "clarifications.yaml"
    entry = dict(key="product:action", question="Desired outcome?", answer="private", answered_by="TBD")
    path.write_text(yaml.safe_dump({"answers": [entry]}), encoding="utf-8")
    assert run(monkeypatch, "--dispatch", w.BUILD_ROLE) == 3
    assert json.loads(capsys.readouterr().out) == {"route": "clarify", "pending": [entry["key"]]}
    entry["answered_by"] = "owner"
    path.write_text(yaml.safe_dump({"answers": [entry]}), encoding="utf-8")
    before = path.read_bytes()
    assert run(monkeypatch, "--dispatch", w.BUILD_ROLE) == 0
    packet = json.loads(capsys.readouterr().out)
    assert packet["model"] == "default" and "decision" not in packet
    assert path.read_bytes() == before and list(checkout.iterdir()) == [path]
    assert not w.LOCAL_STATE.exists()


def test_dispatch_uses_policy_and_verifies_actual_usage_before_manifest(checkout, monkeypatch, capsys):
    policy = {"models": {w.BUILD_ROLE: ["configured", "alternate"]},
              "handoff": {"max_context_bytes": 8000, "max_output_tokens": 16}}
    (w.ROOT / ".claude/config.yaml").write_text(
        yaml.safe_dump({"brownfield": {"phase_policy": policy}}), encoding="utf-8")
    args = ("--dispatch", w.BUILD_ROLE)
    assert run(monkeypatch, *args) == 0
    assert json.loads(capsys.readouterr().out) == dict(
        model="configured", role=w.BUILD_ROLE, independent_review=False,
        max_output_tokens=16, max_context_bytes=8000)
    with pytest.raises(SystemExit):
        run(monkeypatch, *args, "--model", "unapproved")
    log = w.ROOT / "usage.jsonl"
    log.write_text(json.dumps(dict(type="usage", id="call", model="alternate",
                                  usage=dict(input_tokens=6, output_tokens=16))), encoding="utf-8")
    with pytest.raises(SystemExit):
        run(monkeypatch, *args, "--usage", str(log))
    assert run(monkeypatch, *args, "--model", "alternate", "--usage", str(log)) == 0
    assert json.loads(capsys.readouterr().out)["verified"]


def test_reviewer_dispatch_keeps_author_context_private(checkout, monkeypatch, capsys):
    m = save_manifest(checkout)
    for role in ("goldfish-reviewer", "code-review-agent", "change-judge", "security-agent"):
        assert run(monkeypatch, "--dispatch", role) == 0
        controls = json.loads(capsys.readouterr().out)
        assert controls["independent_review"]
        assert set(controls) == {"role", "model", "max_output_tokens", "max_context_bytes", "independent_review"}
        assert w.handoff(m, role, {})["decision"]["files"] == m["files"]
        with pytest.raises(SystemExit):
            run(monkeypatch, "--dispatch", role, "--previous", "builder.yaml")


@pytest.mark.parametrize("selection,version", [
    ("clarify", w.WORKFLOW_POLICY_VERSION), ("analyze-only", w.WORKFLOW_POLICY_VERSION), ("guarded", -1)])
def test_dispatch_cannot_promote_non_executable_work(checkout, monkeypatch, selection, version):
    save_manifest(checkout, selection, version)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, "--dispatch", "change-agent")
    assert exc.value.code == 2 and not w.LOCAL_STATE.exists()


def test_handoff_on_legacy_redirected_output(checkout, monkeypatch):
    m = save_manifest(checkout)
    stream = io.BytesIO()
    with monkeypatch.context() as mpatch:
        out = io.TextIOWrapper(stream, encoding="cp1252")
        mpatch.setattr(sys, "stdout", out)
        assert run(mpatch, "--handoff", "change-agent") == 0
        out.flush()
        assert json.loads(stream.getvalue().decode("utf-8"))["decision"]["task"] == m["task"]


def test_compact_context_keeps_full_review_scope(checkout):
    m = save_manifest(checkout)
    weak = {"symbol": "lead", "review_only": True}
    secondary = {"service": "peer", "transitive": [weak]}
    m["dependencies"] = {"transitive": [weak, {"symbol": "direct"}], "must_change_services": [secondary]}
    brief = w.view(m, "standard")
    full = w.view(m, "full")
    selected = brief["evidence"]["dependencies"]
    assert selected["transitive"] == [{"symbol": "direct"}]
    assert selected["review_only_count"] == selected["must_change_services"][0]["review_only_count"] == 1
    assert full["evidence"]["dependencies"]["transitive"][0] == weak
    assert brief["decision_sha256"] == full["decision_sha256"]


@pytest.mark.parametrize("role", ["change-agent", "change-judge"])
def test_dispatch_waits_for_final_validation(checkout, monkeypatch, capsys, role):
    import common
    import graph_state

    save_manifest(checkout)
    monkeypatch.setattr(common, "LOCK_PATH", w.LOCAL_STATE / "refresh.lock")
    monkeypatch.setattr(graph_state, "PENDING", w.LOCAL_STATE / "aggregate-pending.json")
    with common.refresh_lock():
        # Graph publication already cleared the pending marker. Validation is still running.
        assert not graph_state.pending()
        with pytest.raises(SystemExit) as blocked:
            run(monkeypatch, "--dispatch", role)
        result = capsys.readouterr()
        assert blocked.value.code == 2 and "refresh in progress" in result.err
        assert not result.out
    assert run(monkeypatch, "--dispatch", role) == 0


def test_dispatch_rechecks_after_loading_role_settings(checkout, monkeypatch, capsys):
    import graph_state

    save_manifest(checkout)
    marker = checkout / "pending"
    monkeypatch.setattr(graph_state, "PENDING", marker)
    controls = w.dispatch_limits

    def start_refresh(*args):
        result = controls(*args)
        marker.write_text("pending")
        return result

    monkeypatch.setattr(w, "dispatch_limits", start_refresh)
    with pytest.raises(SystemExit):
        run(monkeypatch, "--dispatch", "change-judge")
    result = capsys.readouterr()
    assert "aggregate deferred" in result.err and not result.out


@pytest.mark.parametrize("phase", [("--begin", "implement"), ("--finish", "review", "--token", "t", "--spent", "0")])
def test_journal_checks_pending_marker_under_lock(checkout, monkeypatch, capsys, phase):
    from contextlib import contextmanager
    import graph_state

    save_manifest(checkout)
    marker = checkout / "pending"
    monkeypatch.setattr(graph_state, "PENDING", marker)

    @contextmanager
    def lock_after_deferred_update():
        marker.write_text("pending")
        yield

    monkeypatch.setattr(w, "refresh_lock", lock_after_deferred_update)
    with pytest.raises(SystemExit):
        run(monkeypatch, *phase)
    assert "aggregate deferred" in capsys.readouterr().err
    assert not w.LOCAL_STATE.exists()
